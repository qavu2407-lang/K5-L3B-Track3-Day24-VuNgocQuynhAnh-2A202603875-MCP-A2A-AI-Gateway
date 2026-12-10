# Báo cáo Day 24 · Track 3 · Vu Ngoc Quynh Anh · 2A202603875

Fork: bản làm việc local của repo `K5-L3B-Track3-Day24-VuNgocQuynhAnh-2A202603875-MCP-A2A-AI-Gateway`.

## 0. Dự đoán trước thí nghiệm

Bảng dự đoán được ghi trước lượt fault đầu tiên lúc 2026-12-10 20:16:14 UTC+07:00. Commit chứa
report có committer date `2026-12-10 20:36:06 UTC+07:00`.

| Điều kiện | Dự đoán `retries` | Dự đoán `fallback_cases` | Vì sao |
|---|---:|---:|---|
| `fault=0` | 0 | 0 | Không có lỗi tiêm nên mỗi logical request chỉ gọi server một lần. |
| `fault=0.05` | Khoảng 30–45 | 0 | Retry xử lý phần lớn 503; xác suất 3 lỗi liên tiếp trên một request khoảng 0,000125. |
| `fault=0.2` | Khoảng 140–175 | Khoảng 3–8 | Lỗi đầu tiên phổ biến hơn; xác suất cả 3 lần đều lỗi là 0,008 nên một số case có thể fallback. |

Đối chiếu: dự đoán `fault=0` đúng. Ở `fault=0.05`, retries thực tế là 29, thấp hơn khoảng dự
đoán 30–45 đúng 1 lần thử. Ở `fault=0.2`, retries 156 nằm trong khoảng dự đoán. Dự đoán 3–8
`fallback_cases` sai: số đo là 0 vì workflow dùng `try_call()` và tự hạ cấp case; `fallback_cases`
chỉ đếm fallback do CLI phát sinh khi solver ném `GatewayError`.

## 1. Thí nghiệm độ bền

Ba dòng dưới đây lấy từ `results/runs.csv`; các dòng `note=dev` không dùng làm số liệu fault.

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---:|---:|---:|---:|---:|
| `fault=0` | `c9df9ed4c975` | 628 | 628 | 0 | 0 | 0 |
| `fault=0.05` | `c9df9ed4c975` | 628 | 657 | 29 | 0 | 0 |
| `fault=0.2` | `c9df9ed4c975` | 628 | 784 | 156 | 3 | 0 |

- Ở `fault=0.05`, 29 lỗi transient được retry và không có exhausted failure. Ở `fault=0.2`,
  156 retries không che được 3 lỗi transient đã hết số lần thử.
- `server_calls` vượt `requests` đúng bằng số retries: 29 ở `fault=0.05` và 156 ở `fault=0.2`.
  Server audit tính từng lần thử, còn `requests` đếm lời gọi logic của agent.
- `fallback_cases=0` ở cả ba lượt. Ở `fault=0.2`, ba lần gọi hết retry được agent tự xử lý:
  `L3A_MOCK_003` thiếu kết quả order items; `L3A_MOCK_009` và `L3A_MOCK_034` thiếu payments.
  Cả ba được hạ cấp `insufficient_evidence`, không kết luận tài chính từ nguồn lỗi.

## 2. Naive so với resilient (`day24 simulate`)

| Kịch bản | Naive (outcome/calls) | Resilient (outcome/calls) | Retry | Dedup / failover |
|---|---|---|---:|---|
| `happy_path` | OK / 4 | OK / 4 | 0 | — |
| `transient_timeout` | CRASH / 2 | OK / 3 | 1 | — |
| `server_503_twice` | CRASH / 1 | OK / 4 | 2 | — |
| `hung_call` | OK / 2 | OK / 3 | 1 | Timeout rồi retry |
| `full_outage` | CRASH / 2 | FALLBACK / 4 | 2 | Fallback theo luật |
| `not_found` | CRASH / 1 | FALLBACK / 1 | 0 | Không retry lỗi permanent |
| `bad_response` | CRASH / 2 | FALLBACK / 2 | 0 | Response sai contract |
| `duplicate_calls` | OK / 5 | OK / 2 | 0 | Gộp 3 lời gọi trùng |
| `llm_primary_down` | CRASH / 1 | OK / 1 | 0 | Provider phụ |
| `llm_bad_json` | CRASH / 1 | OK / 1 | 0 | Provider phụ |
| `llm_all_down` | CRASH / 1 | FALLBACK / 1 | 0 | Rule fallback |

Ở `duplicate_calls`, idempotency client giảm server calls từ 5 xuống 2, gộp 3 lượt gọi trùng. Ở
`full_outage`, retry có giới hạn giữ cho tiến trình resilient chạy tiếp và trả
`insufficient_evidence` thay vì crash hoặc đoán kết luận.

## 3. Phân tích ba case

Các refs bên dưới lấy từ outputs và trace của lượt `final` ổn định; evidence được lấy qua MCP,
không đọc file của mock server.

### 3.1 `insufficient_evidence` — L3A_MOCK_007

Khách nói đã thanh toán cho đơn `17730abfa8d9d28e57620c6e99043790` nhưng chưa nhận được phản hồi
(*"I paid for order 17730abfa8d9d28e57620c6e99043790 and never heard back. What happened?"*).
`order-agent` gọi `get_order` và nhận `found=false` (bằng chứng vắng mặt), nên workflow dừng sớm
mà không gọi các agent tiếp theo. Hệ thống kết luận `insufficient_evidence`,
`case_status = needs_investigation`, `confidence = 0,2`, refund 0 BRL và đề xuất
`ESCALATE_TO_MANUAL_REVIEW`. Ref: `get_order`: `ev_MOCK_e8mXYXG4Y9eLYXxSZWmHkUjE7YwRUUpV`.

### 3.2 Có `data_conflicts` — L3A_MOCK_021

Khách báo đơn `be8e82214fcaada34c6b645f54e20737` giao trễ 22 ngày và đòi bồi thường (*"Order
be8e82214fcaada34c6b645f54e20737 arrived 22 days late. I want compensation."*). Các agent và tool
được trích dẫn trong output gồm `order-agent` (`get_order`), `order-item-agent` (`get_order_items`),
`shipment-agent` (`get_shipment`), và `policy-agent` (`get_policy` với `topic="late_delivery"` và
`topic="data_sources"`).

Order record và shipment tracking khác ngày giao (`delivered_at`). Theo `get_policy(topic="data_sources")`,
tracking của carrier là nguồn có thẩm quyền; shipment tracking xác nhận giao trễ, còn carrier nhận
kiện trước `shipping_limit_date` nên trách nhiệm thuộc `logistics_provider` (`carrier_loggi`).
Hệ thống kết luận `late_delivery_logistics`, `case_status = action_required`, `confidence = 0,93`,
refund theo phí vận chuyển `14,10 BRL`, và ghi nhận `data_conflicts` cho trường `delivered_at` giữa
`order` và `shipment` với `selected_source = shipment`. Refs: order
`ev_MOCK_Hbhms6Wuq8xcMfFgc2AirdSZB9V9uHwq`, items `ev_MOCK_Pvb0kotLpMmStQw25ObHbjNoXms8nNKu`,
shipment `ev_MOCK_fLRxt605Raa4JvgJ-cQl1aut1grGu2VH`, policy
`late_delivery=ev_MOCK_O_DvfzCTWCLQTDHdELat2Pv9VxiWRusH`,
`data_sources=ev_MOCK_PkUJw8obgVB3mybMo3p8X0P5K6Cr1ljK`.

### 3.3 Case chưa chắc — L3A_MOCK_045

Khách nói chưa từng nhận được đơn `710f37eedfb2fb87e94a613ba119a086` và yêu cầu hoàn tiền (*"I
never received order 710f37eedfb2fb87e94a613ba119a086. Refund me now."*). Các agent và tool được
trích dẫn trong output gồm `order-agent` (`get_order`), `shipment-agent` (`get_shipment`), và
`policy-agent` (`get_policy(topic="late_delivery")`). Cả order và shipment đều ghi nhận đã giao
trước ngày hẹn, nên hệ thống kết luận `unsupported_claim`, `case_status = no_action`, refund 0 BRL,
`confidence = 0,92`. Không chọn `insufficient_evidence` vì **có** evidence và evidence mâu thuẫn trực
tiếp với lời khách.

Trong phạm vi bộ dữ liệu, hai nguồn thống nhất nên `confidence = 0,92` là hợp lý; tuy nhiên ngoài
thực tế sự kiện giao hàng trên tracking không chứng minh đã giao đúng tay người nhận. Hướng sửa nếu
triển khai trên hệ thống thật là bổ sung trường/tool bằng chứng giao nhận (proof of delivery — ảnh
chụp hoặc chữ ký) và hạ cấp sang `needs_investigation` với confidence thấp khi khách báo chưa nhận
hàng nhưng thiếu POD. Refs: order `ev_MOCK_2e2R_37EWlJN6EE6x-OD4fBfjqlYUh59`, shipment
`ev_MOCK_L_oU42KGP0gOyIWWvBmKbkIhw7X9pAWP`, policy
`late_delivery=ev_MOCK_Gxv5WqKNbbIKHlKeb_1-xPu-9j4UwwWz`.

## 4. Giới hạn của mô phỏng

| Phần mô phỏng | Hệ quả cho kết luận |
|---|---|
| Dữ liệu Olist 2016–2018 và tình huống bổ sung được sinh cho bài | Kết luận kiểm tra luật trên dữ liệu cũ và synthetic cases, không khẳng định hiệu quả trên đơn hàng hiện tại. |
| Lời khiếu nại sinh từ mẫu câu, bằng tiếng Anh | Bộ phân loại theo từ khóa không chứng minh khả năng hiểu chat tự nhiên, nhiều ngôn ngữ hoặc thông tin mơ hồ. |
| Gateway local, lỗi 503 được tiêm ngẫu nhiên theo `fault-rate` | Số retry/fallback phản ánh mô hình lỗi giả lập; không bao quát lỗi mạng, timeout và hỏng dữ liệu của nhiều dịch vụ thật. |
| Scorer đối chiếu với đáp án của bộ case | Điểm phản ánh khớp với case set và rubric, không thay thế đánh giá của nhân viên hỗ trợ. |

## 5. Ghi nhận hỗ trợ

- **Codex:** đọc repo, viết `solve_case()` trong `workflow.py`, soạn bản đầu của
  `ARCHITECTURE.md` và báo cáo.
- **Claude Code:** rà soát bài, sửa phần evidence và verifier trong `workflow.py`, viết dự đoán và
  chạy thí nghiệm, cập nhật `ARCHITECTURE.md` và báo cáo, tạo commit.
- **Antigravity:** kiểm tra các hạng mục còn thiếu của bài lab, bổ sung chi tiết 3 case ở mục 3 báo
  cáo, chạy kiểm tra `day24 verify` / `pytest` và đẩy bài lên GitHub.
- **Tài liệu:** README, RUBRIC, RULES, SUBMISSION, `docs/GUIDE.md`, `docs/mock-server.md` của repo.
- **Người trao đổi:** không có. Workflow không gọi LLM provider.

## 6. Bonus

Không thực hiện MCP Apps hoặc AG-UI.
