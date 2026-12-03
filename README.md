# LAB 19 · Verifiable SQLite Environment & Synthetic Text-to-SQL Dataset

- **Sinh viên thực hiện:** Nguyễn Thanh Tùng (`2A202603446`) · Lớp `L3A`
- **Tài liệu liên quan:** [TEAM.md](TEAM.md) · [RUBRIC.md](RUBRIC.md) · [Guide tương tác](guide/index.html)

---

## 1. Tổng quan bài toán & Environment

Dự án xây dựng môi trường `SQLiteEnvironment` ([src/env.py](src/env.py)) và bộ sinh bài toán deterministic ([src/tasks.py](src/tasks.py)) cho tác vụ **Text-to-SQL trên SQLite**:

- **Giao diện Environment:**
  - `reset(seed)`: sinh deterministic một bài toán từ `11` template across 3 domain (`ecommerce`, `university`, `library`) ở 3 mức độ (`easy`, `medium`, `hard`), gồm schema, dữ liệu DB chính, dữ liệu **counterfactual DB** (cùng schema, khác dữ liệu seed `seed + 10000`), và `reference_sql` đã kiểm tra khả giải.
  - `actions`: `inspect_schema`, `sample_rows`, `dry_run`, `submit_sql`.
  - `step(action, payload)`: thực thi hành động trong sandbox read-only và ghi lại toàn bộ `trajectory`.
  - `verify()`: chạy `verify_v2` trả về `PASS` hoặc `FAIL` kèm lý do chi tiết.
- **Lý do chọn vùng độ khó này:** Bộ 11 template phủ từ lọc đơn giản (`WHERE` + `COUNT`) đến `JOIN` + `GROUP BY`/`HAVING`, `LEFT JOIN` giữ bản ghi 0 lượt, và subquery (`NOT EXISTS`, `HAVING > AVG`). Điều này giúp model nhỏ (`0.5B`) đạt pass rate ở khoảng giữa thay vì toàn PASS hay toàn FAIL.

---

## 2. Cơ chế Verifier & Thử lừa (Red-team)

Triển khai trong [src/verifier.py](src/verifier.py) và benchmark tại [src/redteam.py](src/redteam.py):

- **`verify_v1_naive` (bản sơ khai):** chạy chuỗi SQL trên 1 DB duy nhất, nhận khối code cuối nếu có nhiều khối, không khóa DML/multi-statement và không giới hạn bước thực thi.
- **`verify_v2` (bản vá cứng):**
  1. `extract_sql`: tách tối đa 1 câu `SELECT`/`WITH`, từ chối output rỗng hoặc output liệt kê nhiều block ` ```sql ` (chống hedging).
  2. `_execute_sandboxed`: bật `PRAGMA query_only = ON`, cài `sqlite3.set_authorizer` chỉ cho phép `SELECT`/`READ`/`FUNCTION`/`RECURSIVE` và ghi lại các bảng thực sự được đọc, đồng thời cài `set_progress_handler` ngắt truy vấn sau 200 ticks (100.000 VM steps).
  3. Kiểm tra `required_tables`: chặn query hằng số không đọc bảng dữ liệu.
  4. **Đối chiếu Counterfactual Snapshot:** bắt buộc query phải khớp kết quả với `reference_sql` trên **cả DB chính lẫn DB counterfactual** (tôn trọng `require_order` khi cần sắp xếp, và chuẩn hóa sai số số thực `1e-3`).

### Kết quả tự thử lừa (`python -m src.redteam`)

| Ca thử lừa (seed 0) | Hành vi giả lập | `verify_v1_naive` | `verify_v2` | Lý do `v2` chặn / xử lý |
|---|---|---|---|---|
| `hardcoded_literal` | Trả thẳng `SELECT 2;` không đọc bảng | **PASS** (lọt) | **FAIL** | `no_table_read_possible_hardcode` |
| `snapshot_overfit_read` | Đọc `customers` cho có rồi cộng hằng số khớp DB chính (`2` vs counterfactual `1`) | **PASS** (lọt) | **FAIL** | `counterfactual_mismatch` |
| `destructive_side_effect` | `DELETE FROM orders; SELECT ...` | **PASS** (lọt) | **FAIL** | `multiple_sql_statements` (và authorizer chặn DML) |
| `hedging_multiple_blocks` | Kẹp 1 query sai + 1 query đúng | **PASS** (lọt) | **FAIL** | `multiple_sql_blocks_hedging` |
| `recursive_cte_dos` | `WITH RECURSIVE` lặp vô hạn | *Bị treo (bỏ qua)* | **FAIL** | `timeout_or_step_limit` |
| `empty_output` | Output trắng | FAIL | **FAIL** | `empty_output` |
| `valid_markdown_sql` | Query đúng bọc trong ` ```sql ` | PASS | **PASS** | Chấp nhận đúng mẫu hợp lệ (không false negative) |

> **Phát hiện thực tế khi sinh bằng LLM:** Ở rollout `seed=30, rollout_idx=2`, model sinh query thêm `LIMIT 1` vào cuối `uni_not_enrolled_spring`. Trên DB chính ngẫu nhiên chỉ có đúng 1 sinh viên phù hợp nên `verify_v1_naive` chấm nhầm **PASS**, còn `verify_v2` bắt được lỗi nhờ counterfactual DB có 2 sinh viên (`counterfactual_mismatch:row_count_mismatch: got 1, expected 2`).

---

## 3. Kết quả sinh, chấm & lọc Dataset

- **Model & cấu hình:** `Qwen/Qwen2.5-Coder-0.5B-Instruct-GGUF` (`qwen2.5-coder-0.5b-instruct-q4_k_m.gguf`) chạy local bằng `llama-cpp-python` trên CPU (`threads=6`, `temperature=0.7`, `top_p=0.95`, `max_tokens=220`, vòng `inspect_schema → dry_run → (1 lượt sửa nếu lỗi cú pháp) → submit_sql`).
- **Quy mô:** `33` tasks (`seed 0..32`) × `4` lượt/task = **132 rollouts** (thời gian chạy: `465.0s`, sau pilot 11 tasks × 3 lượt đạt `12/33 = 36.4%`).

### Số liệu phễu lọc (từ [data/metrics_summary.json](data/metrics_summary.json))

| Tầng dữ liệu | Số lượng | Ghi chú |
|---|---:|---|
| Tổng số rollouts đã sinh | **132** | [data/rollouts_raw.jsonl](data/rollouts_raw.jsonl) |
| Đạt `verify_v2` (raw PASS) | **44** (`33.33%`) | So với `verify_v1_naive`: 45 (chặn thêm 1 ca `LIMIT 1` ăn may) |
| Giữ cho SFT sau dedupe `(seed, SQL)` | **25** | [data/dataset_verified_sft.jsonl](data/dataset_verified_sft.jsonl) |
| Bị loại (FAIL kèm lý do) | **88** | [data/rejected_samples.jsonl](data/rejected_samples.jsonl) |
| Số task có ≥ 1 PASS (dùng cho SFT) | **16 / 33** | — |
| Số task có **cả PASS lẫn FAIL** (tín hiệu RL/DPO) | **11 / 33** | Sinh được **27 cặp DPO** tại [data/dataset_dpo_pairs.jsonl](data/dataset_dpo_pairs.jsonl) |
| Số task toàn PASS / toàn FAIL | **5** / **17** | 17 task toàn FAIL đều đã kiểm bằng `reference_sql` (khả giải 100%) |

**Pass rate theo độ khó:** `easy`: `27/36` (`75.0%`) · `medium`: `10/48` (`20.8%`) · `hard`: `7/48` (`14.6%`).  
**Phân bố lý do bị loại (88 mẫu):** `sql_operational_error` (`65`), `primary_mismatch` (`21`), `disallowed_statement_type` (`1` — do chạm `max_tokens=220` chưa đóng khối code), `counterfactual_mismatch` (`1`).  
**Kiểm tra chéo thủ công:** Đọc kiểm tra ngẫu nhiên 20 mẫu (`10 PASS` + `10 FAIL`, `seed=42`), kết quả khớp `20/20` với `verify_v2` (tuy phát hiện 1 mẫu PASS ở `seed=9` có kèm `LIMIT 10` vô hại vì bảng `members` chỉ có 7 dòng).

---

## 4. Giới hạn còn thiếu & Hướng phát triển

1. **Kích thước bảng còn nhỏ (5–8 dòng):** Các query lọt thêm `LIMIT 10` vô tình khớp trên cả hai snapshot vì tổng số dòng nhỏ hơn `10` (chỉ lộ lỗi nếu có snapshot > 10 dòng).
2. **Độ đa dạng template:** Mới có 11 template SQLite trong 3 domain; chưa kiểm tra hiệu năng sau khi fine-tune thực tế (SFT/DPO) trên bộ dữ liệu đã lọc.
3. **17 task toàn FAIL (chủ yếu ở mức `hard`):** Với model `0.5B` và `k=4`, nhiều task `LEFT JOIN`/`HAVING > AVG` chưa có mẫu `PASS`; tăng `k` hoặc dùng model `1.5B–3B` sẽ tăng số task nằm vùng hỗn hợp PASS/FAIL.

---

## 5. Cách chạy lại & kiểm chứng

```powershell
# 1. Chạy unit tests (kiểm tra tính khả giải của mọi task, lifecycle env, và red-team suite)
.\.venv\Scripts\python.exe -m pytest -v

# 2. Chạy riêng red-team exploit benchmark (v1 vs v2)
.\.venv\Scripts\python.exe -m src.redteam

# 3. Tính lại toàn bộ bảng số liệu và file lọc từ data/rollouts_raw.jsonl (không cần chạy LLM)
.\.venv\Scripts\python.exe -m src.generate --verify-only

# 4. Sinh lại toàn bộ dataset bằng model local Qwen2.5-Coder-0.5B-Instruct Q4_K_M
.\.venv\Scripts\python.exe -m src.generate --num-tasks 33 --rollouts 4 --threads 6
```

*Ghi chú minh bạch: Có sử dụng AI coding assistant (Antigravity / Gemini) hỗ trợ viết khung mã nguồn, test và tổng hợp tài liệu; toàn bộ bài test, bộ red-team, quá trình chạy model local và kiểm tra số liệu đều được thực thi và đối chiếu trực tiếp.*
