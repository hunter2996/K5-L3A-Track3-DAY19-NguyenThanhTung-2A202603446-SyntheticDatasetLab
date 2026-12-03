"""Generate, verify, filter, and audit synthetic SQL trajectories using a local GGUF LLM."""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import asdict
import json
from pathlib import Path
import re
import time
from typing import Any

from huggingface_hub import hf_hub_download

from src.env import SQLiteEnvironment
from src.tasks import TASK_TEMPLATES, verify_task_solvable
from src.verifier import verify_v1_naive

REPO_ID = "Qwen/Qwen2.5-Coder-0.5B-Instruct-GGUF"
MODEL_FILENAME = "qwen2.5-coder-0.5b-instruct-q4_k_m.gguf"
MODELS_DIR = Path("models")
DATA_DIR = Path("data")


def ensure_model(models_dir: Path = MODELS_DIR) -> Path:
    """Download the GGUF model if not already present locally."""
    models_dir.mkdir(parents=True, exist_ok=True)
    target = models_dir / MODEL_FILENAME
    if target.exists():
        return target
    downloaded = hf_hub_download(
        repo_id=REPO_ID,
        filename=MODEL_FILENAME,
        local_dir=str(models_dir),
    )
    return Path(downloaded)


def _normalize_sql_key(sql: str) -> str:
    return re.sub(r"\s+", " ", sql.strip().rstrip(";")).upper()


def _build_messages(schema_sql: str, question: str) -> list[dict[str, str]]:
    system_prompt = (
        "You are a SQLite expert. Write exactly ONE valid SQLite SELECT query to answer the question.\n"
        "Rules:\n"
        "- Output ONLY the SQL query inside a single ```sql ... ``` code block.\n"
        "- Do not output multiple queries or alternative options.\n"
        "- Use exact table and column names from the schema.\n"
        "- Respect requested column count, sorting, and tie-breakers."
    )
    user_prompt = (
        f"Schema:\n```sql\n{schema_sql}\n```\n\n"
        f"Question: {question}"
    )
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]


def _run_episode(
    llm: Any,
    seed: int,
    rollout_idx: int,
    temperature: float,
    max_tokens: int,
    enable_dry_run_repair: bool = True,
) -> dict[str, Any]:
    env = SQLiteEnvironment(max_steps=4)
    obs0 = env.reset(seed)
    assert env.task is not None

    # Step 1: inspect schema
    obs_schema = env.step("inspect_schema")
    messages = _build_messages(obs_schema["output"], obs0["question"])

    llm_seed = seed * 1000 + rollout_idx + 17
    resp1 = llm.create_chat_completion(
        messages=messages,
        temperature=temperature,
        top_p=0.95,
        max_tokens=max_tokens,
        seed=llm_seed,
    )
    raw1 = resp1["choices"][0]["message"]["content"] or ""
    final_raw = raw1

    if enable_dry_run_repair:
        dry_obs = env.step("dry_run", raw1)
        if not dry_obs["ok"]:
            repair_messages = messages + [
                {"role": "assistant", "content": raw1},
                {
                    "role": "user",
                    "content": (
                        f"Dry-run failed with: {dry_obs['output']}. "
                        "Fix the query and output ONLY one corrected SQLite SELECT query in ```sql ... ```."
                    ),
                },
            ]
            resp2 = llm.create_chat_completion(
                messages=repair_messages,
                temperature=temperature,
                top_p=0.95,
                max_tokens=max_tokens,
                seed=llm_seed + 500,
            )
            final_raw = resp2["choices"][0]["message"]["content"] or ""

    submit_obs = env.step("submit_sql", final_raw)
    vr = submit_obs["verify"]
    v1 = verify_v1_naive(env.task, final_raw)

    return {
        "seed": seed,
        "rollout_idx": rollout_idx,
        "domain": obs0["domain"],
        "template_id": obs0["template_id"],
        "difficulty": obs0["difficulty"],
        "question": obs0["question"],
        "schema_sql": obs0["schema_sql"],
        "prompt_messages": messages,
        "initial_output": raw1,
        "final_output": final_raw,
        "extracted_sql": vr.extracted_sql,
        "v2_passed": vr.passed,
        "v2_reason": vr.reason,
        "v1_passed": v1.passed,
        "v1_reason": v1.reason,
        "tables_read": list(vr.tables_read),
        "trajectory": env.trajectory,
        "reference_sql": env.task.reference_sql,
    }


def filter_and_summarize(
    rollouts: list[dict[str, Any]],
    data_dir: Path = DATA_DIR,
    model_info: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Filter raw rollouts into SFT/DPO/rejected files and compute exact funnel metrics."""
    data_dir.mkdir(parents=True, exist_ok=True)

    by_seed: dict[int, list[dict[str, Any]]] = {}
    for r in rollouts:
        by_seed.setdefault(int(r["seed"]), []).append(r)

    sft_rows: list[dict[str, Any]] = []
    seen_sft_keys: set[tuple[int, str]] = set()
    rejected_rows: list[dict[str, Any]] = []
    dpo_pairs: list[dict[str, Any]] = []
    failure_reasons: Counter[str] = Counter()
    by_difficulty: dict[str, dict[str, int]] = {}

    raw_pass = 0
    v1_pass = 0

    for r in rollouts:
        diff = str(r["difficulty"])
        by_difficulty.setdefault(diff, {"total": 0, "pass": 0})
        by_difficulty[diff]["total"] += 1
        if r["v1_passed"]:
            v1_pass += 1
        if r["v2_passed"]:
            raw_pass += 1
            by_difficulty[diff]["pass"] += 1
            norm_key = (int(r["seed"]), _normalize_sql_key(r["extracted_sql"]))
            if norm_key not in seen_sft_keys:
                seen_sft_keys.add(norm_key)
                sft_rows.append(
                    {
                        "seed": r["seed"],
                        "domain": r["domain"],
                        "template_id": r["template_id"],
                        "difficulty": r["difficulty"],
                        "messages": r["prompt_messages"],
                        "completion": f"```sql\n{r['extracted_sql']}\n```",
                        "extracted_sql": r["extracted_sql"],
                        "trajectory": r["trajectory"],
                        "verifier": "v2_pass",
                    }
                )
        else:
            reason_bucket = str(r["v2_reason"]).split(":", 1)[0]
            failure_reasons[reason_bucket] += 1
            rejected_rows.append(
                {
                    "seed": r["seed"],
                    "template_id": r["template_id"],
                    "difficulty": r["difficulty"],
                    "question": r["question"],
                    "final_output": r["final_output"],
                    "extracted_sql": r["extracted_sql"],
                    "v2_reason": r["v2_reason"],
                    "v1_passed": r["v1_passed"],
                }
            )

    tasks_any_pass = 0
    tasks_mixed = 0
    tasks_all_pass = 0
    tasks_all_fail = 0

    for seed, items in sorted(by_seed.items()):
        passes = [x for x in items if x["v2_passed"]]
        fails = [x for x in items if not x["v2_passed"]]
        if passes:
            tasks_any_pass += 1
        if passes and fails:
            tasks_mixed += 1
            # Build deduplicated DPO preference pairs per mixed task
            seen_pair_keys: set[tuple[str, str]] = set()
            for p_item in passes:
                for f_item in fails:
                    pk = (
                        _normalize_sql_key(p_item["extracted_sql"]),
                        f_item["final_output"].strip(),
                    )
                    if pk in seen_pair_keys:
                        continue
                    seen_pair_keys.add(pk)
                    dpo_pairs.append(
                        {
                            "seed": seed,
                            "template_id": p_item["template_id"],
                            "difficulty": p_item["difficulty"],
                            "prompt": p_item["prompt_messages"],
                            "chosen": f"```sql\n{p_item['extracted_sql']}\n```",
                            "rejected": f_item["final_output"],
                            "rejected_reason": f_item["v2_reason"],
                        }
                    )
        elif len(passes) == len(items):
            tasks_all_pass += 1
        else:
            tasks_all_fail += 1

    def _write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
        with path.open("w", encoding="utf-8") as fh:
            for row in rows:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    _write_jsonl(data_dir / "rollouts_raw.jsonl", rollouts)
    _write_jsonl(data_dir / "dataset_verified_sft.jsonl", sft_rows)
    _write_jsonl(data_dir / "dataset_dpo_pairs.jsonl", dpo_pairs)
    _write_jsonl(data_dir / "rejected_samples.jsonl", rejected_rows)

    total_rollouts = len(rollouts)
    summary = {
        "model": model_info or {"repo_id": REPO_ID, "filename": MODEL_FILENAME},
        "num_tasks": len(by_seed),
        "total_rollouts": total_rollouts,
        "raw_v2_pass": raw_pass,
        "raw_v2_pass_rate": round(raw_pass / total_rollouts, 4) if total_rollouts else 0.0,
        "raw_v1_pass": v1_pass,
        "deduped_sft_kept": len(sft_rows),
        "total_rejected": len(rejected_rows),
        "tasks_with_at_least_one_pass": tasks_any_pass,
        "tasks_with_both_pass_and_fail": tasks_mixed,
        "tasks_all_pass": tasks_all_pass,
        "tasks_all_fail": tasks_all_fail,
        "dpo_pairs_generated": len(dpo_pairs),
        "by_difficulty": {
            k: {
                **v,
                "pass_rate": round(v["pass"] / v["total"], 4) if v["total"] else 0.0,
            }
            for k, v in sorted(by_difficulty.items())
        },
        "failure_reason_counts": dict(failure_reasons.most_common()),
    }
    (data_dir / "metrics_summary.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate and verify synthetic SQL dataset.")
    parser.add_argument("--num-tasks", type=int, default=33, help="Number of seeded tasks (0..N-1).")
    parser.add_argument("--rollouts", type=int, default=4, help="Rollouts per task.")
    parser.add_argument("--temperature", type=float, default=0.7, help="Sampling temperature.")
    parser.add_argument("--max-tokens", type=int, default=220, help="Max generation tokens.")
    parser.add_argument("--threads", type=int, default=4, help="CPU threads for llama.cpp.")
    parser.add_argument(
        "--verify-only",
        action="store_true",
        help="Re-score existing data/rollouts_raw.jsonl without invoking the LLM.",
    )
    args = parser.parse_args()

    if args.verify_only:
        raw_path = DATA_DIR / "rollouts_raw.jsonl"
        rows = [json.loads(line) for line in raw_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        existing_model_info = None
        summary_path = DATA_DIR / "metrics_summary.json"
        if summary_path.exists():
            existing_model_info = json.loads(summary_path.read_text(encoding="utf-8")).get("model")

        # Re-verify every stored final_output deterministically from scratch
        from src.tasks import generate_task
        from src.verifier import verify_v2

        reverified: list[dict[str, Any]] = []
        for r in rows:
            t = generate_task(int(r["seed"]))
            vr = verify_v2(t, r["final_output"])
            v1 = verify_v1_naive(t, r["final_output"])
            r["extracted_sql"] = vr.extracted_sql
            r["v2_passed"] = vr.passed
            r["v2_reason"] = vr.reason
            r["v1_passed"] = v1.passed
            r["v1_reason"] = v1.reason
            reverified.append(r)

        summary = filter_and_summarize(reverified, model_info=existing_model_info)
        print(json.dumps(summary, indent=2, ensure_ascii=False))
        return

    # Confirm every task seed is solvable via reference SQL before running model
    for seed in range(args.num_tasks):
        from src.tasks import generate_task

        ok, _ = verify_task_solvable(generate_task(seed))
        if not ok:
            raise RuntimeError(f"Task seed {seed} is not solvable!")

    model_path = ensure_model()
    from llama_cpp import Llama

    t0 = time.time()
    llm = Llama(
        model_path=str(model_path),
        n_ctx=2048,
        n_threads=args.threads,
        verbose=False,
    )

    rollouts: list[dict[str, Any]] = []
    for seed in range(args.num_tasks):
        for r_idx in range(args.rollouts):
            rec = _run_episode(
                llm=llm,
                seed=seed,
                rollout_idx=r_idx,
                temperature=args.temperature,
                max_tokens=args.max_tokens,
                enable_dry_run_repair=True,
            )
            rollouts.append(rec)
        done_tasks = seed + 1
        if done_tasks % 5 == 0 or done_tasks == args.num_tasks:
            passes_so_far = sum(1 for x in rollouts if x["v2_passed"])
            print(
                f"[{done_tasks}/{args.num_tasks} tasks] rollouts={len(rollouts)} "
                f"v2_pass={passes_so_far} ({passes_so_far/len(rollouts):.1%}) "
                f"elapsed={time.time()-t0:.1f}s",
                flush=True,
            )

    summary = filter_and_summarize(
        rollouts,
        model_info={
            "repo_id": REPO_ID,
            "filename": MODEL_FILENAME,
            "temperature": args.temperature,
            "max_tokens": args.max_tokens,
            "rollouts_per_task": args.rollouts,
            "elapsed_seconds": round(time.time() - t0, 1),
        },
    )
    print("\n=== SUMMARY ===")
    print(json.dumps(summary, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
