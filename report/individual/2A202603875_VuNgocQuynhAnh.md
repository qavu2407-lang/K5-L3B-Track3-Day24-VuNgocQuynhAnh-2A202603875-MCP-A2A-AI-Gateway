# Báo cáo Day 24 · Track 3 · Vu Ngoc Quynh Anh · 2A202603875

Fork: <https://github.com/qavu2407-lang/K5-L3B-Track3-Day24-VuNgocQuynhAnh-2A202603875-MCP-A2A-AI-Gateway>

## 0. Dự đoán trước thí nghiệm

Trước khi viết dự đoán này tôi đã chạy thử các lượt fault, nên đây không phải dự đoán mù. Sau đó
`results/runs.csv`, `mock-data/audit.jsonl`, `traces/`, `outputs/` và `submission/submission.zip` được
xóa và tạo lại từ đầu. Dự đoán dưới đây được commit trước các lượt fault của đợt chạy mới; mọi số đo
trong báo cáo lấy từ đợt chạy mới này.

Commit dự đoán: `b1c4a56`

Cơ chế: mỗi lần thử lỗi độc lập với xác suất F, tối đa 3 lần thử. Retry chỉ xảy ra sau lần thử 1 và
2, nên số retry kỳ vọng là 628 × (F + F²); số lời gọi hết lượt thử kỳ vọng là 628 × F³.

| Điều kiện | Dự đoán `retries` | Dự đoán `failures` (hết 3 lần thử) | Dự đoán `fallback_cases` | Vì sao |
|---|---:|---:|---:|---|
| `fault=0` | 0 | 0 | 0 | Không có lỗi tiêm. |
| `fault=0.05` | 22–44 (kỳ vọng 33) | 0–1 (kỳ vọng 0,08) | 0 | Ba lỗi liên tiếp gần như không xảy ra. |
| `fault=0.2` | 125–177 (kỳ vọng 151) | 1–10 (kỳ vọng 5) | 0 | Workflow dùng `try_call()` nên tự hạ cấp case, CLI không phải ghi fallback. |

Đối chiếu với số đo ở mục 1:

- `fault=0`: đúng, 0 retry và 0 failure.
- `fault=0.05`: đúng, 29 retry (khoảng 22–44, kỳ vọng 33), 0 failure, 0 fallback.
- `fault=0.2`: đúng khoảng dự đoán, 155 retry (kỳ vọng 151), 8 failure (khoảng 1–10 nhưng cao hơn kỳ
  vọng 5), 0 fallback. Điều tôi không dự đoán: `requests` giảm còn 621, vì case hỏng ngay ở một tool
  đầu thì không gọi các tool còn lại.

## 1. Thí nghiệm độ bền

Số liệu lấy từ `results/runs.csv`. `failures` là số lời gọi vẫn lỗi sau 3 lần thử.

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---:|---:|---:|---:|---:|
| `fault=0` | `a18fd314f663` | 628 | 628 | 0 | 0 | 0 |
| `fault=0.05` | `a18fd314f663` | 628 | 657 | 29 | 0 | 0 |
| `fault=0.2` | `a18fd314f663` | 621 | 776 | 155 | 8 | 0 |

- **Retry che được tới đâu.** Ở `fault=0.05`, 29 retry che hết lỗi: 0 failure. Ở
  `fault=0.2`, 155 retry vẫn để lọt 8 failure trên 621 `requests` (1,3%). Xác suất hết 3 lần thử
  là F³, nên kỳ vọng khoảng 0,08 failure ở `fault=0.05` và 5 ở `fault=0.2`; 8 cao hơn kỳ vọng nhưng
  vẫn trong khoảng dự đoán.
- **Vì sao `server_calls` > `requests`.** `requests` đếm lời gọi logic của agent, `server_calls`
  đếm từng lần thử. Chênh lệch đúng bằng `retries`: 657 − 628 = 29 và 776 − 621 = 155.
- **Khi nào bắt đầu hạ cấp.** Trong ba điều kiện đã thử, chỉ `fault=0.2` có lời gọi hết lượt thử, và
  8 failure rơi vào 8 case khác nhau. `fallback_cases` vẫn bằng 0 vì workflow dùng `try_call()` và tự
  hạ cấp; CLI chỉ đếm khi solver ném `GatewayError`. Nhìn riêng `fallback_cases=0` sẽ bỏ sót 8 case
  này. Output của lượt `fault=0.2` đã bị lượt `final` ghi đè, nên bảng dưới chỉ nêu tool lỗi (lấy từ
  audit) và kết luận ở lượt `final`.

| Case có lời gọi hết lượt thử ở `fault=0.2` | Tool lỗi | Kết luận lượt `final` (không lỗi) |
|---|---|---|
| `L3A_MOCK_035` | `get_payments` | `canceled_order_paid` |
| `L3A_MOCK_041` | `get_shipment` | `unsupported_claim` |
| `L3A_MOCK_052` | `get_shipment` | `refund_pending` |
| `L3A_MOCK_059` | `get_refunds` | `payment_mismatch` |
| `L3A_MOCK_073` | `get_refunds` | `unsupported_claim` |
| `L3A_MOCK_074` | `get_policy` | `canceled_order_paid` |
| `L3A_MOCK_084` | `get_order` | `unsupported_claim` |
| `L3A_MOCK_095` | `get_payments` | `unsupported_claim` |

Ảnh hưởng tới kết luận (suy ra từ luật trong `workflow.py`, không phải số đo): ở 6 case lỗi
`get_order`, `get_payments`, `get_refunds` hoặc `get_policy`, agent hạ cấp xuống
`insufficient_evidence` và không đề xuất hoàn tiền. Ở 2 case lỗi `get_shipment` (041, 052), luật không
bắt buộc hạ cấp: 052 vẫn kết luận được từ refund record, còn 041 chỉ còn dựa vào ngày giao trong order
record.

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

Hai kịch bản và cơ chế trong `resilience.py` sửa chúng:

- **`server_503_twice` (naive crash):** naive dừng sau 1 call vì lỗi 503. Ở bản resilient,
  `classify()` xếp 503 vào `ErrorKind.TRANSIENT`, `_call_with_retry()` thử lại theo `RetryPolicy`
  (`max_attempts=3`), nên kịch bản kết thúc OK sau 4 calls và 2 retry.
- **`duplicate_calls` (gọi trùng):** naive gọi server 5 lần, resilient 2 lần. `idempotency_key()`
  tạo khoá từ `case_id`, tool và tham số; `ResilientGateway.call()` trả kết quả đã lưu cho 3 lời
  gọi trùng.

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

### 3.3 Case không chắc — L3A_MOCK_045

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
