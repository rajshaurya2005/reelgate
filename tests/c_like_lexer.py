from __future__ import annotations

_JS_REGEX_KEYWORDS = {
    "return",
    "throw",
    "case",
    "typeof",
    "void",
    "delete",
    "in",
    "instanceof",
    "new",
    "of",
    "await",
    "yield",
    "else",
}

Finding = tuple[int, str]


def _scan_quoted_escape(text: str, start: int, quote: str, line: int) -> tuple[int, int]:
    n = len(text)
    i = start + 1
    while i < n:
        ch = text[i]
        if ch == "\\":
            if i + 1 < n and text[i + 1] == "\n":
                line += 1
            i += 2
            continue
        if ch == "\n":
            line += 1
        if ch == quote:
            return i + 1, line
        i += 1
    return n, line


def _scan_rs_raw_string(text: str, start: int, line: int) -> tuple[int, int] | None:
    n = len(text)
    i = start + (1 if text[start] in ("b", "c") else 0)
    if i >= n or text[i] != "r":
        return None
    i += 1
    hashes = 0
    while i < n and text[i] == "#":
        hashes += 1
        i += 1
    if i >= n or text[i] != '"':
        return None
    i += 1
    closing = '"' + ("#" * hashes)
    end = text.find(closing, i)
    if end == -1:
        return n, line + text[i:].count("\n")
    return end + len(closing), line + text[i:end].count("\n")


def _scan_rs_char_or_lifetime(text: str, start: int, line: int) -> tuple[int, int]:
    n = len(text)
    if start + 1 >= n:
        return start + 1, line
    if text[start + 1] == "\\":
        i = start + 2
        if i < n and text[i] == "u" and i + 1 < n and text[i + 1] == "{":
            close = text.find("}", i)
            i = close + 1 if close != -1 else n
        elif i < n and text[i] == "x":
            i += 3
        else:
            i += 1
        if i < n and text[i] == "'":
            return i + 1, line
        return start + 1, line
    if start + 2 < n and text[start + 2] == "'" and text[start + 1] != "\n":
        return start + 3, line
    j = start + 1
    while j < n and (text[j].isalnum() or text[j] == "_"):
        j += 1
    return max(j, start + 1), line


def _scan_js_regex(text: str, start: int, line: int) -> tuple[int, int]:
    n = len(text)
    i = start + 1
    in_class = False
    while i < n:
        ch = text[i]
        if ch == "\\":
            i += 2
            continue
        if ch == "\n":
            return start + 1, line
        if ch == "[":
            in_class = True
        elif ch == "]":
            in_class = False
        elif ch == "/" and not in_class:
            i += 1
            while i < n and text[i].isalpha():
                i += 1
            return i, line
        i += 1
    return n, line


_JSX_URL_SCHEMES = ("http:", "https:", "ws:", "wss:")


def _is_jsx_url_slashes(text: str, slash_idx: int) -> bool:
    if slash_idx + 2 >= len(text) or text[slash_idx + 2] in (" ", "\t", "\r", "\n"):
        return False
    for scheme in _JSX_URL_SCHEMES:
        start = slash_idx - len(scheme)
        if start < 0:
            continue
        if text[start:slash_idx].lower() == scheme:
            if start == 0 or not (text[start - 1].isalnum() or text[start - 1] == "_"):
                return True
    return False


def scan_c_like(
    text: str,
    *,
    mode: str,
    line_offset: int = 0,
    allow_jsx_urls: bool = False,
) -> list[Finding]:
    findings: list[Finding] = []
    n = len(text)
    i = 0
    line = 1 + line_offset
    tpl_brace_stack: list[int] = []
    in_tpl = False
    can_start_regex = True

    while i < n:
        ch = text[i]
        if in_tpl:
            if ch == "\\":
                line += 1 if i + 1 < n and text[i + 1] == "\n" else 0
                i += 2
            elif ch == "\n":
                line += 1
                i += 1
            elif ch == "`":
                in_tpl = False
                can_start_regex = False
                i += 1
            elif ch == "$" and i + 1 < n and text[i + 1] == "{":
                tpl_brace_stack.append(0)
                in_tpl = False
                can_start_regex = True
                i += 2
            else:
                i += 1
            continue

        if ch == "\n":
            line += 1
            i += 1
            continue
        if ch in (" ", "\t", "\r"):
            i += 1
            continue

        if mode == "rs" and ch in ("r", "b", "c"):
            raw = _scan_rs_raw_string(text, i, line)
            if raw is not None:
                i, line = raw
                can_start_regex = False
                continue

        if ch == '"':
            i, line = _scan_quoted_escape(text, i, '"', line)
            can_start_regex = False
            continue
        if ch == "'":
            if mode == "rs":
                i, line = _scan_rs_char_or_lifetime(text, i, line)
            else:
                i, line = _scan_quoted_escape(text, i, "'", line)
            can_start_regex = False
            continue
        if mode == "js" and ch == "`":
            in_tpl = True
            i += 1
            continue

        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            findings.append((line, f"{mode}-block-comment"))
            i += 2
            while i < n:
                if text[i] == "\n":
                    line += 1
                if text[i] == "*" and i + 1 < n and text[i + 1] == "/":
                    i += 2
                    break
                i += 1
            continue
        if mode in ("js", "rs") and ch == "/" and i + 1 < n and text[i + 1] == "/":
            if allow_jsx_urls and _is_jsx_url_slashes(text, i):
                i += 2
                can_start_regex = False
                continue
            findings.append((line, f"{mode}-line-comment"))
            i += 2
            while i < n and text[i] != "\n":
                i += 1
            continue
        if mode == "js" and ch == "/" and can_start_regex:
            end_i, line = _scan_js_regex(text, i, line)
            if end_i > i + 1:
                i = end_i
                can_start_regex = False
                continue
        if mode == "css" and ch == "u" and text[i : i + 4].lower() == "url(":
            close = text.find(")", i + 4)
            if close != -1:
                line += text[i:close].count("\n")
                i = close + 1
                continue

        if mode == "js" and ch == "{" and tpl_brace_stack:
            tpl_brace_stack[-1] += 1
            can_start_regex = True
            i += 1
            continue
        if mode == "js" and ch == "}" and tpl_brace_stack:
            if tpl_brace_stack[-1] == 0:
                tpl_brace_stack.pop()
                in_tpl = True
            else:
                tpl_brace_stack[-1] -= 1
                can_start_regex = False
            i += 1
            continue

        if ch.isalpha() or ch in ("_", "$"):
            j = i + 1
            while j < n and (text[j].isalnum() or text[j] in ("_", "$")):
                j += 1
            can_start_regex = mode == "js" and text[i:j] in _JS_REGEX_KEYWORDS
            i = j
            continue
        if ch.isdigit():
            i += 1
            can_start_regex = False
            continue
        can_start_regex = ch in "([{,;:?=!&|^~+-*%<>"
        i += 1
    return findings
