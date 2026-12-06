"""M8b security checks on the journal app's files (D55, acceptance 8). The Worker's own tests
(journal_app/test) check the same page at runtime, including the content security policy."""

from __future__ import annotations

import re
import tomllib

from coach.config import REPO_ROOT

APP = REPO_ROOT / "journal_app"
PUBLIC = APP / "public"
HTML_SINKS = re.compile(
    r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|DOMParser|createContextualFragment"
    r"|\beval\s*\(|new\s+Function\s*\(|srcdoc|setHTML"
)


def test_worker_logs_traces_and_logpush_are_off():
    config = tomllib.loads((APP / "wrangler.toml").read_text(encoding="utf-8"))
    observability = config["observability"]
    assert observability["enabled"] is False
    assert observability["logs"] == {"enabled": False, "invocation_logs": False, "persist": False}
    assert observability["traces"] == {"enabled": False, "persist": False}
    assert observability["issues"] == {"enabled": False}
    assert config["logpush"] is False
    assert "tail_consumers" not in config
    assert config["send_metrics"] is False


def test_no_script_builds_html_from_data():
    for path in [*PUBLIC.glob("*.js"), *(APP / "src").glob("*.js")]:
        source = path.read_text(encoding="utf-8")
        assert HTML_SINKS.search(source) is None, f"{path.name}: {HTML_SINKS.search(source)}"


def test_nothing_logged_from_worker_code():
    for path in (APP / "src").glob("*.js"):
        assert "console." not in path.read_text(encoding="utf-8"), path.name


def test_page_has_no_inline_script_style_or_handlers():
    html = (PUBLIC / "index.html").read_text(encoding="utf-8")
    scripts = re.findall(r"<script([^>]*)>(.*?)</script>", html, re.DOTALL)
    assert scripts and all('src="/' in attrs and not body.strip() for attrs, body in scripts)
    assert "<style" not in html and " style=" not in html
    assert re.search(r"\son\w+\s*=", html) is None


def test_the_policy_allows_no_inline_code_and_no_other_origin():
    source = (APP / "src" / "worker.js").read_text(encoding="utf-8")
    block = source[source.index("CONTENT_SECURITY_POLICY") :]
    block = block[: block.index('.join("; ")')]
    directives = dict(
        (d.split(" ", 1)[0], d.split(" ", 1)[1]) for d in re.findall(r'"([a-z-]+ [^"]+)"', block)
    )
    assert directives["default-src"] == "'none'"
    assert directives["script-src"] == "'self'" and directives["style-src"] == "'self'"
    assert directives["frame-ancestors"] == "'none'"
    assert "unsafe" not in block and "http" not in block
