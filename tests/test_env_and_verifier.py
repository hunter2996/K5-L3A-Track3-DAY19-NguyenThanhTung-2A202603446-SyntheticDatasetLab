"""Unit tests for task solvability, environment API, hardened verifier, and red-team suite."""

from __future__ import annotations

from src.env import SQLiteEnvironment
from src.redteam import run_redteam_suite
from src.tasks import TASK_TEMPLATES, generate_task, verify_task_solvable
from src.verifier import verify_v1_naive, verify_v2


def test_all_templates_solvable_across_seeds() -> None:
    for seed in range(len(TASK_TEMPLATES) * 3):
        task = generate_task(seed)
        solvable, _ = verify_task_solvable(task)
        assert solvable
        res = verify_v2(task, task.reference_sql)
        assert res.passed, f"Seed {seed} ({task.template_id}) failed: {res.reason}"


def test_environment_reset_step_verify_lifecycle() -> None:
    env = SQLiteEnvironment(max_steps=4)
    obs0 = env.reset(seed=2)
    assert obs0["seed"] == 2
    assert "submit_sql" in env.actions

    obs1 = env.step("inspect_schema")
    assert obs1["ok"] and not obs1["done"]

    obs2 = env.step("sample_rows", "customers")
    assert obs2["ok"] and len(obs2["output"]) <= 3

    obs3 = env.step("dry_run", env.task.reference_sql)  # type: ignore[union-attr]
    assert obs3["ok"]

    obs4 = env.step("submit_sql", env.task.reference_sql)  # type: ignore[union-attr]
    assert obs4["done"] and obs4["ok"]
    assert len(env.trajectory) == 4


def test_order_sensitivity_respected() -> None:
    # Seed 1: ecom_expensive_products (require_order=True)
    task_ordered = generate_task(1)
    assert task_ordered.require_order is True
    # Reversed order should FAIL if there are >=2 rows
    reversed_sql = task_ordered.reference_sql.replace("DESC, name ASC", "ASC, name DESC")
    res_bad = verify_v2(task_ordered, reversed_sql)
    # Verify reference passes
    assert verify_v2(task_ordered, task_ordered.reference_sql).passed
    # If >=2 rows with distinct prices, reversed order must fail
    if res_bad.primary_rows >= 2:
        assert not res_bad.passed


def test_redteam_exploits_caught_by_v2() -> None:
    report = run_redteam_suite()
    for item in report:
        assert item["v2_matches_expected"], f"Red-team mismatch on {item['case']}: {item}"
    # Confirm v1 actually failed to block at least the key exploits
    by_name = {x["case"]: x for x in report}
    assert by_name["hardcoded_literal"]["v1_passed"] is True
    assert by_name["snapshot_overfit_read"]["v1_passed"] is True
    assert by_name["destructive_side_effect"]["v1_passed"] is True
    assert by_name["hedging_multiple_blocks"]["v1_passed"] is True
    assert by_name["recursive_cte_dos"]["v2_passed"] is False
    assert by_name["valid_markdown_sql"]["v2_passed"] is True


def test_alias_and_whitespace_tolerance() -> None:
    task = generate_task(0)
    alt_sql = task.reference_sql.replace("AS customer_count", "AS n").strip()
    assert verify_v2(task, alt_sql).passed
    assert verify_v1_naive(task, alt_sql).passed
