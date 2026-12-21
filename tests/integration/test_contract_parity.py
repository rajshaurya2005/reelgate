from __future__ import annotations

import re
from pathlib import Path

from tests.conftest import REPO_ROOT


def _read_glob(paths: list[Path]) -> str:
    return "\n".join(p.read_text(encoding="utf-8") for p in sorted(paths) if p.is_file())


def _extract_ts_union(types_ts: str, type_name: str) -> set[str]:
    match = re.search(rf"export type {type_name} =(.*?);", types_ts, re.DOTALL)
    assert match is not None, f"Missing TS union {type_name}"
    return set(re.findall(r'"([a-z_]+)"', match.group(1)))


def _extract_sql_check_values(schema_sql: str, column: str) -> set[str]:
    match = re.search(
        rf"\b{column}\s+TEXT\s+NOT\s+NULL.*?CHECK\s*\(\s*{column}\s+IN\s*\((.*?)\)\s*\)",
        schema_sql,
        re.DOTALL,
    )
    assert match is not None, f"Missing SQL CHECK constraint for {column}"
    return set(re.findall(r"'([a-z_]+)'", match.group(1)))


def _extract_sql_table_columns(schema_sql: str, table: str) -> set[str]:
    match = re.search(
        rf"CREATE TABLE IF NOT EXISTS {table}\s*\((.*?)\);",
        schema_sql,
        re.DOTALL,
    )
    assert match is not None, f"Missing table {table}"
    cols: set[str] = set()
    for raw_line in match.group(1).splitlines():
        line = raw_line.strip()
        if not line or line.startswith(("CHECK", "PRIMARY", "UNIQUE", "FOREIGN", ")")):
            continue
        token = line.split()[0].rstrip(",")
        if re.fullmatch(r"[a-z_]+", token):
            cols.add(token)
    return cols


def test_tauri_ipc_commands_parity() -> None:
    lib_rs = (REPO_ROOT / "src-tauri" / "src" / "lib.rs").read_text(encoding="utf-8")
    ipc_rs = _read_glob(list((REPO_ROOT / "src-tauri" / "src" / "ipc").glob("*.rs")))
    ipc_ts = (REPO_ROOT / "frontend" / "src" / "lib" / "ipc.ts").read_text(encoding="utf-8")

    handler_block = re.search(r"generate_handler!\[(.*?)\]", lib_rs, re.DOTALL)
    assert handler_block is not None
    rust_commands = set(re.findall(r"ipc::([a-z0-9_]+)", handler_block.group(1)))
    tauri_fn_defs = set(
        re.findall(r"#\[tauri::command[^\]]*\]\s*pub\s+async\s+fn\s+([a-z0-9_]+)", ipc_rs)
    )
    ts_invokes = set(re.findall(r'invoke(?:<[^>]+>)?\("([a-z0-9_]+)"', ipc_ts))

    assert len(rust_commands) == 24
    assert rust_commands == tauri_fn_defs
    assert rust_commands == ts_invokes


def test_internal_api_routes_parity() -> None:
    py_files = [REPO_ROOT / "sidecar" / "internal_api.py"]
    py_files.extend((REPO_ROOT / "sidecar" / "interfaces").glob("*.py"))
    internal_py = _read_glob(py_files)

    ipc_rs = _read_glob(list((REPO_ROOT / "src-tauri" / "src" / "ipc").glob("*.rs")))
    sidecar_rs = _read_glob(list((REPO_ROOT / "src-tauri" / "src" / "sidecar").glob("*.rs")))

    py_routes: set[tuple[str, str]] = set()
    for path, methods_str in re.findall(
        r'Route\("([^"]+)",\s*\w+,\s*methods=\[([^\]]+)\]\)', internal_py
    ):
        norm_path = re.sub(r"\{[^}]+\}", "{}", path)
        for method in re.findall(r'"([A-Z]+)"', methods_str):
            py_routes.add((method, norm_path))

    rust_calls: set[tuple[str, str]] = set()
    for method, fmt_path, lit_path in re.findall(
        r'Method::([A-Z]+),\s*(?:&format!\("([^"]+)"|"([^"]+)")', ipc_rs
    ):
        raw_path = fmt_path or lit_path
        if raw_path:
            rust_calls.add((method, re.sub(r"\{[^}]+\}", "{}", raw_path.split("?", 1)[0])))
    for path in re.findall(r'format!\("(/internal/[^"?]+)\?', ipc_rs):
        rust_calls.add(("GET", re.sub(r"\{[^}]+\}", "{}", path)))
    for path in re.findall(r"(/internal/[a-z-]+)", sidecar_rs):
        if path in {"/internal/health", "/internal/events"}:
            rust_calls.add(("GET", path))
        elif path == "/internal/shutdown":
            rust_calls.add(("POST", path))

    assert len(rust_calls) >= 14
    assert not (rust_calls - py_routes), f"Missing sidecar routes: {rust_calls - py_routes}"


def test_vault_routes_and_bootstrap_parity() -> None:
    vault_rs = _read_glob(list((REPO_ROOT / "src-tauri" / "src" / "vault").glob("*.rs")))
    ig_vault_py = (REPO_ROOT / "sidecar" / "engine" / "ig_vault.py").read_text(encoding="utf-8")

    rust_vault_routes = {
        (m.upper(), re.sub(r"\{[^}]+\}", "{}", p))
        for p, m in re.findall(r'\.route\("([^"]+)",\s*(get|post|put)\(', vault_rs)
    }
    py_vault_calls = {
        (m.upper(), re.sub(r"\{[^}]+\}", "{}", p))
        for m, p in re.findall(r'client\.(get|post|put)\(\s*f?"(/vault/[^"]+)"', ig_vault_py)
    }
    assert py_vault_calls == rust_vault_routes

    main_py = (REPO_ROOT / "sidecar" / "main.py").read_text(encoding="utf-8")
    sidecar_rs = _read_glob(list((REPO_ROOT / "src-tauri" / "src" / "sidecar").glob("*.rs")))

    req_block = re.search(r"REQUIRED_BOOTSTRAP_KEYS\s*=\s*\((.*?)\)", main_py, re.DOTALL)
    assert req_block is not None
    py_bootstrap = set(re.findall(r'"([a-z_]+)"', req_block.group(1)))

    struct_block = re.search(r"pub struct BootstrapPayload\s*\{(.*?)\}", sidecar_rs, re.DOTALL)
    assert struct_block is not None
    rs_bootstrap = set(re.findall(r"pub\s+([a-z_]+)\s*:", struct_block.group(1)))
    assert py_bootstrap == rs_bootstrap


def test_events_and_sqlite_schema_parity() -> None:
    core_files = list((REPO_ROOT / "sidecar" / "core").glob("*.py"))
    core_files.append(REPO_ROOT / "sidecar" / "orchestrator.py")
    core_py = _read_glob(core_files)
    sidecar_rs = _read_glob(list((REPO_ROOT / "src-tauri" / "src" / "sidecar").glob("*.rs")))
    ipc_ts = (REPO_ROOT / "frontend" / "src" / "lib" / "ipc.ts").read_text(encoding="utf-8")

    expected_py_events = {
        "job:updated",
        "approval:created",
        "account:challenge_required",
        "log:line",
    }
    py_events = set(re.findall(r'\.publish\(\s*"([^"]+)"', core_py))
    ts_events = set(re.findall(r'safeListen<[^>]+>\("([^"]+)"', ipc_ts))
    assert expected_py_events <= py_events
    assert len(ts_events) == 5
    assert expected_py_events | {"sidecar:status"} == ts_events
    assert 'emit("sidecar:status"' in sidecar_rs

    schema_sql = (REPO_ROOT / "sidecar" / "db" / "schema.sql").read_text(encoding="utf-8")
    types_ts = (REPO_ROOT / "frontend" / "src" / "types.ts").read_text(encoding="utf-8")
    assert _extract_ts_union(types_ts, "AccountStatus") == _extract_sql_check_values(
        schema_sql, "status"
    )
    assert _extract_ts_union(types_ts, "PostingMode") == _extract_sql_check_values(
        schema_sql, "posting_mode"
    )
    job_section = schema_sql[schema_sql.index("CREATE TABLE IF NOT EXISTS jobs") :]
    assert _extract_ts_union(types_ts, "JobStatus") == _extract_sql_check_values(
        job_section, "status"
    )
    assert _extract_ts_union(types_ts, "ReframeMode") == _extract_sql_check_values(
        job_section, "reframe_mode"
    )

    db_rs = _read_glob(list((REPO_ROOT / "src-tauri" / "src" / "db").glob("*.rs")))
    acc_cols = _extract_sql_table_columns(schema_sql, "accounts_meta")
    job_cols = _extract_sql_table_columns(schema_sql, "jobs")
    for col in re.findall(r"\ba\.([a-z_]+)", db_rs):
        assert col in acc_cols, f"Unknown accounts_meta column referenced in Rust: {col}"
    for col in (
        "job_id",
        "account_id",
        "idempotency_key",
        "video_id",
        "canonical_url",
        "title",
        "caption",
        "cover_timestamp_sec",
        "clip_start_sec",
        "clip_end_sec",
        "reframe_mode",
        "scheduled_for",
        "force_repost",
        "approval_required",
        "status",
        "progress_pct",
        "warnings_json",
        "local_video_path",
        "local_cover_path",
        "ig_media_id",
        "ig_permalink",
        "error_code",
        "error_message",
        "created_at",
        "updated_at",
    ):
        assert col in job_cols
        assert col in db_rs
