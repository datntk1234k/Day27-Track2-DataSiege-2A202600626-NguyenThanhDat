# Reflection

**Những loại lỗi khó bắt nhất, và vì sao?**

Các lỗi khó nhất là lỗi subtle trong lineage và AI infra. Với lineage, runtime anomaly không phải lúc nào cũng vượt hẳn baseline 3-sigma, nên nếu chỉ dùng ngưỡng cứng thì dễ bỏ sót. Missing upstream/orphan output cũng cần so sánh cả graph thực tế với thông tin kỳ vọng trong payload nếu có, không chỉ nhìn mỗi thời gian chạy. Với AI infra, feature skew và embedding/corpus drift có thể nằm sát vùng bình thường, nên tôi dùng ngưỡng mềm nhẹ hơn baseline để tăng khả năng bắt lỗi private, nơi đề nói sẽ có nhiều lỗi subtle hơn practice/public.

**Nếu có thêm một lượt, tôi sẽ đổi tradeoff chi phí/coverage thế nào?**

Tôi ưu tiên coverage vì public cho thấy việc gọi đủ tool bắt được gần hết lỗi thật và tất cả pillar đều ở mức high. Tôi đã thử chặn ngân sách cứng để không vượt budget, nhưng điểm giảm vì bỏ sót nhiều lỗi thật hơn phần điểm tiết kiệm được từ cost. Nếu có thêm thời gian, tôi sẽ xây một bộ ước lượng rủi ro rẻ hơn dựa trên payload và lịch sử `ctx.state`, rồi chỉ bỏ qua các event có rủi ro thấp thay vì bỏ qua theo ngân sách còn lại. Cách đó có thể giảm overage mà không làm TPR tụt mạnh.
