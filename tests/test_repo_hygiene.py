from __future__ import annotations

import ast
from html.parser import HTMLParser
from pathlib import Path

from tests.comment_scanner import iter_repo_files
from tests.conftest import REPO_ROOT

MAX_LINES = 300
LINE_LIMIT_EXTENSIONS = {".py", ".sql", ".rs", ".ts", ".tsx", ".css", ".html", ".sh", ".svg"}

REQUIRED_OSS_FILES = (
    "README.md",
    "AGENTS.md",
    "CONTRIBUTING.md",
    "CODE_OF_CONDUCT.md",
    "SECURITY.md",
    "CHANGELOG.md",
    "LICENSE",
    ".github/workflows/ci.yml",
    ".github/PULL_REQUEST_TEMPLATE.md",
    ".github/ISSUE_TEMPLATE/bug_report.yml",
    ".github/ISSUE_TEMPLATE/feature_request.yml",
    ".github/ISSUE_TEMPLATE/config.yml",
)

LEGACY_FILES = (
    "config.py",
    "app.py",
    "requirements.txt",
    "ui/streamlit_ui.py",
    "ui/account_manager.py",
)

LEGACY_TOKENS = (
    "GROQ_" + "API_KEY",
    "YOUTUBE_" + "API_KEY",
    "Instagram-Agent-" + "Github",
    "insta-" + "agent",
    "Insta-" + "Agent",
    "insta_" + "agent",
)


class _IndexHtmlInspector(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.inline_handlers: list[str] = []
        self.module_scripts: list[str] = []
        self.local_refs: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        for key in attr_map:
            if key.startswith("on"):
                self.inline_handlers.append(f"<{tag} {key}=...>")
        if tag.lower() == "script" and attr_map.get("type") == "module" and attr_map.get("src"):
            self.module_scripts.append(attr_map["src"])
        for ref_attr in ("src", "href"):
            val = attr_map.get(ref_attr)
            if not val:
                continue
            if val.startswith(("http://", "https://", "data:", "#", "mailto:")):
                continue
            self.local_refs.append(val)


def _resolve_frontend_ref(ref: str) -> bool:
    rel = ref.split("?", 1)[0].split("#", 1)[0].lstrip("/")
    candidates = [
        REPO_ROOT / "frontend" / rel,
        REPO_ROOT / "frontend" / "public" / rel,
    ]
    return any(p.is_file() for p in candidates)


def test_all_source_and_test_files_within_line_limit() -> None:
    over: list[str] = []
    for path in iter_repo_files(REPO_ROOT, LINE_LIMIT_EXTENSIONS):
        count = len(path.read_text(encoding="utf-8").splitlines())
        if count > MAX_LINES:
            rel = path.relative_to(REPO_ROOT).as_posix()
            over.append(f"{rel}: {count} lines (max {MAX_LINES})")
    assert not over, "Files exceeding line limit:\n" + "\n".join(over)


def test_required_oss_files_exist() -> None:
    missing = [rel for rel in REQUIRED_OSS_FILES if not (REPO_ROOT / rel).is_file()]
    assert not missing, "Missing required OSS files:\n" + "\n".join(missing)


def test_frontend_index_html_hygiene() -> None:
    index_path = REPO_ROOT / "frontend" / "index.html"
    inspector = _IndexHtmlInspector()
    inspector.feed(index_path.read_text(encoding="utf-8"))
    inspector.close()

    assert not inspector.inline_handlers, f"Inline handlers: {inspector.inline_handlers}"
    assert inspector.module_scripts, "Missing <script type='module' src='...'> entrypoint"
    missing_refs = [ref for ref in inspector.local_refs if not _resolve_frontend_ref(ref)]
    assert not missing_refs, f"Unresolved frontend/index.html refs: {missing_refs}"


def test_no_stale_legacy_files_or_branding() -> None:
    found_files = [rel for rel in LEGACY_FILES if (REPO_ROOT / rel).exists()]
    assert not found_files, f"Legacy files present: {found_files}"

    self_path = Path(__file__).resolve()
    hits: list[str] = []
    for path in iter_repo_files(REPO_ROOT):
        if path.resolve() == self_path:
            continue
        text = path.read_text(encoding="utf-8")
        for token in LEGACY_TOKENS:
            if token in text:
                hits.append(f"{path.relative_to(REPO_ROOT).as_posix()}:{token}")
    assert not hits, "Stale branding tokens found:\n" + "\n".join(hits)


def _module_name_for(path: Path) -> str:
    rel = path.relative_to(REPO_ROOT).with_suffix("")
    parts = list(rel.parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def test_no_circular_imports_in_sidecar() -> None:
    sidecar_dir = REPO_ROOT / "sidecar"
    py_files = iter_repo_files(sidecar_dir, {".py"})
    modules = {_module_name_for(p): p for p in py_files}
    graph: dict[str, set[str]] = {mod: set() for mod in modules}

    for mod, path in modules.items():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name in modules and alias.name != mod:
                        graph[mod].add(alias.name)
            elif isinstance(node, ast.ImportFrom) and node.module:
                if node.module.startswith("sidecar") and node.module in modules:
                    if node.module != mod:
                        graph[mod].add(node.module)
                for alias in node.names:
                    full = f"{node.module}.{alias.name}"
                    if full in modules and full != mod:
                        graph[mod].add(full)

    visiting: set[str] = set()
    visited: set[str] = set()
    stack: list[str] = []
    cycles: list[str] = []

    def dfs(node: str) -> None:
        visiting.add(node)
        stack.append(node)
        for nxt in sorted(graph[node]):
            if nxt in visiting:
                idx = stack.index(nxt)
                cycles.append(" -> ".join([*stack[idx:], nxt]))
            elif nxt not in visited:
                dfs(nxt)
        stack.pop()
        visiting.remove(node)
        visited.add(node)

    for mod in sorted(graph):
        if mod not in visited:
            dfs(mod)

    assert not cycles, "Circular imports in sidecar:\n" + "\n".join(cycles)
