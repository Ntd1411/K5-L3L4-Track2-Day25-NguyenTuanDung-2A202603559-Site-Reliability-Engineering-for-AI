# Báo cáo Day 25: SRE cho dịch vụ LLM

Họ tên: Nguyễn Tuấn Dũng · MSSV: 2A202603559 · Máy đo: Intel Core i5-8250U (4 cores / 8 threads), Linux CachyOS x86_64, Python 3.14.10

Mọi số liệu dẫn kèm đường dẫn tệp trong `results/`.

## Phần A: SLI, SLO và baseline

**A1.** SLI đã chọn và lý do tách TTFT/TPOT (`submission/slo.json`, `results/baseline.json`, `results/baseline.spans.jsonl`):
- **Availability SLI**: tỉ lệ request hoàn tất với HTTP `200` trên tổng request (`success_rate`); SLO cam kết `availability >= 0.99` trong cửa sổ `30` ngày.
- **Latency SLI**: **TTFT (Time To First Token)** tính từ lúc gateway nhận request đến token SSE đầu tiên (`vlab/gateway.py` đo gồm cả hàng đợi, retry và backoff), lấy phân vị `p95 <= 800 ms`. Kết hợp hai điều kiện thành `good_rate` (HTTP `200` **và** `ttft_ms <= 800`).
- **Tách riêng TTFT và TPOT**: Với giao diện streaming cho CSKH, người dùng cảm nhận độ phản hồi qua **TTFT** (bị chi phối bởi pha prefill, hàng đợi slot và số lần retry), còn **TPOT** (Time Per Output Token, pha decode: `p50 = 8.14 ms`, `p95 = 8.19 ms` trong `results/baseline.json`) quyết định tổng thời gian sinh đủ `max_tokens`. Hai đại lượng tối ưu theo hướng khác nhau (tăng batch/hàng đợi có thể làm tăng TTFT nhưng không đổi TPOT; đổi sang model nhỏ thay đổi cả hai), nên gộp chung thành một "latency" sẽ che mất điểm nghẽn thực sự.
- **OTel GenAI semantic conventions**: `results/baseline.json` ghi `semconv = "open-telemetry/semantic-conventions-genai v0.1.0"` (trạng thái Development). Mỗi span trong `results/baseline.spans.jsonl` đặt tên `chat main-large` cùng các thuộc tính chuẩn `gen_ai.operation.name` (`"chat"`), `gen_ai.provider.name` (`"mock"`), `gen_ai.request.model`, `gen_ai.response.model`, `gen_ai.usage.input_tokens` (`72`), `gen_ai.usage.output_tokens` (`32`), và thuộc tính bổ trợ `http.response.status_code`, `app.tenant`, `app.attempts`.

**A2.** p95 TTFT tự tính từ `results/baseline.requests.jsonl` và đối chiếu `results/baseline.json`:
```python
import json
ok = [json.loads(l) for l in open("results/baseline.requests.jsonl") if json.loads(l)["status"] == 200]
xs = sorted(r["ttft_ms"] for r in ok)
p95_nr = xs[min(len(xs) - 1, int(0.95 * len(xs)))]  # idx = 130 -> 167.4 ms
w_mean = sum(r["total_ms"] for r in ok) / len(ok) / 1000.0  # 0.3791 s
```
- Với `n = 137` request (`137` HTTP `200`, `0` lỗi `429`), phương pháp **nearest-rank** (`int(0.95 * 137) = 130`) cho `p95 = 167.4 ms`, khớp chính xác `ttft_ms.p95 = 167.4` (`p50 = 124.2`, `p99 = 213.1`, `success_rate = 1.0`, `good_rate = 1.0`, `meets_slo = true`) trong `results/baseline.json`.
- Nếu tính bằng **nội suy tuyến tính** (`pos = 0.95 * (137 - 1) = 129.2`) sẽ ra `163.96 ms`, lệch nhẹ `-3.44 ms` vì nội suy lấy trung bình có trọng số giữa `xs[129]` và `xs[130]` thay vì chọn phần tử thực đo tại `xs[130]` như `gwmod.pct`. Thời gian phục vụ trung bình đo được là `W = 0.3791 s` (`mean_ttft = 126.42 ms`, `mean_tpot = 8.147 ms`).

**A3.** Error budget 30 ngày cho SLO `99%` (`budget = 1 - 0.99 = 0.01`):
- **Theo thời gian**: `30 ngày × 24 giờ × 60 phút = 43.200 phút` → error budget = `43.200 × 0,01 = 432 phút` (`7 giờ 12 phút` downtime tương đương).
- **Theo số request ở lưu lượng đều 300 req/phút**: tổng request trong 30 ngày = `300 × 43.200 = 12.960.000 requests` → error budget = `12.960.000 × 0,01 = 129.600 request lỗi` (trong mô phỏng ngày/đêm ở `results/alerts.json`, tổng lưu lượng thực tế thấp hơn nên budget tương ứng là `1%` tổng request thực tế).

## Phần B: Resilience dưới chaos

**B1.** Bảng trước/sau theo từng hook (format `success_rate / p95 TTFT (ms) / amplification`):

| Thay đổi (`submission/policy.py`) | `errors` (20% 503) | `outage` (`main-large` sập) | `ratelimit` (ITPM 15k/key) |
|---|---|---|---|
| Starter (`results/before/chaos.json`) | `0.7681 / 155.2 / 1.0` | `0.0 / None / 1.0` | `0.8519 / 181.2 / 1.0` |
| + `is_retryable` (`429,5xx`) & `max_attempts=3` | `0.9855 / 158.4 / 1.275` | `0.0 / None / 3.0` | `0.8519 / 183.0 / 1.296` |
| + `backoff_delay` (`retry-after` cap 1.5s + full jitter) | `1.0 / 210.2 / 1.29` | `0.0 / None / 3.0` | `0.9136 / 2157.7 / 1.321` |
| + `CircuitBreaker(threshold=3, reset=5.0s)` | `1.0 / 213.1 / 1.29` | `0.0 / None / 0.13` | `0.9136 / 2189.8 / 1.235` |
| + `fallback_model="fallback-small"` (trước Part C) | `1.0 / 212.6 / 1.29` | `1.0 / 68.5 / 1.13` | `0.9012 / 1165.0 / 1.358` |
| **Final sau C/D (`results/chaos.json`)** | **`1.0 / 206.5 / 1.29`** (`fallback_share=0.029`) | **`1.0 / 67.7 / 1.13`** (`fallback_share=1.0`) | **`0.9012 / 1160.7 / 1.358`** (`fallback_share=0.0`) |

Cơ chế cải thiện: `is_retryable` + `max_attempts=3` cứu `errors` từ `0.7681` lên `0.9855` nhưng làm `outage` phóng đại tải lên `3.0x`. Thêm `backoff_delay` đưa `errors` lên `1.0` và `ratelimit` từ `0.8519` lên `0.9136`. `CircuitBreaker` cắt `amplification` của `outage` từ `3.0` xuống `0.13` (fail-fast khi mạch mở, chỉ còn probe định kỳ mỗi `5.0s`). Cuối cùng `fallback_model="fallback-small"` chuyển toàn bộ traffic `outage` sang model dự phòng (`fallback_share = 1.0`), đạt `success_rate = 1.0` và `p95 TTFT = 67.7 ms`.

**B2.** Status được retry và lý do:
- **Retry**: `{429, 500, 502, 503, 504}` vì đây là lỗi **tạm thời (transient)** do nghẽn slot, quá tải nhất thời, lỗi mạng/proxy trung gian hoặc cạn bucket ITPM theo phút.
- **Không retry**: `{400, 401, 403, 404, 422}` vì là lỗi **tất định (deterministic)** từ phía client/cấu hình (payload sai, key hỏng, thiếu quyền, sai model). Retry `400`/`401` không bao giờ thành công, chỉ tự nhân `amplification` vô ích, đốt ngân sách độ trễ và có thể kích hoạt khoá key/báo động brute-force ở provider. Ngoài ra, retry chỉ an toàn khi thao tác **idempotent** (sinh câu trả lời chat không tạo tác dụng phụ); nếu agent gọi tool ghi dữ liệu (đổi địa chỉ, hoàn tiền) phải kèm idempotency key ở tầng nghiệp vụ.

**B3.** Đánh đổi `retry-after` và TTFT trong kịch bản `ratelimit`:
- Khi ITPM bị cắt xuống `15.000 token/key`, provider trả `429` kèm `retry-after >= 1 s` (`vlab/provider.py`). Ở starter (`results/before/chaos.json`), gateway không retry nên `p95 TTFT` thấp (`181.2 ms`) nhưng `success_rate` chỉ đạt `0.8519` (`12/81` request lỗi `429`).
- Khi tôn trọng `retry-after` (`min(retry_after, 1.5) + U(0, 0.05)`), gateway ngủ chờ bucket hồi phục nên `success_rate` tăng lên `0.9012` (`73/81` thành công trong `results/chaos.json`, `amplification = 1.358`), nhưng thời gian ngủ cộng trực tiếp vào TTFT làm `p95 TTFT` vọt lên `1160.7 ms` (`good_rate = 0.8148`, vượt SLO `800 ms`; nếu không giới hạn trần `1.5s` như bước B-2 trước khi có fallback thì `p95` lên tới `2157.7 ms`). Lưu ý fallback không cứu được `ratelimit` (`fallback_share = 0.0`) vì provider tính hạn mức ITPM theo `api_key` chứ không theo model, nên các `429` liên tiếp làm breaker mở (`6` lỗi `breaker_open` và `2` `provider_429` trong `results/chaos-ratelimit.requests.jsonl`).
- **Lựa chọn đánh đổi**: ưu tiên cứu `success_rate` trên ngưỡng thực dụng bằng cách giới hạn thời gian chờ tối đa `1.5 s` + jitter nhỏ để tránh chờ vô hạn, chấp nhận vi phạm TTFT ở những request phải retry thay vì vứt ngay `15%` request như starter.

## Phần C: Công bằng giữa tenant và load shedding

**C1.** Cách chọn `tenant_rate_per_s`, `tenant_burst`, `max_inflight` từ capacity (`submission/policy.py`):
- Provider `main-large` có `S = 6` decode slots và thời gian phục vụ đo ở baseline `W = 0.3791 s` → công suất tối đa lý thuyết `S / W ≈ 15.83 req/s` (`~15 req/s`).
- Chọn `tenant_rate_per_s = 9.5 req/s` và `tenant_burst = 12`: đủ rộng để tenant chuẩn như `shop` (`5 req/s` ở `fairness`, `8 req/s` ở `baseline` — `0` lỗi `429` trong `results/baseline.json`) hấp thụ thăng giáng Poisson mà không bị bóp nhầm, đồng thời chặn một tenant ồn (`noisy` ở `30 req/s`) không thể chiếm quá ~`9.5 req/s` bền vững, chừa lại ~`6 req/s` công suất provider cho `shop`. `burst = 12` cho phép cụm request ngắn đi qua nhưng nhanh chóng cạn nếu bắn dồn dập.
- Chọn `max_inflight = 12` (gấp `2x` số decode slot = `6` slot đang chạy + tối đa `6` request chờ trong hàng đợi) kết hợp ngưỡng trễ động trong `should_shed`: từ chối sớm `503` khi `inflight >= 12` hoặc khi `recent_p95_ttft_ms > 720.0` (sát SLO `800 ms`) mà `inflight >= 6`.

**C2.** Vì sao trả `503` sớm tốt hơn xếp hàng, đối chiếu `results/before/fairness.json` và `results/fairness.json`:
- Theo lý thuyết hàng đợi, khi tốc độ đến vượt công suất (`30 + 5 = 35 req/s > 15.83 req/s`), hàng đợi chung phình to vô hạn; mọi request vào sau (kể cả `shop` chỉ gửi `5 req/s`) đều phải xếp sau hàng chục request của `noisy`, dẫn tới **tất cả đều trễ SLO `800 ms`** (goodput sụp đổ). Ngược lại, từ chối sớm (`429` theo tenant + `503` theo hệ thống) giữ chiều dài hàng đợi `L <= max_inflight`, bảo vệ TTFT cho các request được nhận.
- Số liệu thực đo:
  - **Trước (`results/before/fairness.json`)**: `shop` (`36` req) có `success_rate = 1.0` nhưng `good_rate = 0.1111` (`p50 = 6902.6 ms`, `p95 = 9976.0 ms`); `noisy` (`305` req) có `good_rate = 0.0459` (`p95 = 9908.0 ms`, `28` lỗi `429`, `2` timeout `504`). Toàn hệ thống `good_rate = 0.0528`.
  - **Sau (`results/fairness.json`)**: `shop` (`36` req) đạt `good_rate = 0.9722` (`success_rate = 0.9722`, `35` HTTP `200`, chỉ `1` `503`), `p50 = 134.6 ms`, `p95 = 424.2 ms` (đạt SLO tốt); `noisy` (`305` req) bị chặn `199` lỗi `429` (`tenant_rate_limit`) và `5` lỗi `503` (`shed`), còn `101` HTTP `200` với `p95 = 450.2 ms` (`good_rate = 0.3311`).

**C3.** Token bucket khi có 3 replica gateway và kiến trúc production:
- **Sai lệch với 3 replica dùng bộ nhớ cục bộ**: mỗi replica giữ một `TokenBucket` riêng nên tổng hạn mức thực tế nhân lên `3x` (`3 × 9.5 = 28.5 req/s`, tổng burst `36`), phá vỡ giới hạn bảo vệ provider; đồng thời nếu Load Balancer chia tải không đều sẽ xảy ra lệch burst (một replica chặn `429` sớm trong khi replica khác vẫn dư token).
- **Bản production cần**:
  1. **Redis + Lua script nguyên tử (`EVALSHA`)**: lưu trạng thái `(tokens, last_ts)` tập trung trên Redis và tính nạp + trừ token trong một lệnh nguyên tử, tránh race condition read-modify-write giữa các replica.
  2. **Giới hạn theo token (TPM) thay vì chỉ theo request (RPS)**: LLM tính tài nguyên theo độ dài prompt + completion. Production cần **ước lượng trước** (`input_tokens + max_tokens`) để giữ chỗ (reserve) trong bucket TPM trước khi gọi provider, sau khi stream xong đọc `gen_ai.usage.input_tokens` và `output_tokens` thực tế để **đối soát (reconcile/refund)** phần `max_tokens` chưa dùng hết.

## Phần D: Capacity, đầu gối, Little's law

**D1.** Bảng ramp trước (`results/before/ramp.csv`, `ramp_meta.json`) và sau (`results/ramp.csv`, `ramp_meta.json`):

| `offered_rps` | Trước: `good_rate` / `goodput` / `p95 TTFT` | Sau: `good_rate` / `goodput` / `p95 TTFT` |
|---:|---|---|
| 4 | `1.0` / `3.5` req/s / `153.1 ms` | `1.0` / `3.5` req/s / `152.4 ms` |
| 8 | `1.0` / `6.33` req/s / `188.2 ms` | `1.0` / `6.33` req/s / `179.6 ms` |
| 12 | `1.0` / `11.83` req/s / `392.9 ms` | `1.0` / `11.83` req/s / `387.1 ms` |
| 16 | `0.9905` / **`17.33`** req/s / `739.3 ms` | `0.9714` / **`17.0`** req/s / `443.9 ms` |
| 20 | `0.3707` / `7.17` req/s / `1551.9 ms` | `0.8621` / `16.67` req/s / `488.8 ms` |
| 24 | `0.3448` / `8.33` req/s / `3047.7 ms` | `0.7034` / `17.0` req/s / `495.4 ms` |
| 28 | `0.1017` / **`3.0`** req/s / `5079.5 ms` | `0.5763` / **`17.0`** req/s / `516.0 ms` |

- **Trước (`results/before/ramp_meta.json`)**: đầu gối tại `first_step_below_slo_rps = 20` (`max_goodput_rps = 17.33`). Khi vượt công suất, hàng đợi phình lớn khiến `p95 TTFT` vọt từ `739.3 ms` lên `1551.9 ms` (bậc `20`) rồi `5079.5 ms` (bậc `28`), kéo `goodput_rps` sụp đổ xuống `3.0 req/s` (`17.3%` đỉnh).
- **Sau (`results/ramp_meta.json`)**: `first_step_below_slo_rps = 16` (`good_rate = 0.9714` do load shedding chủ động cắt bớt `3/105` request burst để giữ `p95 = 443.9 ms`). Nhờ shed kịp thời, từ `16` đến `28 req/s`, `p95 TTFT` đi ngang ổn định quanh `443.9–516.0 ms` (`< 800 ms`), và **`goodput_rps` tại bậc `28 req/s` đạt `17.0 req/s` = `100%` của `max_goodput_rps = 17.0`** (vượt xa ngưỡng `80%` = `13.6 req/s`).

**D2.** Kiểm tra Little's Law `L = λ · W`:
- Provider `main-large` có `S = 6` decode slots (`vlab/provider.py`). Thời gian phục vụ trung bình đo ở baseline là `W = 0.3791 s` (`total_ms` trung bình `379.1 ms` từ `results/baseline.requests.jsonl`, khớp với `~120 ms` prefill + `31 × 8 ms` decode + overhead HTTP/Python).
- Thông lượng tối đa lý thuyết khi `L = S = 6`: `λ_max = S / W = 6 / 0.3791 ≈ 15.83 req/s`.
- Đối chiếu với `max_goodput_rps = 17.0 req/s` trong `results/ramp_meta.json` (`17.33` ở bản `before`): mức thực đo cao hơn lý thuyết ~`7%` vì mỗi bậc `ramp` chỉ kéo dài `6 s` theo phân phối Poisson (`105`–`177` request), nên 6 slot trống lúc đầu hấp thụ batch đầu tiên và một số request nhận slot sát cuối cửa sổ `6 s` vẫn được tính vào `good_count / 6.0` (hiệu ứng biên cửa sổ ngắn).

**D3.** Tính số replica cho `60 req/s` trong SLO và giả định:
- **Giả định**: kích thước prompt/output giữ như baseline (`72` in / `32` out tokens, `W ≈ 0.379 s`), lưu lượng đến là Poisson có burst ngắn, giữ tải sử dụng mục tiêu `ρ <= 0.72` (dự phòng ~`28%` headroom cho burst để `p95 TTFT <= 800 ms`), và dự phòng **N+1 HA** (chịu lỗi mất 1 replica).
- **Provider**: Số slot trung bình cần thiết là `L = 60 × 0.3791 = 22.75 slots`. Chia cho headroom `0.72` cần `22.75 / 0.72 ≈ 31.6 slots` → với `6 slots/instance` cần `ceil(31.6 / 6) = 6` instance (`36 slots`, hiệu suất trung bình `63.2%`), cộng `+1` dự phòng N+1 = **7 provider replica**.
- **Gateway**: Gateway chủ yếu chờ I/O streaming nên nhẹ CPU; tuy nhiên cần tách `3` replica trở lên để đạt N+1 HA (khi mất 1 replica, 2 replica còn lại gánh `30 req/s/replica`, nằm trong khả năng xử lý thread/socket của Python HTTP server mà không nghẽn GIL) và dùng chung Redis token bucket ở **C3**.

## Phần E: Cảnh báo, runbook, postmortem

**E1.** Giải thích ngưỡng và % error budget của 3 rule (`submission/alerts.json`, `results/alerts.json`) cho SLO `99% / 30 ngày` (`720 giờ`, budget = `1%`):
- **`page-fast`** (`burn_rate = 14.4`, `long = 60m`, `short = 5m`): tiêu `14.4 × (1 / 720) = 2.0%` budget trong `1 giờ` (hết sạch budget sau `50 giờ`). Bắt đúng `fast_burn` (`error_ratio = 0.25`, tiêu `4.66%` budget) sau **`page_delay_min = 34 phút`**.
- **`page-slow`** (`burn_rate = 6.0`, `long = 360m`, `short = 30m`): tiêu `6.0 × (6 / 720) = 5.0%` budget trong `6 giờ` (hết sạch sau `5 ngày`). Bắt `slow_burn` (`error_ratio = 0.08`, tiêu `2.40%` budget) sau **`page_delay_min = 273 phút`**.
- **`ticket-chronic`** (`burn_rate = 1.0`, `long = 4320m = 3 ngày`, `short = 360m = 6 giờ`): tiêu `1.0 × (72 / 720) = 10.0%` budget trong `3 ngày` (đốt đúng tốc độ cạn sau `30 ngày`). Bắt `chronic` (`error_ratio = 0.02`, tiêu `19.13%` budget) bằng ticket sau **`ticket_delay_min = 2200 phút`**, không page (`chronic_paged = false`).
- **Tác dụng multi-window (`short = 1/12 long`)**: cửa sổ dài lọc nhiễu các spike 1 phút (`5%`) và `blip` 3 phút (`error_ratio = 0.30`, tiêu `0.29%` budget, `blip_paged = false`), đạt **`noise_pages = 0`**; cửa sổ ngắn giúp tắt alert ngay sau 5–30 phút khi sự cố chấm dứt thay vì giữ cảnh báo suốt 1–6 giờ.

**E2.** Runbook cho cảnh báo `page-fast`:
- **Triệu chứng**: Burn rate vượt `14.4×` đồng thời ở cửa sổ `60m` và `5m` (tỉ lệ lỗi >= `14.4%`, đốt >= `2%` budget/giờ), hoặc `p95 ttft_ms > 800 ms` kéo dài.
- **Dashboard / Log & Span cần kiểm tra** (`vlab/gateway.py`, `results/*.requests.jsonl`, `results/*.spans.jsonl`):
  - Lọc JSON log theo `status != 200`, nhóm theo `reason` (`provider_503`, `provider_429`, `provider_504`, `breaker_open`, `shed`, `tenant_rate_limit`), `tenant`, `model`, `fallback`, `attempts`, `ttft_ms`, dùng `correlation_id` để truy vết một request cụ thể.
  - Trên OTel spans (`v0.1.0`): kiểm tra `status == "ERROR"`, `http.response.status_code`, chênh lệch `gen_ai.request.model` vs `gen_ai.response.model`, `app.tenant`, `app.attempts`, `duration_ms`. Kiểm tra `/readyz` và `/healthz` của gateway.
- **Các bước giảm thiểu theo thứ tự**:
  1. **Cô lập nguyên nhân (triage 2 phút)**: xem `reason` chủ đạo là lỗi từ provider (`503`/`504`/`429`) hay do quá tải nội bộ (`shed`/`tenant_rate_limit`).
  2. **Nếu `main-large` lỗi `503`/`504` hoặc `breaker_open`**: xác nhận `fallback_model = "fallback-small"` đang bật; nếu tỉ lệ lỗi dao động quanh ngưỡng chưa kịp mở breaker (ví dụ 20–30%), chủ động hạ `breaker_failure_threshold` hoặc định tuyến cưỡng bức sang `fallback-small` để bảo toàn availability.
  3. **Nếu lỗi `429` (`provider_429`) hoặc nghẽn slot**: kiểm tra `app.tenant` nào chiếm lưu lượng bất thường; siết `tenant_rate_per_s` / `tenant_burst` cho tenant ồn (`noisy`, `batch`) và giảm `max_inflight` để giữ TTFT cho `shop`/`bank`.
  4. **Nếu node gateway suy giảm cục bộ**: kích hoạt draining để `/readyz` trả `503`, rút node khỏi LB và mở thêm replica.
- **Escalate**: Sau `15 phút` không kéo burn rate xuống dưới `14.4×`, hoặc xác định sự cố từ phía nhà cung cấp LLM bên ngoài → escalate lên **SRE Lead** và **LLM Vendor Support**; thông báo **CSKH Ops** nếu phải duy trì chế độ degraded (`fallback-small`).
- **Điều kiện đóng**: cả cửa sổ `5m` và `60m` hạ xuống dưới `14.4×` (tỉ lệ lỗi về nền ~`0.1%`), `good_rate >= 0.99`, `ttft_p95_ms <= 800 ms` duy trì ổn định tối thiểu `30 phút`, tạo ticket postmortem trong vòng 24 giờ.

**E3.** Postmortem không đổ lỗi — Sự cố `fast_burn` (≤ 1 trang)

| Trường | Thông tin (`results/alerts.json`) |
|---|---|
| **Ngày / Thời lượng** | Ngày 5, `10:00–11:00` (`start_min = 7800`, `duration_min = 60` phút) |
| **Tác động** | Tỉ lệ lỗi `25.0%` (`~4.385 / 17.546` requests); tiêu **`4.66%` (`budget_consumed = 0.0466`)** error budget 30 ngày |
| **Phát hiện** | Rule `page-fast` kích hoạt sau **`34 phút`** (`10:34`, phút `7834`) |

- **Tóm tắt**: Trong khung giờ cao điểm ban ngày (Ngày 5, `10:00–11:00`), dịch vụ CSKH ghi nhận tỉ lệ lỗi `25%` kéo dài đúng `60 phút`, làm tiêu hao `4.66%` ngân sách lỗi cả tháng. Hệ thống cảnh báo `page-fast` phát page sau `34 phút` và dịch vụ phục hồi hoàn toàn vào `11:00`.
- **Timeline (phút mô phỏng)**:
  - `10:00` (`m=7800`): Tỉ lệ lỗi tăng vọt từ nền `0.1%` lên `25.0%` ở lưu lượng ban ngày (~`300 req/phút`).
  - `10:34` (`m=7834`, `+34m`): Cửa sổ dài `60m` và cửa sổ ngắn `5m` đồng thời vượt ngưỡng `burn_rate = 14.4×`; `page-fast` bắn page cho SRE trực.
  - `10:35–10:55`: SRE xác nhận lỗi tập trung ở upstream `main-large`, kích hoạt chuyển hướng fallback / giảm tải và làm việc với nhà cung cấp.
  - `11:00` (`m=7860`, `+60m`): Upstream phục hồi về mức nền `0.1%`, cửa sổ ngắn `5m` đóng cảnh báo.
- **Nguyên nhân gốc giả định (Blameless)**: Giả định năng lực xử lý của upstream provider bị suy giảm đột ngột (một phần cluster trả `503` hoặc hạn mức ITPM bị thắt tạm thời) trong khi ngưỡng circuit breaker (`3` lỗi liên tiếp) không mở liên tục trước lỗi ngẫu nhiên `25%` (xác suất 3 lỗi liên tiếp chỉ `0.25^3 = 1.56%`), nên phần lớn request vẫn tiếp tục gọi `main-large` thay vì chuyển hẳn sang `fallback-small`.
- **Điều làm tốt**: Cảnh báo đa cửa sổ hoạt động đúng thiết kế — bắt được sự cố nghiêm trọng trong `34 phút` với **`0` cảnh báo giả (`noise_pages = 0`)** suốt 30 ngày và không báo động nhầm với spike `blip` 3 phút.
- **Điều cần cải thiện**: Circuit breaker chỉ đếm lỗi liên tiếp chưa nhạy với lỗi tỉ lệ `20–30%` (cần sliding-window error rate); thời gian từ lúc mở page (`34m`) tới lúc hồi phục cần tự động hóa tốt hơn để giảm budget tiêu hao dưới `2%`.
- **Action items**:
  1. Bổ sung circuit breaker theo **tỉ lệ lỗi cửa sổ trượt** (ví dụ `error_rate > 15%` trên 20 request gần nhất) — *Owner: Gateway Team*.
  2. Tự động bật soft-fallback một phần traffic sang `fallback-small` khi `page-fast` kích hoạt — *Owner: SRE On-call / Platform*.
  3. Diễn tập GameDay kịch bản lỗi một phần `25%` định kỳ hằng quý và rà soát runbook `page-fast` — *Owner: SRE Lead*.

## Ghi chú dùng AI

- **Công cụ**: Google Antigravity (Gemini) hỗ trợ giải thích cơ chế SRE (error budget, Little's Law, burn-rate multi-window), đề xuất cấu trúc `submission/policy.py`, `submission/alerts.json` và biên tập `submission/REPORT.md`.
- **Kiểm chứng**: Mọi mã nguồn và số liệu đều được chạy lại trực tiếp bằng `python3 lab.py all` (tạo toàn bộ `results/` khớp SHA-256), đối chiếu bằng script Python độc lập trên `results/baseline.requests.jsonl` và kiểm tra cuối qua `python3 -m labkit`.
