from __future__ import annotations

import ast
import io
import re
import tokenize
from html.parser import HTMLParser
from pathlib import Path

from tests.c_like_lexer import Finding, scan_c_like

SKIP_DIRS = {
    ".git",
    "node_modules",
    ".venv",
    "target",
    "dist",
    "build",
    "__pycache__",
    "gen",
    ".pytest_cache",
    ".ruff_cache",
}

SCAN_EXTENSIONS = {
    ".py",
    ".sql",
    ".rs",
    ".ts",
    ".tsx",
    ".js",
    ".mjs",
    ".css",
    ".html",
    ".svg",
    ".xml",
    ".sh",
}

_SQL_START_RE = re.compile(
    r"^\s*(?:SELECT|INSERT|UPDATE|DELETE|CREATE|ALTER|DROP|PRAGMA|WITH)\b",
    re.IGNORECASE,
)
_SQL_CLAUSE_RE = re.compile(
    r"\b(?:FROM|TABLE|INDEX|INTO|SET|WHERE|VALUES)\b",
    re.IGNORECASE,
)
_SQL_METHODS = {"execute", "executescript", "executemany"}


def iter_repo_files(root: Path, extensions: set[str] | None = None) -> list[Path]:
    exts = extensions or SCAN_EXTENSIONS
    files: list[Path] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        if any(part in SKIP_DIRS for part in path.relative_to(root).parts):
            continue
        if path.suffix in exts:
            files.append(path)
    return files


def scan_sql(text: str, line_offset: int = 0) -> list[Finding]:
    findings: list[Finding] = []
    n = len(text)
    i = 0
    line = 1 + line_offset
    while i < n:
        ch = text[i]
        if ch == "\n":
            line += 1
            i += 1
        elif ch in ("'", '"'):
            quote = ch
            i += 1
            while i < n:
                if text[i] == "\n":
                    line += 1
                if text[i] == quote:
                    if i + 1 < n and text[i + 1] == quote:
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
        elif ch == "-" and i + 1 < n and text[i + 1] == "-":
            findings.append((line, "sql-line-comment"))
            i += 2
            while i < n and text[i] != "\n":
                i += 1
        elif ch == "/" and i + 1 < n and text[i + 1] == "*":
            findings.append((line, "sql-block-comment"))
            i += 2
            while i < n:
                if text[i] == "\n":
                    line += 1
                if text[i] == "*" and i + 1 < n and text[i + 1] == "/":
                    i += 2
                    break
                i += 1
        else:
            i += 1
    return findings


def scan_shell(text: str) -> list[Finding]:
    findings: list[Finding] = []
    n = len(text)
    i = 0
    line = 1
    quote: str | None = None
    prev: str | None = None

    if text.startswith("#!"):
        nl = text.find("\n")
        if nl == -1:
            return []
        i = nl + 1
        line = 2
        prev = "\n"

    while i < n:
        ch = text[i]
        if quote == "'":
            if ch == "'":
                quote = None
        elif quote == '"':
            if ch == "\\" and i + 1 < n:
                line += 1 if text[i + 1] == "\n" else 0
                i += 2
                prev = ""
                continue
            if ch == '"':
                quote = None
        else:
            if ch == "\\" and i + 1 < n:
                line += 1 if text[i + 1] == "\n" else 0
                i += 2
                prev = ""
                continue
            if ch in ("'", '"'):
                quote = ch
            elif ch == "#" and (prev is None or prev in "\n \t;&|()"):
                findings.append((line, "sh-comment"))
                while i < n and text[i] != "\n":
                    i += 1
                continue
        if ch == "\n":
            line += 1
        prev = ch
        i += 1
    return findings


def scan_python(text: str) -> list[Finding]:
    findings: list[Finding] = []
    seen: set[Finding] = set()
    for tok in tokenize.generate_tokens(io.StringIO(text).readline):
        if tok.type == tokenize.COMMENT:
            item = (tok.start[0], "py-comment")
            if item not in seen:
                seen.add(item)
                findings.append(item)
        elif tok.type == tokenize.STRING and tok.string.startswith(
            ('"""', "'''", 'r"""', "r'''", 'f"""', "f'''")
        ):
            try:
                val = ast.literal_eval(tok.string)
            except Exception:
                val = None
            if isinstance(val, str) and _SQL_START_RE.match(val) and _SQL_CLAUSE_RE.search(val):
                for ln, kind in scan_sql(val, line_offset=tok.start[0] - 1):
                    item = (ln, f"py-{kind}")
                    if item not in seen:
                        seen.add(item)
                        findings.append(item)

    tree = ast.parse(text)
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in _SQL_METHODS
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
        ):
            for ln, kind in scan_sql(node.args[0].value, line_offset=node.args[0].lineno - 1):
                item = (ln, f"py-{kind}")
                if item not in seen:
                    seen.add(item)
                    findings.append(item)
    return sorted(findings)


class _MarkupCommentParser(HTMLParser):
    def __init__(self, mode: str) -> None:
        super().__init__(convert_charrefs=False)
        self.mode = mode
        self.findings: list[Finding] = []
        self._block_mode: str | None = None
        self._block_line = 1
        self._block_buf: list[str] = []

    def handle_comment(self, data: str) -> None:
        self.findings.append((self.getpos()[0], f"{self.mode}-comment"))

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower = tag.lower()
        if lower in ("script", "style"):
            self._block_mode = "js" if lower == "script" else "css"
            self._block_line = self.getpos()[0]
            self._block_buf = []

    def handle_data(self, data: str) -> None:
        if self._block_mode is not None:
            self._block_buf.append(data)

    def handle_endtag(self, tag: str) -> None:
        lower = tag.lower()
        if (lower == "script" and self._block_mode == "js") or (
            lower == "style" and self._block_mode == "css"
        ):
            body = "".join(self._block_buf)
            self.findings.extend(
                scan_c_like(body, mode=self._block_mode, line_offset=self._block_line - 1)
            )
            self._block_mode = None
            self._block_buf = []


def scan_markup(text: str, *, mode: str) -> list[Finding]:
    parser = _MarkupCommentParser(mode)
    parser.feed(text)
    parser.close()
    return parser.findings


def scan_text(text: str, suffix: str) -> list[Finding]:
    if suffix == ".py":
        return scan_python(text)
    if suffix in (".js", ".mjs", ".ts", ".tsx"):
        return scan_c_like(text, mode="js", allow_jsx_urls=(suffix == ".tsx"))
    if suffix == ".rs":
        return scan_c_like(text, mode="rs")
    if suffix == ".css":
        return scan_c_like(text, mode="css")
    if suffix == ".sql":
        return scan_sql(text)
    if suffix == ".sh":
        return scan_shell(text)
    if suffix in (".html", ".svg", ".xml"):
        return scan_markup(text, mode=suffix.lstrip("."))
    return []


def scan_repo(root: Path) -> list[str]:
    violations: list[str] = []
    for path in iter_repo_files(root):
        rel = path.relative_to(root).as_posix()
        text = path.read_text(encoding="utf-8")
        for line, kind in scan_text(text, path.suffix):
            violations.append(f"{rel}:{line}:{kind}")
    return violations
