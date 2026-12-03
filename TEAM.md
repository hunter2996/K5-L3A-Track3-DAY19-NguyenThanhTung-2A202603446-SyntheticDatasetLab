# Team

LAB 19 · Dataset từ environment của bạn. Nhóm 1–3 người · 105 phút trong buổi · nộp 12:45–13:00.

Hai phần: **environment** (task + verifier) và **dataset** (sinh → chấm → lọc). Nộp ba thứ: code, dataset, README một trang. Cách chấm: [RUBRIC.md](RUBRIC.md).

## Thông tin nhóm

- Tên nhóm (`TenNhom`, không dấu, không khoảng trắng): `NguyenThanhTung`
- Lớp: `L3A`
- Nơi nộp (repo, notebook hoặc thư mục; hình thức tự do, miễn người khác mở ra và hiểu được): `https://github.com/hunter2996/K5-L3A-Track3-DAY19-NguyenThanhTung-2A202603446-SyntheticDatasetLab`
- Task nhóm chọn: Text-to-SQL trong môi trường SQLite (`SQLiteEnvironment`) với Verifier sandbox (`verify_v2`) và đối chiếu counterfactual snapshot.

## Thành viên

Họ tên đầy đủ và MSSV của mọi thành viên. Nhóm một người chỉ điền dòng 1; nhóm hai người để trống dòng 3.

Vai do nhóm tự chia theo hai phần của lab:

- **Environment:** task, `reset` / action / `step`, chỗ model làm việc.
- **Verifier:** code trả PASS hoặc FAIL kèm lý do, và một ca đã thử lừa verifier (kết quả, và cách vá nếu lách được).
- **Dataset và README:** số lượt sinh, số giữ, vài mẫu bị loại kèm lý do, giới hạn còn thiếu.

| STT | Họ và tên | MSSV | Vai |
| --: | --------- | ---- | --- |
|   1 | Nguyễn Thanh Tùng | 2A202603446 | Environment, Verifier, Red-team, Dataset & README |
|   2 |           |      |     |
|   3 |           |      |     |

## Cá nhân

Mỗi thành viên tự viết một mục bên dưới (chép mẫu, đổi tiêu đề thành họ tên không dấu và MSSV, ví dụ `## NguyenVanAn-20241234`).

## NguyenThanhTung-2A202603446

### Phần việc phụ trách

Phụ trách toàn bộ cả 2 phần của Lab 19:
- **Phần 1 (Environment, Verifier & Red-team):** [src/tasks.py](src/tasks.py), [src/env.py](src/env.py), [src/verifier.py](src/verifier.py), [src/redteam.py](src/redteam.py), [tests/test_env_and_verifier.py](tests/test_env_and_verifier.py).
- **Phần 2 (Sinh, chấm, lọc & Báo cáo):** [src/generate.py](src/generate.py), dữ liệu trong [data/](data/), và báo cáo [README.md](README.md).

### Đóng góp cụ thể

- **Task & Environment:** Xây dựng môi trường `SQLiteEnvironment` (`reset(seed)`, `actions = (inspect_schema, sample_rows, dry_run, submit_sql)`, `step`, `verify`) gồm 11 template bài toán Text-to-SQL qua 3 domain (`ecommerce`, `university`, `library`) ở 3 mức độ (`easy`, `medium`, `hard`). Mỗi `seed` sinh deterministic cả DB chính và một DB counterfactual (khác dữ liệu, cùng schema) kèm `reference_sql` đã kiểm tra khả giải.
- **Verifier & Red-team:** Xây dựng `verify_v2` kiểm tra single-statement `SELECT`/`WITH`, ép sandbox read-only qua `PRAGMA query_only = ON` + `sqlite3.set_authorizer` + `set_progress_handler` (ngắt vòng lặp vô hạn), bắt buộc đọc đúng bảng trong `required_tables`, và đối chiếu kết quả trên cả DB chính lẫn DB counterfactual. Thử lừa 6 ca biên (`hardcoded_literal`, `snapshot_overfit_read`, `destructive_side_effect`, `hedging_multiple_blocks`, `recursive_cte_dos`, `empty_output`) + 1 ca chuẩn (`valid_markdown_sql`): `verify_v1_naive` bị lọt 4 ca exploit, `verify_v2` chặn 6/6 exploit và cho qua ca hợp lệ. Trên dữ liệu thật từ model, `verify_v2` còn bắt thêm 1 ca `seed=30` (`LIMIT 1` ăn may khớp DB chính nhưng sai ở counterfactual DB) mà `verify_v1_naive` chấm nhầm PASS.
- **Dataset:** Chạy model local `Qwen/Qwen2.5-Coder-0.5B-Instruct-GGUF` (`qwen2.5-coder-0.5b-instruct-q4_k_m.gguf`, CPU, `temperature=0.7`, `max_tokens=220`) với 33 task × 4 lượt = **132 rollouts**. Kết quả: **44/132 PASS (`33.33%`)**, lọc trùng còn **25 mẫu SFT** ([data/dataset_verified_sft.jsonl](data/dataset_verified_sft.jsonl)), **88 mẫu bị loại** kèm lý do ([data/rejected_samples.jsonl](data/rejected_samples.jsonl)), **11/33 task** có cả PASS lẫn FAIL tạo ra **27 cặp DPO** ([data/dataset_dpo_pairs.jsonl](data/dataset_dpo_pairs.jsonl)).
- **AI coding assistant:** Có sử dụng AI coding assistant (Antigravity / Gemini) hỗ trợ viết code, thiết kế test và tổng hợp tài liệu; toàn bộ verifier, red-team suite và số liệu đều được chạy kiểm chứng trực tiếp trên máy local.

### Bằng chứng

- File code & test: [src/tasks.py](src/tasks.py), [src/env.py](src/env.py), [src/verifier.py](src/verifier.py), [src/redteam.py](src/redteam.py), [src/generate.py](src/generate.py), [tests/test_env_and_verifier.py](tests/test_env_and_verifier.py).
- Dữ liệu & số liệu: [data/rollouts_raw.jsonl](data/rollouts_raw.jsonl), [data/dataset_verified_sft.jsonl](data/dataset_verified_sft.jsonl), [data/dataset_dpo_pairs.jsonl](data/dataset_dpo_pairs.jsonl), [data/rejected_samples.jsonl](data/rejected_samples.jsonl), [data/metrics_summary.json](data/metrics_summary.json).
- Lệnh kiểm tra unit test & red-team: `.\.venv\Scripts\python.exe -m pytest -v` (5/5 passed) và `.\.venv\Scripts\python.exe -m src.redteam`.
- Lệnh tính lại toàn bộ số liệu từ dữ liệu thô (không cần chạy lại LLM): `.\.venv\Scripts\python.exe -m src.generate --verify-only`.
- Lệnh sinh lại dataset từ đầu: `.\.venv\Scripts\python.exe -m src.generate --num-tasks 33 --rollouts 4 --threads 6`.
