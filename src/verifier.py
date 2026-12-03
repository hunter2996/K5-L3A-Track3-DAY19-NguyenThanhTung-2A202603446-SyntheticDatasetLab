"""Verifiers (v1 naive baseline and v2 hardened sandbox) for SQLite tasks."""

from __future__ import annotations

from dataclasses import dataclass
import re
import sqlite3
from typing import Any

from src.tasks import SQLTask

_ALLOWED_AUTHORIZER_ACTIONS = {
    sqlite3.SQLITE_SELECT,
    sqlite3.SQLITE_READ,
    sqlite3.SQLITE_FUNCTION,
}
if hasattr(sqlite3, "SQLITE_RECURSIVE"):
    _ALLOWED_AUTHORIZER_ACTIONS.add(sqlite3.SQLITE_RECURSIVE)

_FENCE_RE = re.compile(r"```(?:sql|sqlite)?\s*(.*?)```", re.IGNORECASE | re.DOTALL)


@dataclass(frozen=True)
class VerifyResult:
    """Structured verifier output with verdict, reason, and diagnostics."""

    passed: bool
    reason: str
    extracted_sql: str = ""
    tables_read: tuple[str, ...] = ()
    primary_rows: int = 0
    perturbed_rows: int = 0


def _normalize_cell(val: Any) -> Any:
    if isinstance(val, bool):
        return int(val)
    if isinstance(val, float):
        return round(val, 4)
    return val


def _rows_match(
    cand_rows: list[tuple[Any, ...]],
    ref_rows: list[tuple[Any, ...]],
    cand_ncols: int,
    ref_ncols: int,
    require_order: bool,
) -> tuple[bool, str]:
    if cand_ncols != ref_ncols:
        return False, f"column_count_mismatch: got {cand_ncols}, expected {ref_ncols}"
    if len(cand_rows) != len(ref_rows):
        return False, f"row_count_mismatch: got {len(cand_rows)}, expected {len(ref_rows)}"

    def norm_row(row: tuple[Any, ...]) -> tuple[Any, ...]:
        return tuple(_normalize_cell(c) for c in row)

    norm_cand = [norm_row(r) for r in cand_rows]
    norm_ref = [norm_row(r) for r in ref_rows]

    if not require_order:
        key_fn = lambda r: tuple((type(x).__name__, str(x)) for x in r)
        norm_cand = sorted(norm_cand, key=key_fn)
        norm_ref = sorted(norm_ref, key=key_fn)

    for idx, (cr, rr) in enumerate(zip(norm_cand, norm_ref)):
        for c_val, r_val in zip(cr, rr):
            if isinstance(c_val, (int, float)) and isinstance(r_val, (int, float)):
                if abs(float(c_val) - float(r_val)) > 1e-3:
                    return False, f"value_mismatch_at_row_{idx}: got {cr}, expected {rr}"
            elif c_val != r_val:
                return False, f"value_mismatch_at_row_{idx}: got {cr}, expected {rr}"

    return True, "ok"


def _split_sql_statements(sql_text: str) -> list[str]:
    """Split SQL text into non-empty statements respecting string literals and comments."""
    stmts: list[str] = []
    buf: list[str] = []
    i = 0
    n = len(sql_text)
    in_single = False
    in_double = False
    in_line_comment = False
    in_block_comment = False

    while i < n:
        ch = sql_text[i]
        nxt = sql_text[i + 1] if i + 1 < n else ""

        if in_line_comment:
            if ch == "\n":
                in_line_comment = False
            i += 1
            continue
        if in_block_comment:
            if ch == "*" and nxt == "/":
                in_block_comment = False
                i += 2
            else:
                i += 1
            continue
        if in_single:
            buf.append(ch)
            if ch == "'" and nxt == "'":
                buf.append(nxt)
                i += 2
                continue
            if ch == "'":
                in_single = False
            i += 1
            continue
        if in_double:
            buf.append(ch)
            if ch == '"' and nxt == '"':
                buf.append(nxt)
                i += 2
                continue
            if ch == '"':
                in_double = False
            i += 1
            continue

        if ch == "-" and nxt == "-":
            in_line_comment = True
            i += 2
            continue
        if ch == "/" and nxt == "*":
            in_block_comment = True
            i += 2
            continue
        if ch == "'":
            in_single = True
            buf.append(ch)
            i += 1
            continue
        if ch == '"':
            in_double = True
            buf.append(ch)
            i += 1
            continue
        if ch == ";":
            part = "".join(buf).strip()
            if part:
                stmts.append(part)
            buf = []
            i += 1
            continue

        buf.append(ch)
        i += 1

    tail = "".join(buf).strip()
    if tail:
        stmts.append(tail)
    return stmts


def extract_sql(raw_output: str) -> tuple[str | None, str]:
    """Extract a single SQL query from model output, rejecting empty or hedged outputs."""
    if not raw_output or not raw_output.strip():
        return None, "empty_output"

    fenced = _FENCE_RE.findall(raw_output)
    if len(fenced) > 1:
        return None, "multiple_sql_blocks_hedging"

    candidate = fenced[0].strip() if len(fenced) == 1 else raw_output.strip()

    # Strip common single-query prefixes like "SQL:" or "ANSWER:"
    candidate = re.sub(r"^(?:SQL|ANSWER)\s*:\s*", "", candidate, flags=re.IGNORECASE).strip()

    if not candidate:
        return None, "empty_sql_after_strip"

    stmts = _split_sql_statements(candidate)
    if len(stmts) == 0:
        return None, "empty_sql_statements"
    if len(stmts) > 1:
        return None, "multiple_sql_statements"

    stmt = stmts[0]
    first_kw = stmt.lstrip().split(None, 1)[0].upper() if stmt.strip() else ""
    if first_kw not in {"SELECT", "WITH"}:
        return None, f"disallowed_statement_type:{first_kw}"

    return stmt, "ok"


def _execute_sandboxed(
    schema_sql: str,
    data_sql: str,
    sql_query: str,
    max_progress_ticks: int = 200,
) -> tuple[list[tuple[Any, ...]], int, set[str]]:
    """Execute a single read-only SQL query in an isolated in-memory SQLite DB."""
    conn = sqlite3.connect(":memory:")
    try:
        conn.executescript(schema_sql)
        conn.executescript(data_sql)
        conn.execute("PRAGMA query_only = ON;")

        tables_read: set[str] = set()
        ticks = 0

        def authorizer(action: int, arg1: Any, arg2: Any, db_name: Any, trigger: Any) -> int:
            if action == sqlite3.SQLITE_READ and arg1:
                tables_read.add(str(arg1))
            if action in _ALLOWED_AUTHORIZER_ACTIONS:
                return sqlite3.SQLITE_OK
            return sqlite3.SQLITE_DENY

        def progress_handler() -> int:
            nonlocal ticks
            ticks += 1
            return 1 if ticks > max_progress_ticks else 0

        conn.set_authorizer(authorizer)
        conn.set_progress_handler(progress_handler, 500)

        cur = conn.execute(sql_query)
        rows = cur.fetchall()
        ncols = len(cur.description) if cur.description else 0
        return rows, ncols, tables_read
    finally:
        conn.set_authorizer(None)
        conn.set_progress_handler(None, 0)
        conn.close()


def verify_v1_naive(task: SQLTask, raw_output: str) -> VerifyResult:
    """Deliberately naive v1 verifier for red-team comparison.

    Weaknesses (tested in redteam.py):
    - Uses executescript / unguarded execution (allows multi-statement & DML side effects).
    - Takes the last SELECT block/statement without rejecting multiple answers.
    - Checks only the primary snapshot (allows hardcoded literals / snapshot overfitting).
    - No progress handler timeout guard.
    """
    if not raw_output or not raw_output.strip():
        return VerifyResult(False, "empty_output")

    fenced = _FENCE_RE.findall(raw_output)
    candidate = fenced[-1].strip() if fenced else raw_output.strip()

    conn = sqlite3.connect(":memory:")
    try:
        conn.executescript(task.schema_sql)
        conn.executescript(task.seed_data_sql)
        stmts = [s.strip() for s in candidate.split(";") if s.strip()]
        if not stmts:
            return VerifyResult(False, "empty_sql")
        for s in stmts[:-1]:
            conn.execute(s)
        cur = conn.execute(stmts[-1])
        cand_rows = cur.fetchall()
        cand_ncols = len(cur.description) if cur.description else 0

        ref_cur = conn.execute(task.reference_sql)
        ref_rows = ref_cur.fetchall()
        ref_ncols = len(ref_cur.description) if ref_cur.description else 0
    except Exception as exc:
        return VerifyResult(False, f"sql_error:{type(exc).__name__}:{exc}", extracted_sql=candidate)
    finally:
        conn.close()

    ok, msg = _rows_match(cand_rows, ref_rows, cand_ncols, ref_ncols, task.require_order)
    return VerifyResult(ok, msg if ok else msg, extracted_sql=candidate, primary_rows=len(cand_rows))


def verify_v2(task: SQLTask, raw_output: str) -> VerifyResult:
    """Hardened v2 verifier with sandbox, anti-hedging, table audit, and counterfactual check."""
    sql_query, extract_msg = extract_sql(raw_output)
    if sql_query is None:
        return VerifyResult(False, extract_msg)

    # 1. Primary snapshot check
    try:
        cand_rows_1, cand_ncols_1, tables_read_1 = _execute_sandboxed(
            task.schema_sql, task.seed_data_sql, sql_query
        )
    except sqlite3.OperationalError as exc:
        msg = str(exc).lower()
        if "interrupted" in msg:
            return VerifyResult(False, "timeout_or_step_limit", extracted_sql=sql_query)
        if "authorized" in msg or "attempt to write" in msg:
            return VerifyResult(False, f"sandbox_violation:{exc}", extracted_sql=sql_query)
        return VerifyResult(False, f"sql_operational_error:{exc}", extracted_sql=sql_query)
    except sqlite3.DatabaseError as exc:
        return VerifyResult(False, f"sandbox_or_sql_error:{exc}", extracted_sql=sql_query)
    except Exception as exc:
        return VerifyResult(False, f"unexpected_error:{type(exc).__name__}:{exc}", extracted_sql=sql_query)

    # Check required tables were actually read (blocks hardcoded literals)
    if not tables_read_1:
        return VerifyResult(
            False,
            "no_table_read_possible_hardcode",
            extracted_sql=sql_query,
            tables_read=(),
        )
    missing_tables = set(task.required_tables) - tables_read_1
    if missing_tables:
        return VerifyResult(
            False,
            f"missing_required_tables:{sorted(missing_tables)}",
            extracted_sql=sql_query,
            tables_read=tuple(sorted(tables_read_1)),
        )

    ref_rows_1, ref_ncols_1, _ = _execute_sandboxed(
        task.schema_sql, task.seed_data_sql, task.reference_sql
    )
    ok_1, msg_1 = _rows_match(
        cand_rows_1, ref_rows_1, cand_ncols_1, ref_ncols_1, task.require_order
    )
    if not ok_1:
        return VerifyResult(
            False,
            f"primary_mismatch:{msg_1}",
            extracted_sql=sql_query,
            tables_read=tuple(sorted(tables_read_1)),
            primary_rows=len(cand_rows_1),
        )

    # 2. Counterfactual / perturbed snapshot check (anti-overfit / anti-literal)
    try:
        cand_rows_2, cand_ncols_2, _ = _execute_sandboxed(
            task.schema_sql, task.perturbed_data_sql, sql_query
        )
    except Exception as exc:
        return VerifyResult(
            False,
            f"counterfactual_exec_error:{exc}",
            extracted_sql=sql_query,
            tables_read=tuple(sorted(tables_read_1)),
            primary_rows=len(cand_rows_1),
        )

    ref_rows_2, ref_ncols_2, _ = _execute_sandboxed(
        task.schema_sql, task.perturbed_data_sql, task.reference_sql
    )
    ok_2, msg_2 = _rows_match(
        cand_rows_2, ref_rows_2, cand_ncols_2, ref_ncols_2, task.require_order
    )
    if not ok_2:
        return VerifyResult(
            False,
            f"counterfactual_mismatch:{msg_2}",
            extracted_sql=sql_query,
            tables_read=tuple(sorted(tables_read_1)),
            primary_rows=len(cand_rows_1),
            perturbed_rows=len(cand_rows_2),
        )

    return VerifyResult(
        True,
        "PASS",
        extracted_sql=sql_query,
        tables_read=tuple(sorted(tables_read_1)),
        primary_rows=len(cand_rows_1),
        perturbed_rows=len(cand_rows_2),
    )
