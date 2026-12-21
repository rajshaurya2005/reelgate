from __future__ import annotations

from tests.comment_scanner import scan_repo, scan_text
from tests.conftest import REPO_ROOT


def test_repo_has_zero_comments() -> None:
    violations = scan_repo(REPO_ROOT)
    assert not violations, "Comments found:\n" + "\n".join(violations)


def test_scanner_avoids_false_positives() -> None:
    assert scan_text('url = "https://example.com/#frag"\n', ".py") == []
    assert (
        scan_text("const u = `https://example.com/${a}`;\nconst r = /https?:\\/\\//;\n", ".ts")
        == []
    )
    assert (
        scan_text("export const C = () => <span>http://127.0.0.1:{80}/mcp</span>;\n", ".tsx") == []
    )
    assert (
        scan_text(
            "fn f<'a>(s: &'a str) -> &'a str { let _ = r#\"// not\"#; let _ = 'x'; s }\n", ".rs"
        )
        == []
    )
    assert scan_text("a { background: url(https://example.com/a.png); }\n", ".css") == []
    assert scan_text("SELECT '-- not a comment', '/* also not */';\n", ".sql") == []
    assert scan_text('#!/usr/bin/env bash\necho "# ok" "${#arr[@]}"\n', ".sh") == []
    assert scan_text('<div data-url="https://example.com">ok</div>\n', ".html") == []


def test_scanner_catches_real_comments() -> None:
    assert scan_text("x = 1  # noqa\n", ".py") == [(1, "py-comment")]
    assert scan_text('conn.execute("SELECT 1 -- bad")\n', ".py") == [(1, "py-sql-line-comment")]
    assert scan_text("const x = 1; // @ts-ignore\n", ".ts") == [(1, "js-line-comment")]
    assert scan_text("export const C = () => <span>{/* bad */}</span>;\n", ".tsx") == [
        (1, "js-block-comment")
    ]
    assert scan_text("/* eslint-disable */\nconst y = 2;\n", ".js") == [(1, "js-block-comment")]
    assert scan_text("/// doc\nfn a() {}\n", ".rs") == [(1, "rs-line-comment")]
    assert scan_text("//! inner\n", ".rs") == [(1, "rs-line-comment")]
    assert scan_text("a { /* nope */ color: red; }\n", ".css") == [(1, "css-block-comment")]
    assert scan_text("SELECT 1 -- c\n/* b */\n", ".sql") == [
        (1, "sql-line-comment"),
        (2, "sql-block-comment"),
    ]
    assert scan_text("#!/usr/bin/env bash\n# nope\necho ok\n", ".sh") == [(2, "sh-comment")]
    assert scan_text(
        "<!-- nope -->\n<script>// js</script>\n<style>/* css */</style>\n", ".html"
    ) == [
        (1, "html-comment"),
        (2, "js-line-comment"),
        (3, "css-block-comment"),
    ]
