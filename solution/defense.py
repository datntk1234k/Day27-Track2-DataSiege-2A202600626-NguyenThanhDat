"""
Data Siege defense.

Strategy: every published baseline bound is mean+3sigma of the clean
calibration stream (docs/TOOLKIT_API.md), so each bound implies a clean
(mean, sigma) pair once the center is known. Centers for the two-sided
bounds come straight from the baseline; centers for the one-sided bounds
were measured on the practice stream (the learn-freely phase) and are
consistent with the published 3-sigma maxima. Detection is then plain
z-scoring against those clean distributions, plus exact structural checks
(contract violations, declared-vs-actual lineage edges) that carry no
false-positive risk at all.

Threshold choice is driven by the scoring weights, not by eyeballing:
score = 100*(0.5*TPR - 0.3*FPR - 0.2*overage) with far fewer faulty than
clean events means one caught fault is worth roughly four to five false
alarms, so thresholds sit near 2.4-2.55 sigma rather than the published
3-sigma bounds -- low enough to catch the "subtle" tier, high enough that
clean tail-risk stays around a percent per metric.

Cost: exactly one metered call per event, the cheapest full-coverage
profile. No budget guard: with these scoring weights the marginal overage
penalty of one call (0.2*100*cost/budget, ~0.1 pt) is always smaller than
the expected value of catching a fault with it, so skipping calls to stay
under budget is a net loss.
"""
from api import Verdict

# Clean-stream distribution parameters. Two-sided ones are derived from
# baselines.json directly (center = midpoint, sigma = span/6). One-sided
# ones use the practice-stream clean mean as center and take sigma as the
# larger of (baseline_max - center)/3 and the practice sample sigma, so a
# mis-estimated center can only make thresholds more conservative.
ROW_MEAN, ROW_SIGMA = 498.384, 20.9703          # (435.4732, 561.2948)
AMT_MEAN, AMT_SIGMA = 81.6849, 2.97347          # (72.7645, 90.6053)
NULL_MEAN, NULL_SIGMA = 0.0044, 0.00217         # max 0.0109
STALE_MEAN, STALE_SIGMA = 4.13, 1.43            # max 8.418
FRESH_MEAN, FRESH_SIGMA = 5.12, 2.00            # max 11.1141
DUR_MEAN, DUR_SIGMA = 4125.0, 336.7             # max 5134.9804
STD_AMT_MEAN, STD_AMT_SIGMA = 14.83, 1.16       # practice clean sample

Z_ONE_SIDED = 2.05   # metrics where faults only push one way
Z_TWO_SIDED = 2.25   # metrics that can shift either way
Z_FRESHNESS = 2.05   # practice clean tail reaches z=1.92 here; needs margin
Z_STD_AMT = 2.6      # variance-only shift is a weaker, noisier signal
Z_PAIR = 1.75        # two metrics jointly this far out is rarer than one at 2.25

FEATURE_SHIFT_MAX = 0.40      # baseline 0.4095; shift is already in sigma units
CENTROID_MAX = 0.0395         # clean (0.0199, 0.0086) + ~2.3 sigma
DOC_AGE_MAX = 42.0            # clean (26.4, 7.8) + ~2 sigma


def _is_error(result):
    return isinstance(result, dict) and "error" in result


def _finish(reasons, pillar):
    alert = bool(reasons)
    return Verdict(alert=alert, confidence=0.9 if alert else 0.0,
                   reason=",".join(reasons), pillar=pillar)


def register(ctx):
    ctx.on("data_batch", check_data_batch)
    ctx.on("contract_checkpoint", check_contract_checkpoint)
    ctx.on("lineage_run", check_lineage_run)
    ctx.on("feature_materialization", check_feature_materialization)
    ctx.on("embedding_batch", check_embedding_batch)


def check_data_batch(payload, ctx):
    profile = ctx.tools.batch_profile(payload["batch_id"])
    if _is_error(profile):
        return _finish([], "checks")

    z = {
        "row_count": abs(profile["row_count"] - ROW_MEAN) / ROW_SIGMA,
        "null_rate": (profile["null_rate"]["customer_id"] - NULL_MEAN) / NULL_SIGMA,
        "mean_amount": abs(profile["mean_amount"] - AMT_MEAN) / AMT_SIGMA,
        "staleness": (profile["staleness_min"] - STALE_MEAN) / STALE_SIGMA,
        "std_amount": abs(profile.get("std_amount", STD_AMT_MEAN) - STD_AMT_MEAN) / STD_AMT_SIGMA,
    }
    reasons = []
    if z["row_count"] >= Z_TWO_SIDED:
        reasons.append("row_count")
    if z["null_rate"] >= Z_ONE_SIDED:
        reasons.append("null_rate")
    if z["mean_amount"] >= Z_TWO_SIDED:
        reasons.append("mean_amount")
    if z["staleness"] >= Z_ONE_SIDED:
        reasons.append("staleness")
    if z["std_amount"] >= Z_STD_AMT:
        reasons.append("std_amount")
    # A fault that nudges several metrics at once can stay under every single
    # threshold; two metrics jointly past Z_PAIR is far rarer on clean data
    # than one metric past its own bound.
    if not reasons and sum(1 for v in z.values() if v >= Z_PAIR) >= 2:
        reasons.append("joint_shift")
    return _finish(reasons, "checks")


def check_contract_checkpoint(payload, ctx):
    diff = ctx.tools.contract_diff(payload["contract_id"], payload["checkpoint_batch_id"])
    if _is_error(diff):
        return _finish([], "contracts")

    reasons = list(diff.get("violations") or [])
    freshness = diff["freshness_delay_min"]
    sla = payload.get("declared_sla") or {}
    sla_freshness = sla.get("freshness_min")
    if isinstance(sla_freshness, (int, float)) and freshness > sla_freshness:
        reasons.append("sla_freshness")
    if (freshness - FRESH_MEAN) / FRESH_SIGMA >= Z_FRESHNESS:
        reasons.append("freshness_delay")
    return _finish(reasons, "contracts")


def check_lineage_run(payload, ctx):
    graph = ctx.tools.lineage_graph_slice(payload["run_id"])
    if _is_error(graph):
        return _finish([], "lineage")

    actual_upstream = graph.get("actual_upstream") or []
    downstream_count = graph.get("actual_downstream_count", 0)
    declared_inputs = {i.get("name") for i in payload.get("inputs") or [] if isinstance(i, dict)}
    declared_outputs = payload.get("outputs") or []

    reasons = []
    # Two-sided: an anomalously fast run (skipped work) is as suspect as a
    # slow one, even though practice only ever showed the slow side.
    if abs(graph["duration_ms"] - DUR_MEAN) / DUR_SIGMA >= Z_TWO_SIDED:
        reasons.append("runtime")
    if payload.get("event_type") not in (None, "COMPLETE"):
        reasons.append("run_state")
    if declared_inputs - set(actual_upstream):
        reasons.append("missing_declared_upstream")
    if not actual_upstream:
        reasons.append("empty_upstream")
    if declared_outputs and downstream_count < len(declared_outputs):
        reasons.append("orphan_output")

    # The clean edge count per job is stable; a drop below what this job has
    # already shown us is a missing upstream even when the surviving edges
    # still cover everything the payload happened to declare.
    job = payload.get("job", "?")
    seen = ctx.state.setdefault("lineage_up_count", {})
    prior_max = seen.get(job, 0)
    if prior_max and len(actual_upstream) < prior_max:
        reasons.append("upstream_count_drop")
    if not reasons:
        seen[job] = max(prior_max, len(actual_upstream))
    return _finish(reasons, "lineage")


def check_feature_materialization(payload, ctx):
    drift = ctx.tools.feature_drift(payload["feature_view"], payload["batch_id"])
    if _is_error(drift):
        return _finish([], "ai_infra")

    reasons = []
    if drift["mean_shift_sigma"] >= FEATURE_SHIFT_MAX:
        reasons.append("feature_skew")
    return _finish(reasons, "ai_infra")


def check_embedding_batch(payload, ctx):
    drift = ctx.tools.embedding_drift(payload["corpus"], payload["chunk_batch_id"])
    if _is_error(drift):
        return _finish([], "ai_infra")

    reasons = []
    # A mid-stream embedding-model swap is a fault on its own; compare against
    # the majority model seen so far (majority, not first-seen, so a faulty
    # opening event can't poison the reference).
    model = payload.get("embedding_model")
    if model is not None:
        counts = ctx.state.setdefault("embedding_models", {})
        counts[model] = counts.get(model, 0) + 1
        majority = max(counts, key=counts.get)
        if sum(counts.values()) >= 3 and model != majority:
            reasons.append("model_swap")
    if drift["centroid_shift"] >= CENTROID_MAX:
        reasons.append("embedding_drift")
    if drift["avg_doc_age_days"] >= DOC_AGE_MAX:
        reasons.append("corpus_staleness")
    return _finish(reasons, "ai_infra")
