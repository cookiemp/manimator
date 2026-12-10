"""Verify SQL CHECK constraints in supabase/migrations/0001_init.sql match contracts/job-contract.json."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONTRACT_PATH = ROOT / "contracts" / "job-contract.json"
SQL_PATH = ROOT / "supabase" / "migrations" / "0001_init.sql"

_LINE_COMMENT_RE = re.compile(r"--[^\n]*")
_BLOCK_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)
_CHECK_IN_RE = re.compile(
    r"constraint\s+(?P<name>\w+)\s+check\s*\(.*?\bin\s*\((?P<list>[^)]*)\)",
    re.DOTALL | re.IGNORECASE,
)


def _strip_sql_comments(sql: str) -> str:
    return _LINE_COMMENT_RE.sub("", _BLOCK_COMMENT_RE.sub("", sql))


def _parse_sql_string_list(list_expr: str) -> list[str]:
    items: list[str] = []
    for part in list_expr.split(","):
        token = part.strip()
        if not token:
            continue
        if not (len(token) >= 2 and token[0] == "'" and token[-1] == "'" and "'" not in token[1:-1]):
            raise ValueError(f"Invalid SQL literal in CHECK list: {token!r}")
        items.append(token[1:-1])
    return items


def check_contracts(sql_text: str | None = None) -> list[str]:
    contract = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
    raw_sql = SQL_PATH.read_text(encoding="utf-8") if sql_text is None else sql_text
    cleaned = _strip_sql_comments(raw_sql)

    constraints: dict[str, list[str]] = {}
    for match in _CHECK_IN_RE.finditer(cleaned):
        constraints[match.group("name")] = _parse_sql_string_list(match.group("list"))

    checks = (
        ("jobs_state_check", "jobStates"),
        ("jobs_error_code_check", "safeErrorCodes"),
    )
    errors: list[str] = []
    for constraint_name, contract_key in checks:
        if constraint_name not in constraints:
            errors.append(f"Missing SQL constraint `{constraint_name}` in {SQL_PATH.name}")
            continue
        expected = list(contract[contract_key])
        actual = constraints[constraint_name]
        if actual != expected:
            errors.append(
                f"Contract mismatch for `{constraint_name}` ({contract_key}):\n"
                f"  expected: {expected}\n"
                f"  actual:   {actual}"
            )

    return errors


def main() -> int:
    errors = check_contracts()
    if errors:
        for err in errors:
            print(err, file=sys.stderr)
        return 1
    print("OK: contracts/job-contract.json matches supabase/migrations/0001_init.sql")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
