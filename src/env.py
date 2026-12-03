"""Interactive SQLite Environment with reset, actions, step, and verify."""

from __future__ import annotations

from dataclasses import dataclass, field
import sqlite3
from typing import Any

from src.tasks import SQLTask, generate_task
from src.verifier import VerifyResult, extract_sql, verify_v2


@dataclass
class SQLiteEnvironment:
    """Stateful environment for text-to-SQL rollouts and trajectory logging."""

    max_steps: int = 4
    task: SQLTask | None = None
    step_count: int = 0
    done: bool = False
    last_submission: str = ""
    trajectory: list[dict[str, Any]] = field(default_factory=list)

    @property
    def actions(self) -> tuple[str, ...]:
        return ("inspect_schema", "sample_rows", "dry_run", "submit_sql")

    def reset(self, seed: int) -> dict[str, Any]:
        """Reset environment deterministically for the given task seed."""
        self.task = generate_task(seed)
        self.step_count = 0
        self.done = False
        self.last_submission = ""
        self.trajectory = []
        return {
            "seed": self.task.seed,
            "domain": self.task.domain,
            "template_id": self.task.template_id,
            "difficulty": self.task.difficulty,
            "question": self.task.question,
            "schema_sql": self.task.schema_sql.strip(),
            "expected_columns": self.task.expected_columns,
            "require_order": self.task.require_order,
            "actions": self.actions,
        }

    def _query_primary_readonly(self, sql: str) -> list[tuple[Any, ...]]:
        assert self.task is not None
        conn = sqlite3.connect(":memory:")
        try:
            conn.executescript(self.task.schema_sql)
            conn.executescript(self.task.seed_data_sql)
            conn.execute("PRAGMA query_only = ON;")
            return conn.execute(sql).fetchall()
        finally:
            conn.close()

    def step(self, action: str, payload: str = "") -> dict[str, Any]:
        """Execute an environment action and append to the trajectory."""
        if self.task is None:
            raise RuntimeError("Call reset(seed) before step().")
        if self.done:
            return {"ok": False, "output": "episode_already_done", "done": True}

        self.step_count += 1
        obs: dict[str, Any]

        if action == "inspect_schema":
            obs = {"ok": True, "output": self.task.schema_sql.strip(), "done": False}
        elif action == "sample_rows":
            table = payload.strip()
            if table not in self.task.required_tables and not table.isidentifier():
                obs = {"ok": False, "output": f"unknown_table:{table}", "done": False}
            else:
                try:
                    rows = self._query_primary_readonly(f"SELECT * FROM {table} LIMIT 3;")
                    obs = {"ok": True, "output": rows, "done": False}
                except Exception as exc:
                    obs = {"ok": False, "output": f"error:{exc}", "done": False}
        elif action == "dry_run":
            sql_q, msg = extract_sql(payload)
            if sql_q is None:
                obs = {"ok": False, "output": f"invalid_sql:{msg}", "done": False}
            else:
                try:
                    rows = self._query_primary_readonly(sql_q)
                    obs = {"ok": True, "output": rows[:5], "row_count": len(rows), "done": False}
                except Exception as exc:
                    obs = {"ok": False, "output": f"sql_error:{exc}", "done": False}
        elif action == "submit_sql":
            self.last_submission = payload
            self.done = True
            vr = self.verify()
            obs = {
                "ok": vr.passed,
                "output": vr.reason,
                "done": True,
                "verify": vr,
            }
        else:
            obs = {"ok": False, "output": f"unknown_action:{action}", "done": False}

        if not self.done and self.step_count >= self.max_steps:
            self.done = True
            obs["done"] = True
            obs["timeout"] = True

        self.trajectory.append(
            {
                "step": self.step_count,
                "action": action,
                "payload": payload,
                "observation": {
                    k: (v.__dict__ if isinstance(v, VerifyResult) else v)
                    for k, v in obs.items()
                },
            }
        )
        return obs

    def verify(self) -> VerifyResult:
        """Run hardened v2 verifier on the submitted SQL."""
        if self.task is None:
            raise RuntimeError("Call reset(seed) before verify().")
        return verify_v2(self.task, self.last_submission)
