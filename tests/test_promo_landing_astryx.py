# -*- coding: utf-8 -*-
"""
Black-box acceptance & responsive verification tests for the Astryx-redesigned
promo landing page (`GET /`, `templates/promo_landing.html`,
`shopping_mall/static/css/astryx_mall.css`).

Covers SPEC.md §6:
1. Static & syntax integrity (forbidden/required strings, no inline Jinja in
   style/<script>, balanced HTML tags & unique IDs via html.parser + bs4,
   balanced CSS braces & .ax-promo-* cascade/scroll/!important rules).
2. HTTP & multi-state rendering contracts (`anon`, `PENDING`, `APPROVED`,
   `SUSPENDED`, `REJECTED`, `ADMIN`, dynamic Host -> `mall_public_url`,
   desktop & mobile quick-button link contracts, zero legacy links).
3. Playwright desktop (`1280x800`, `1440x900`) & mobile (`375x812`, `390x844`)
   E2E checks: zero pageerror/console.error/same-origin HTTP>=400, zero
   horizontal overflow, zero main-body internal vertical scroll containers,
   visible control bounds/non-occlusion/clickability & mobile >=44px touch
   targets, interactive tabs/FAQ/mobile drawer, and desktop/mobile screenshots.
"""

from __future__ import annotations

import os
import re
import shutil
import sys
import tempfile
import threading
from html.parser import HTMLParser
from pathlib import Path

import pytest
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright
from werkzeug.serving import make_server

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))
MALL_DIR = ROOT_DIR / "shopping_mall"
if str(MALL_DIR) not in sys.path:
    sys.path.insert(0, str(MALL_DIR))

import database  # noqa: E402
import live_commerce_server  # noqa: E402
import mall_database  # noqa: E402
import security_core  # noqa: E402
import tenant_provisioning  # noqa: E402
import tenant_runtime  # noqa: E402

PROMO_TEMPLATE_PATH = ROOT_DIR / "templates" / "promo_landing.html"
ASTRYX_CSS_PATH = MALL_DIR / "static" / "css" / "astryx_mall.css"

PROTECTED_DB_FILES = [
    ROOT_DIR / "live_commerce.db",
    MALL_DIR / "shopping_mall.db",
]

HTML_VOID_ELEMENTS = frozenset(
    {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    }
)

FORBIDDEN_TEMPLATE_STRINGS = (
    "골라방",
    "THE VINE LIVE MALL",
    "mall_light_theme.css",
    "light_theme.css",
    "#2563eb",
    'href="/portal"',
    "href='/portal'",
    'href="/overlay/studio"',
    "href='/overlay/studio'",
    "/auth/login?next=/portal",
    "onclick=",
    "onchange=",
)

REQUIRED_TEMPLATE_STRINGS = (
    "/static/css/astryx_mall.css",
    "Live Bridge",
    "ax-logo-mark",
    "① 서비스 소개",
    "② 쇼핑몰 구경하기",
    "③ 내 방송실",
    "어떤 기능이 있나요? 눌러서 살펴보세요",
)


class _StrictTagBalanceParser(HTMLParser):
    """Verify every non-void HTML/SVG open tag is properly closed in LIFO order."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[tuple[str, int]] = []
        self.errors: list[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        t = tag.lower()
        if t in HTML_VOID_ELEMENTS:
            return
        line, _ = self.getpos()
        self.stack.append((t, line))

    def handle_startendtag(self, tag: str, attrs) -> None:
        return

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in HTML_VOID_ELEMENTS:
            return
        line, _ = self.getpos()
        if not self.stack:
            self.errors.append(f"Unexpected closing </{t}> at line {line} (empty stack)")
            return
        top_tag, top_line = self.stack.pop()
        if top_tag != t:
            self.errors.append(
                f"Mismatched closing </{t}> at line {line}; expected </{top_tag}> (opened line {top_line})"
            )


def _assert_balanced_html_and_unique_ids(html_text: str, label: str = "") -> BeautifulSoup:
    parser = _StrictTagBalanceParser()
    parser.feed(html_text)
    parser.close()
    assert not parser.errors, f"[{label}] HTML tag errors: {parser.errors}"
    assert not parser.stack, f"[{label}] Unclosed HTML tags remaining: {parser.stack}"

    soup = BeautifulSoup(html_text, "html.parser")
    seen_ids: dict[str, int] = {}
    for el in soup.find_all(id=True):
        el_id = str(el.get("id") or "").strip()
        if el_id:
            seen_ids[el_id] = seen_ids.get(el_id, 0) + 1
    dups = {k: v for k, v in seen_ids.items() if v > 1}
    assert not dups, f"[{label}] Duplicate element IDs found: {dups}"
    return soup


def _snapshot_protected_files() -> dict[Path, tuple[bool, int, int]]:
    snap: dict[Path, tuple[bool, int, int]] = {}
    for p in PROTECTED_DB_FILES:
        if p.exists():
            st = p.stat()
            snap[p] = (True, st.st_size, st.st_mtime_ns)
        else:
            snap[p] = (False, -1, -1)
    return snap


def _get_session_csrf(client, get_path: str) -> str:
    resp = client.get(get_path)
    assert resp.status_code == 200
    with client.session_transaction() as sess:
        tok = sess.get("_csrf_token") or ""
        if not tok:
            tok = security_core.get_csrf_token(sess)
    return tok


def _login_studio_user(client, username: str, password: str = "SellerPass123!"):
    csrf_tok = _get_session_csrf(client, "/auth/login")
    return client.post(
        "/auth/login",
        json={"login_id": username, "password": password, "csrf_token": csrf_tok},
        headers={"X-CSRF-Token": csrf_tok},
        follow_redirects=False,
    )


@pytest.fixture
def isolated_env(monkeypatch):
    before_snap = _snapshot_protected_files()
    tmp_dir = tempfile.mkdtemp(prefix="promo_astryx_")
    obs_db_path = os.path.join(tmp_dir, "live_commerce.db")
    mall_db_path = os.path.join(tmp_dir, "shopping_mall.db")

    monkeypatch.setattr(database, "DB_PATH", obs_db_path)
    database.init_db(reset=True, db_path=obs_db_path)
    database.ensure_default_studio_admin()

    admin_res = database.create_studio_user_by_admin(
        username="promo_platform_admin",
        email="promo_admin@example.com",
        password="AdminPassword123!",
        display_name="프로모플랫폼관리자",
        role="ADMIN",
        status="APPROVED",
    )
    assert admin_res.get("ok"), admin_res

    monkeypatch.setattr(mall_database, "MALL_DB_PATH", mall_db_path)
    mall_database.init_mall_db(db_path=mall_db_path, create_default_admin=True)

    monkeypatch.setattr(tenant_provisioning, "PROJECT_ROOT", tmp_dir)
    monkeypatch.setenv("MALL_PUBLIC_URL", "https://shop.hq-example.com")
    monkeypatch.setattr(live_commerce_server, "MALL_PUBLIC_URL", "https://shop.hq-example.com")

    tenant_runtime._tenant_token_epochs.clear()
    tenant_runtime._tenant_stream_stopped.clear()
    tenant_runtime._tenant_runtime_states.clear()
    live_commerce_server._cached_tenant_cam_tokens.clear()
    live_commerce_server._cached_tenant_ov_tokens.clear()
    security_core.rate_limiter._hits.clear()

    live_commerce_server.app.config["TESTING"] = True
    try:
        yield tmp_dir
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        after_snap = _snapshot_protected_files()
        assert after_snap == before_snap, "Workspace DB files were modified by isolated test!"


@pytest.fixture
def live_promo_server(isolated_env):
    srv = make_server("127.0.0.1", 0, live_commerce_server.app, threaded=True)
    if hasattr(srv, "daemon_threads"):
        srv.daemon_threads = True
    port = srv.server_port
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}", isolated_env
    finally:
        srv.shutdown()
        thread.join(timeout=5)


# ==========================================================================
# 1. Static & Syntax Integrity
# ==========================================================================
def test_promo_landing_static_compliance_and_html_syntax():
    assert PROMO_TEMPLATE_PATH.exists(), f"Missing template: {PROMO_TEMPLATE_PATH}"
    raw_html = PROMO_TEMPLATE_PATH.read_text(encoding="utf-8")
    raw_lower = raw_html.lower()

    for forbidden in FORBIDDEN_TEMPLATE_STRINGS:
        assert forbidden.lower() not in raw_lower, f"Forbidden string present in promo_landing.html: {forbidden!r}"

    for required in REQUIRED_TEMPLATE_STRINGS:
        assert required in raw_html, f"Required string missing from promo_landing.html: {required!r}"

    # No inline <style> block in promo_landing.html (SSOT CSS only)
    assert "<style" not in raw_lower, "promo_landing.html must not contain inline <style> blocks"

    # No Jinja delimiters inside inline style="..." or <script>...</script>
    soup_raw = BeautifulSoup(raw_html, "html.parser")
    for el in soup_raw.find_all(attrs={"style": True}):
        style_val = str(el.get("style") or "")
        assert "{{" not in style_val and "{%" not in style_val, (
            f"Jinja inside inline style attribute is forbidden: {style_val!r}"
        )
    for script_el in soup_raw.find_all("script"):
        script_body = script_el.string or script_el.get_text() or ""
        assert "{{" not in script_body and "{%" not in script_body, (
            "Jinja inside <script> tag is forbidden"
        )


def test_astryx_css_syntax_and_promo_scope_constraints():
    assert ASTRYX_CSS_PATH.exists(), f"Missing CSS file: {ASTRYX_CSS_PATH}"
    css_text = ASTRYX_CSS_PATH.read_text(encoding="utf-8")

    # Strip comments and verify balanced { } braces while respecting string literals
    stripped = re.sub(r"/\*[\s\S]*?\*/", "", css_text)
    depth = 0
    in_quote: str | None = None
    escaped = False
    for idx, ch in enumerate(stripped):
        if escaped:
            escaped = False
            continue
        if in_quote:
            if ch == "\\":
                escaped = True
            elif ch == in_quote:
                in_quote = None
            continue
        if ch in ("'", '"'):
            in_quote = ch
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            assert depth >= 0, f"Unmatched '}}' in astryx_mall.css near offset {idx}"
    assert in_quote is None, f"Unclosed string quote ({in_quote}) in astryx_mall.css"
    assert depth == 0, f"Unbalanced CSS braces in astryx_mall.css (remaining depth={depth})"

    # Verify .ax-promo-* section exists before .ax-is-hidden and follows design rules
    first_promo_idx = css_text.find(".ax-promo-")
    assert first_promo_idx != -1, "Missing .ax-promo-* styles in astryx_mall.css"
    last_promo_idx = css_text.rfind(".ax-promo-")
    hidden_idx = css_text.rfind(".ax-is-hidden")
    assert hidden_idx != -1, "Missing .ax-is-hidden in astryx_mall.css"
    assert last_promo_idx < hidden_idx, (
        ".ax-is-hidden must appear AFTER all .ax-promo-* rules to preserve cascade priority"
    )

    promo_block_start = css_text.rfind("body.ax-promo-page", 0, first_promo_idx + 1)
    if promo_block_start == -1:
        promo_block_start = first_promo_idx
    promo_block = css_text[promo_block_start:hidden_idx]

    assert not re.search(r"overflow-y\s*:\s*(auto|scroll)", promo_block, re.IGNORECASE), (
        "Prohibited overflow-y: auto/scroll found inside .ax-promo-* CSS block"
    )
    assert "!important" not in promo_block.lower(), (
        "Prohibited !important found inside .ax-promo-* CSS block"
    )


# ==========================================================================
# 2. HTTP & Multi-State Rendering Contracts
# ==========================================================================
def test_promo_http_routes_and_dynamic_host_mall_url(isolated_env, monkeypatch):
    client = live_commerce_server.app.test_client()

    r_css = client.get("/static/css/astryx_mall.css")
    assert r_css.status_code == 200
    assert "text/css" in (r_css.headers.get("Content-Type") or "").lower()
    css_body = r_css.get_data(as_text=True)
    assert "--ax-accent-primary" in css_body
    assert ".ax-promo-" in css_body

    # Dynamic Host -> mall_public_url (:6001), no localhost:6000 / localhost:3000
    monkeypatch.delenv("MALL_PUBLIC_URL", raising=False)
    monkeypatch.setattr(live_commerce_server, "MALL_PUBLIC_URL", "")
    monkeypatch.setenv("MALL_PORT", "6001")

    r_host = client.get("/", headers={"Host": "203.0.113.55:6000"})
    assert r_host.status_code == 200
    html_host = r_host.get_data(as_text=True)
    assert "http://203.0.113.55:6001" in html_host
    assert "localhost:6000" not in html_host
    assert "localhost:3000" not in html_host


def test_promo_multi_state_rendering_and_link_contracts(isolated_env):
    client = live_commerce_server.app.test_client()
    mall_url = "https://shop.hq-example.com"

    def _fetch_and_validate(state_label: str) -> tuple[str, set[str]]:
        resp = client.get("/")
        assert resp.status_code == 200, f"[{state_label}] GET / returned {resp.status_code}"
        html_text = resp.get_data(as_text=True)
        for forbidden in FORBIDDEN_TEMPLATE_STRINGS:
            assert forbidden.lower() not in html_text.lower(), (
                f"[{state_label}] Forbidden string {forbidden!r} in rendered HTML"
            )
        for required in REQUIRED_TEMPLATE_STRINGS:
            assert required in html_text, (
                f"[{state_label}] Required string {required!r} missing from rendered HTML"
            )
        assert "localhost:6000" not in html_text
        assert "localhost:3000" not in html_text
        soup = _assert_balanced_html_and_unique_ids(html_text, label=state_label)
        hrefs = {str(a.get("href") or "").strip() for a in soup.find_all("a", href=True)}
        return html_text, hrefs

    # 1) anon
    html_anon, hrefs_anon = _fetch_and_validate("anon")
    assert "/auth/register" in hrefs_anon
    assert "/auth/login" in hrefs_anon
    assert "/admin/login" in hrefs_anon
    assert mall_url in hrefs_anon
    assert f"{mall_url}/live" in hrefs_anon
    assert "/portal" not in hrefs_anon
    assert "/overlay/studio" not in hrefs_anon
    mobile_quick_anon = BeautifulSoup(html_anon, "html.parser").select_one(
        ".ax-promo-mobile-actions a.ax-util-btn"
    )
    assert mobile_quick_anon is not None
    assert mobile_quick_anon.get("href") == "/auth/register"

    # Create broadcaster for PENDING -> APPROVED -> SUSPENDED -> REJECTED transitions
    reg = database.create_studio_user(
        username="promoseller",
        email="promoseller@example.com",
        password="SellerPass123!",
        display_name="프로모셀러",
        phone="010-2222-3333",
        tenant_slug="promo-shop",
        require_slug=True,
    )
    assert reg.get("ok"), reg
    uid = reg["user_id"]

    # 2) PENDING
    r_login = _login_studio_user(client, "promoseller")
    assert r_login.status_code == 200
    html_pending, hrefs_pending = _fetch_and_validate("PENDING")
    assert "PENDING" in html_pending
    assert "/auth/pending" in hrefs_pending
    assert "/promo-shop/obs" not in html_pending
    assert "/promo-shop/mall" not in html_pending
    mobile_quick_pending = BeautifulSoup(html_pending, "html.parser").select_one(
        ".ax-promo-mobile-actions a.ax-util-btn"
    )
    assert mobile_quick_pending is not None
    assert mobile_quick_pending.get("href") == "/auth/pending"

    # 3) APPROVED
    prov = tenant_provisioning.approve_and_provision_user(
        uid, actor_id="promo_platform_admin", base_dir=isolated_env
    )
    assert prov.get("ok"), prov
    html_approved, hrefs_approved = _fetch_and_validate("APPROVED")
    assert "/promo-shop/obs" in hrefs_approved
    assert "/promo-shop/mall" in hrefs_approved
    assert "/portal" not in hrefs_approved
    assert "/overlay/studio" not in hrefs_approved
    mobile_quick_approved = BeautifulSoup(html_approved, "html.parser").select_one(
        ".ax-promo-mobile-actions a.ax-util-btn"
    )
    assert mobile_quick_approved is not None
    assert mobile_quick_approved.get("href") == "/promo-shop/obs"

    # 4) SUSPENDED
    susp = database.suspend_studio_user(
        user_id=uid, suspended_reason="운영 점검", actor_id="promo_platform_admin"
    )
    assert susp.get("ok"), susp
    html_susp, hrefs_susp = _fetch_and_validate("SUSPENDED")
    assert "SUSPENDED" in html_susp
    assert "/auth/pending" in hrefs_susp
    assert "/promo-shop/obs" not in html_susp
    assert "/promo-shop/mall" not in html_susp
    mobile_quick_susp = BeautifulSoup(html_susp, "html.parser").select_one(
        ".ax-promo-mobile-actions a.ax-util-btn"
    )
    assert mobile_quick_susp is not None
    assert mobile_quick_susp.get("href") == "/auth/pending"

    # 5) REJECTED (reject_studio_user requires a PENDING user)
    reg_rej = database.create_studio_user(
        username="promoseller_rej",
        email="promoseller_rej@example.com",
        password="SellerPass123!",
        display_name="반려셀러",
        phone="010-3333-4444",
        tenant_slug="promo-rej-shop",
        require_slug=True,
    )
    assert reg_rej.get("ok"), reg_rej
    rej_uid = reg_rej["user_id"]
    rej_client = live_commerce_server.app.test_client()
    r_rej_login = _login_studio_user(rej_client, "promoseller_rej")
    assert r_rej_login.status_code == 200
    rej = database.reject_studio_user(
        user_id=rej_uid,
        reject_reason="서류 보완 필요",
        reapply_blocked=False,
        actor_id="promo_platform_admin",
    )
    assert rej.get("ok"), rej

    def _fetch_and_validate_with(target_client, state_label: str) -> tuple[str, set[str]]:
        resp = target_client.get("/")
        assert resp.status_code == 200, f"[{state_label}] GET / returned {resp.status_code}"
        html_text = resp.get_data(as_text=True)
        for forbidden in FORBIDDEN_TEMPLATE_STRINGS:
            assert forbidden.lower() not in html_text.lower(), (
                f"[{state_label}] Forbidden string {forbidden!r} in rendered HTML"
            )
        for required in REQUIRED_TEMPLATE_STRINGS:
            assert required in html_text, (
                f"[{state_label}] Required string {required!r} missing from rendered HTML"
            )
        assert "localhost:6000" not in html_text
        assert "localhost:3000" not in html_text
        soup = _assert_balanced_html_and_unique_ids(html_text, label=state_label)
        hrefs = {str(a.get("href") or "").strip() for a in soup.find_all("a", href=True)}
        return html_text, hrefs

    html_rej, hrefs_rej = _fetch_and_validate_with(rej_client, "REJECTED")
    assert "REJECTED" in html_rej
    assert "/auth/pending" in hrefs_rej
    assert "/promo-rej-shop/obs" not in html_rej
    assert "/promo-rej-shop/mall" not in html_rej
    mobile_quick_rej = BeautifulSoup(html_rej, "html.parser").select_one(
        ".ax-promo-mobile-actions a.ax-util-btn"
    )
    assert mobile_quick_rej is not None
    assert mobile_quick_rej.get("href") == "/auth/pending"

    # 6) ADMIN
    admin_client = live_commerce_server.app.test_client()
    r_adm = _login_studio_user(admin_client, "promo_platform_admin", password="AdminPassword123!")
    assert r_adm.status_code == 200
    html_adm, hrefs_adm = _fetch_and_validate_with(admin_client, "ADMIN")
    assert "/admin" in hrefs_adm
    assert "/portal" not in hrefs_adm
    assert "/overlay/studio" not in hrefs_adm
    assert "promo_platform_admin" in html_adm or "프로모플랫폼관리자" in html_adm


# ==========================================================================
# 3. Playwright Desktop & Mobile Browser E2E + Screenshot Capture
# ==========================================================================
def _attach_promo_diagnostics(page, base_url: str) -> dict[str, list]:
    diag: dict[str, list] = {"console_errors": [], "page_errors": [], "http_errors": []}

    def _on_console(msg) -> None:
        if msg.type != "error":
            return
        loc = dict(msg.location) if msg.location else {}
        loc_url = str(loc.get("url") or "")
        # Offline/sandbox environments may block external font CDN (cdn.jsdelivr.net);
        # only ignore external CDN resource failures while failing on all local/JS errors.
        if loc_url and not loc_url.startswith(base_url) and "cdn.jsdelivr.net" in loc_url:
            return
        if "cdn.jsdelivr.net" in (msg.text or "") and loc_url and not loc_url.startswith(base_url):
            return
        diag["console_errors"].append({"text": msg.text, "location": loc})

    def _on_pageerror(exc) -> None:
        diag["page_errors"].append(str(exc))

    def _on_response(resp) -> None:
        if resp.status >= 400 and resp.url.startswith(base_url):
            diag["http_errors"].append(
                {"status": resp.status, "url": resp.url, "method": resp.request.method}
            )

    page.on("console", _on_console)
    page.on("pageerror", _on_pageerror)
    page.on("response", _on_response)
    return diag


def _assert_layout_and_controls(
    page, viewport_label: str, *, is_mobile: bool, scope_selector: str | None = None
) -> None:
    # 1) Zero horizontal overflow
    overflow = page.evaluate(
        """() => ({
            scrollWidth: document.documentElement.scrollWidth,
            innerWidth: window.innerWidth
        })"""
    )
    assert overflow["scrollWidth"] <= overflow["innerWidth"], (
        f"[{viewport_label}] Horizontal overflow: "
        f"scrollWidth={overflow['scrollWidth']} > innerWidth={overflow['innerWidth']}"
    )

    # 2) Zero main-body internal vertical scroll containers (outside modals)
    internal_scrolls = page.evaluate(
        """() => {
            const skipTags = new Set(['HTML', 'BODY', 'SELECT', 'TEXTAREA', 'INPUT', 'OPTION', 'BUTTON', 'SVG', 'IFRAME']);
            const modalSel = '.ax-dialog-card, .ax-dialog-body, .ax-lightbox-card';
            const bad = [];
            for (const el of document.querySelectorAll('*')) {
                if (skipTags.has(el.tagName)) continue;
                if (el.matches('.ax-dialog-backdrop') || el.closest(modalSel)) continue;
                const cs = window.getComputedStyle(el);
                if (cs.display === 'none' || cs.visibility === 'hidden') continue;
                const rect = el.getBoundingClientRect();
                if (rect.width <= 0 || rect.height <= 0) continue;
                if (el.offsetParent === null && cs.position !== 'fixed') continue;
                if (cs.overflowY === 'auto' || cs.overflowY === 'scroll') {
                    const hasMaxHeight = cs.maxHeight && cs.maxHeight !== 'none';
                    const hasScroll = el.scrollHeight > el.clientHeight + 2;
                    if (hasMaxHeight || hasScroll) {
                        bad.push({
                            tag: el.tagName,
                            id: el.id || '',
                            className: typeof el.className === 'string' ? el.className : '',
                            overflowY: cs.overflowY,
                            maxHeight: cs.maxHeight,
                            scrollHeight: el.scrollHeight,
                            clientHeight: el.clientHeight
                        });
                    }
                }
            }
            return bad;
        }"""
    )
    assert not internal_scrolls, (
        f"[{viewport_label}] Prohibited internal vertical scroll container(s): {internal_scrolls}"
    )

    # 3) All visible interactive controls: within [0, innerWidth], non-zero box,
    # not occluded at center, and >= 44px height on <= 960px/mobile viewports.
    controls_report = page.evaluate(
        """({checkMobileTouch, scopeSelector}) => {
            const winWidth = window.innerWidth;
            const issues = [];
            const root = scopeSelector ? (document.querySelector(scopeSelector) || document) : document;
            const candidates = root.querySelectorAll('a, button, [role="button"], [role="tab"]');
            for (const el of candidates) {
                const cs = window.getComputedStyle(el);
                if (cs.display === 'none' || cs.visibility === 'hidden' || cs.pointerEvents === 'none') continue;
                if (el.closest('.ax-is-hidden, [hidden]')) continue;
                if (el.offsetParent === null && cs.position !== 'fixed') continue;
                if (typeof el.checkVisibility === 'function' && !el.checkVisibility({ checkOpacity: false, checkVisibilityCSS: true })) continue;
                if (el.classList.contains('ax-promo-skip-link') && document.activeElement !== el) continue;
                const rect = el.getBoundingClientRect();
                if (rect.width <= 0 || rect.height <= 0) {
                    issues.push({type: 'zero-box', tag: el.tagName, id: el.id || '', text: (el.innerText || '').trim().slice(0, 40)});
                    continue;
                }
                if (rect.left < -1 || rect.right > winWidth + 1) {
                    issues.push({
                        type: 'out-of-bounds',
                        tag: el.tagName,
                        id: el.id || '',
                        className: typeof el.className === 'string' ? el.className : '',
                        left: rect.left,
                        right: rect.right,
                        winWidth
                    });
                }
                if (checkMobileTouch && !el.classList.contains('ax-brand')) {
                    if (rect.height < 43.5) {
                        issues.push({
                            type: 'small-touch-target',
                            tag: el.tagName,
                            id: el.id || '',
                            className: typeof el.className === 'string' ? el.className : '',
                            height: rect.height,
                            text: (el.innerText || '').trim().slice(0, 40)
                        });
                    }
                }
                el.scrollIntoView({block: 'center', inline: 'nearest'});
                const r2 = el.getBoundingClientRect();
                const cx = Math.min(winWidth - 1, Math.max(1, r2.left + r2.width / 2));
                const cy = Math.min(window.innerHeight - 1, Math.max(1, r2.top + r2.height / 2));
                const hit = document.elementFromPoint(cx, cy);
                if (!hit || (hit !== el && !el.contains(hit) && !hit.contains(el))) {
                    issues.push({
                        type: 'occluded',
                        tag: el.tagName,
                        id: el.id || '',
                        className: typeof el.className === 'string' ? el.className : '',
                        hitTag: hit ? hit.tagName : null,
                        hitId: hit ? (hit.id || '') : null,
                        hitClass: hit && typeof hit.className === 'string' ? hit.className : ''
                    });
                }
            }
            window.scrollTo(0, 0);
            return issues;
        }""",
        {"checkMobileTouch": is_mobile, "scopeSelector": scope_selector},
    )
    assert not controls_report, f"[{viewport_label}] Interactive control layout issues: {controls_report}"


def _playwright_login_studio_user(context, base_url: str, username: str, password: str) -> None:
    login_page = context.request.get(f"{base_url}/auth/login")
    assert login_page.status == 200
    html_txt = login_page.text()
    m = re.search(r'name="csrf_token"\s+value="([^"]+)"', html_txt)
    if not m:
        m = re.search(r'<meta\s+name="csrf-token"\s+content="([^"]+)"', html_txt)
    csrf_tok = m.group(1) if m else ""
    assert csrf_tok, "CSRF token missing from /auth/login"
    resp = context.request.post(
        f"{base_url}/auth/login",
        data={"login_id": username, "password": password, "csrf_token": csrf_tok},
        headers={"X-CSRF-Token": csrf_tok},
    )
    assert resp.status == 200, f"Playwright login failed: {resp.status} {resp.text()}"


def _seed_long_approved_admin(base_dir: str) -> tuple[str, str]:
    uname = "longsuperadmin"
    pw = "LongAdminPass123!"
    reg = database.create_studio_user(
        username=uname,
        email="longsuperadmin@example.com",
        password=pw,
        display_name="슈퍼크리에이터스튜디오대표관리자",
        phone="010-7777-8888",
        tenant_slug="my-super-long-creator-studio-001",
        require_slug=True,
    )
    assert reg.get("ok"), reg
    uid = reg["user_id"]
    prov = tenant_provisioning.approve_and_provision_user(
        uid, actor_id="promo_platform_admin", base_dir=base_dir
    )
    assert prov.get("ok"), prov
    conn = database.get_platform_connection()
    try:
        conn.execute("UPDATE studio_users SET role = 'ADMIN' WHERE id = ?", (uid,))
        conn.commit()
    finally:
        conn.close()
    return uname, pw


@pytest.mark.parametrize(
    "width,height,is_mobile",
    [
        (1280, 800, False),
        (1440, 900, False),
        (375, 812, True),
        (390, 844, True),
    ],
)
def test_promo_playwright_responsive_interactions_and_screenshots(
    live_promo_server, tmp_path, width: int, height: int, is_mobile: bool
):
    base_url, _ = live_promo_server
    env_dir = os.getenv("PROMO_SCREENSHOT_DIR", "").strip()
    screenshot_dir = Path(env_dir) if env_dir else (tmp_path / "promo_screenshots")
    screenshot_dir.mkdir(parents=True, exist_ok=True)
    vp_label = f"{width}x{height}"

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": width, "height": height})
        page = context.new_page()
        diag = _attach_promo_diagnostics(page, base_url)
        try:
            resp = page.goto(f"{base_url}/", wait_until="load", timeout=20000)
            assert resp is not None and resp.status == 200

            # Capture clean initial screenshots for primary desktop & mobile rubrics
            if (width, height) == (1280, 800):
                page.screenshot(path=str(screenshot_dir / "promo_desktop_1280x800_viewport.png"), full_page=False)
                page.screenshot(path=str(screenshot_dir / "promo_desktop_1280x800_full.png"), full_page=True)
            elif (width, height) == (375, 812):
                page.screenshot(path=str(screenshot_dir / "promo_mobile_375x812_viewport.png"), full_page=False)
                page.screenshot(path=str(screenshot_dir / "promo_mobile_375x812_full.png"), full_page=True)

            # Layout, overflow, internal vertical scroll & control geometry checks
            _assert_layout_and_controls(page, vp_label, is_mobile=is_mobile)

            # Interactive Feature Explorer & FAQ & Navigation checks
            if is_mobile:
                assert not page.locator(".ax-promo-desktop-shell").is_visible(), (
                    f"[{vp_label}] .ax-promo-desktop-shell must be hidden at <= 767px"
                )
                assert page.locator(".lb-mobile-shell").is_visible(), (
                    f"[{vp_label}] .lb-mobile-shell must be visible at <= 767px"
                )

                # Mobile pill tabs <-> horizontal slider
                lb_tabs = page.locator("#lb-m-features .lb-m-tab")
                assert lb_tabs.count() == 4, f"[{vp_label}] Expected 4 .lb-m-tab tabs"
                for idx in range(4):
                    tab = lb_tabs.nth(idx)
                    tab.scroll_into_view_if_needed()
                    tab.click()
                    assert tab.get_attribute("aria-selected") == "true"

                # Mobile FAQ accordion (3 items)
                lb_faqs = page.locator(".lb-m-faq-btn")
                assert lb_faqs.count() == 3, f"[{vp_label}] Expected 3 .lb-m-faq-btn items"
                for idx in range(3):
                    trig = lb_faqs.nth(idx)
                    panel_id = trig.get_attribute("aria-controls")
                    assert panel_id
                    panel = page.locator(f"#{panel_id}")
                    trig.scroll_into_view_if_needed()
                    trig.click()
                    assert trig.get_attribute("aria-expanded") == "true"
                    assert panel.is_visible()
                    trig.click()
                    assert trig.get_attribute("aria-expanded") == "false"
                    assert not panel.is_visible()

                # Mobile bottom sheet menu
                lb_menu_btn = page.locator("#lbMobileMenuBtn")
                lb_sheet = page.locator("#lbMobileSheet")
                assert lb_menu_btn.is_visible()
                assert lb_menu_btn.get_attribute("aria-expanded") == "false"
                assert not lb_sheet.is_visible()

                page.evaluate("window.scrollTo(0, 0)")
                lb_menu_btn.click()
                assert lb_menu_btn.get_attribute("aria-expanded") == "true"
                assert lb_sheet.is_visible()

                if (width, height) == (375, 812):
                    page.screenshot(
                        path=str(screenshot_dir / "promo_mobile_375x812_drawer_open.png"),
                        full_page=False,
                    )

                page.keyboard.press("Escape")
                assert lb_menu_btn.get_attribute("aria-expanded") == "false"
                assert not lb_sheet.is_visible()

                lb_menu_btn.click()
                assert lb_sheet.is_visible()
                lb_sheet.locator('a[href="#lb-m-features"]').first.click()
                assert lb_menu_btn.get_attribute("aria-expanded") == "false"
                assert not lb_sheet.is_visible()
            else:
                assert not page.locator(".lb-mobile-shell").is_visible(), (
                    f"[{vp_label}] .lb-mobile-shell must be hidden at >= 768px"
                )
                tab_buttons = page.locator("#obs-guide .ax-tab-btn")
                tab_count = tab_buttons.count()
                assert tab_count == 4, f"[{vp_label}] Expected 4 .ax-tab-btn tabs, got {tab_count}"
                tabpanel = page.locator('#obs-guide [role="tabpanel"]:not(.ax-is-hidden)')
                assert tabpanel.is_visible()

                seen_stage_texts: list[str] = []
                for idx in range(tab_count):
                    btn = tab_buttons.nth(idx)
                    btn.scroll_into_view_if_needed()
                    btn.click()
                    assert btn.get_attribute("aria-selected") == "true"
                    stage_text = tabpanel.inner_text().strip()
                    assert stage_text, f"[{vp_label}] Empty tabpanel text on tab {idx}"
                    seen_stage_texts.append(stage_text)
                    selected_cards = page.locator("#obs-guide .ax-promo-feature-card.is-selected")
                    assert selected_cards.count() == 1
                assert len(set(seen_stage_texts)) == 4, (
                    f"[{vp_label}] Expected 4 distinct tabpanel contents, got {seen_stage_texts}"
                )

                second_card = page.locator("#obs-guide .ax-promo-feature-card").nth(1)
                second_card.scroll_into_view_if_needed()
                second_card.click()
                assert tab_buttons.nth(1).get_attribute("aria-selected") == "true"

                faq_triggers = page.locator(".ax-promo-faq-trigger")
                faq_count = faq_triggers.count()
                assert faq_count == 4, f"[{vp_label}] Expected 4 FAQ items, got {faq_count}"
                for idx in range(faq_count):
                    trig = faq_triggers.nth(idx)
                    panel_id = trig.get_attribute("aria-controls")
                    assert panel_id, f"[{vp_label}] FAQ trigger {idx} missing aria-controls"
                    panel = page.locator(f"#{panel_id}")
                    initial_expanded = trig.get_attribute("aria-expanded")
                    trig.scroll_into_view_if_needed()
                    trig.click()
                    toggled_expanded = trig.get_attribute("aria-expanded")
                    assert toggled_expanded != initial_expanded
                    if toggled_expanded == "true":
                        assert panel.is_visible()
                        assert panel.inner_text().strip()
                        trig.click()
                        assert trig.get_attribute("aria-expanded") == "false"
                        assert not panel.is_visible()
                    else:
                        assert not panel.is_visible()
                        trig.click()
                        assert trig.get_attribute("aria-expanded") == "true"
                        assert panel.is_visible()

                desktop_nav = page.locator(".ax-promo-header .ax-nav")
                mobile_btn = page.locator("#promoMobileMenuBtn")
                mobile_drawer = page.locator("#promoMobileDrawer")
                assert desktop_nav.is_visible()
                assert not mobile_btn.is_visible()
                assert not mobile_drawer.is_visible()

            assert not diag["page_errors"], f"[{vp_label}] Uncaught pageerror(s): {diag['page_errors']}"
            assert not diag["console_errors"], f"[{vp_label}] Console error(s): {diag['console_errors']}"
            assert not diag["http_errors"], f"[{vp_label}] Same-origin HTTP >=400 error(s): {diag['http_errors']}"
        finally:
            context.close()
            browser.close()

    if (width, height) == (1280, 800):
        for fname in ("promo_desktop_1280x800_viewport.png", "promo_desktop_1280x800_full.png"):
            fpath = screenshot_dir / fname
            assert fpath.exists() and fpath.stat().st_size > 1000, f"Missing/empty screenshot: {fpath}"
    elif (width, height) == (375, 812):
        for fname in (
            "promo_mobile_375x812_viewport.png",
            "promo_mobile_375x812_full.png",
            "promo_mobile_375x812_drawer_open.png",
        ):
            fpath = screenshot_dir / fname
            assert fpath.exists() and fpath.stat().st_size > 1000, f"Missing/empty screenshot: {fpath}"


def test_promo_long_approved_admin_header_no_overflow_or_overlap(live_promo_server):
    """Regression: long display_name + tenant_slug for APPROVED+ADMIN never overflows or overlaps header."""
    base_url, tmp_dir = live_promo_server
    uname, pw = _seed_long_approved_admin(tmp_dir)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 1280, "height": 800})
        _playwright_login_studio_user(context, base_url, uname, pw)
        page = context.new_page()
        diag = _attach_promo_diagnostics(page, base_url)
        try:
            resp = page.goto(f"{base_url}/", wait_until="load", timeout=20000)
            assert resp is not None and resp.status == 200
            assert "/my-super-long-creator-studio-001/obs" in page.content()

            for w, h in ((1280, 800), (1200, 800), (1080, 800), (1025, 800), (961, 800)):
                vp = f"long-admin-{w}x{h}"
                page.set_viewport_size({"width": w, "height": h})
                page.wait_for_timeout(80)

                assert page.locator(".ax-promo-header .ax-nav").is_visible(), (
                    f"[{vp}] Desktop .ax-nav should be visible at >= 961px"
                )

                metrics = page.evaluate(
                    """() => {
                        const doc = document.documentElement;
                        const header = document.querySelector('.ax-promo-header');
                        const hRect = header ? header.getBoundingClientRect() : null;
                        const controls = [];
                        for (const el of document.querySelectorAll('.ax-promo-header a, .ax-promo-header button')) {
                            const cs = window.getComputedStyle(el);
                            if (cs.display === 'none' || cs.visibility === 'hidden') continue;
                            if (el.offsetParent === null && cs.position !== 'fixed') continue;
                            if (typeof el.checkVisibility === 'function' && !el.checkVisibility({ checkOpacity: false, checkVisibilityCSS: true })) continue;
                            if (el.classList.contains('ax-promo-skip-link') && document.activeElement !== el) continue;
                            const r = el.getBoundingClientRect();
                            controls.push({
                                tag: el.tagName,
                                text: (el.innerText || '').trim().slice(0, 40),
                                className: typeof el.className === 'string' ? el.className : '',
                                left: r.left,
                                right: r.right,
                                top: r.top,
                                bottom: r.bottom,
                                width: r.width,
                                height: r.height,
                            });
                        }
                        const overlaps = [];
                        for (let i = 0; i < controls.length; i++) {
                            for (let j = i + 1; j < controls.length; j++) {
                                const a = controls[i], b = controls[j];
                                const ox = Math.min(a.right, b.right) - Math.max(a.left, b.left);
                                const oy = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
                                if (ox > 1 && oy > 1) {
                                    overlaps.push({ a: a.text, b: b.text, ox, oy });
                                }
                            }
                        }
                        return {
                            scrollWidth: doc.scrollWidth,
                            clientWidth: doc.clientWidth,
                            innerWidth: window.innerWidth,
                            headerRight: hRect ? hRect.right : 0,
                            headerScrollWidth: header ? header.scrollWidth : 0,
                            controls,
                            overlaps,
                        };
                    }"""
                )
                assert metrics["scrollWidth"] <= metrics["clientWidth"], (
                    f"[{vp}] Overflow: scrollWidth={metrics['scrollWidth']} > clientWidth={metrics['clientWidth']}"
                )
                assert metrics["scrollWidth"] <= metrics["innerWidth"], (
                    f"[{vp}] Overflow: scrollWidth={metrics['scrollWidth']} > innerWidth={metrics['innerWidth']}"
                )
                assert not metrics["overlaps"], f"[{vp}] Header control overlaps: {metrics['overlaps']}"
                for ctrl in metrics["controls"]:
                    assert ctrl["width"] > 0 and ctrl["height"] > 0, f"[{vp}] Zero-size header control: {ctrl}"
                    assert ctrl["left"] >= -1 and ctrl["right"] <= metrics["innerWidth"] + 1, (
                        f"[{vp}] Header control clipped/out-of-bounds: {ctrl}"
                    )

                _assert_layout_and_controls(page, vp, is_mobile=False)

            assert not diag["page_errors"], f"pageerror(s): {diag['page_errors']}"
            assert not diag["console_errors"], f"console_error(s): {diag['console_errors']}"
            assert not diag["http_errors"], f"http_error(s): {diag['http_errors']}"
        finally:
            context.close()
            browser.close()


@pytest.mark.parametrize("auth_state", ["anon", "approved_admin"])
@pytest.mark.parametrize("width,height", [(960, 800), (375, 812)])
def test_promo_mobile_and_tablet_touch_targets_multi_state(
    live_promo_server, auth_state: str, width: int, height: int
):
    """Regression: 960px breakpoint & 375px mobile touch targets (>=44px) for anon and APPROVED+ADMIN."""
    base_url, tmp_dir = live_promo_server
    vp = f"{auth_state}-{width}x{height}"
    creds = _seed_long_approved_admin(tmp_dir) if auth_state == "approved_admin" else None

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": width, "height": height})
        if creds is not None:
            _playwright_login_studio_user(context, base_url, creds[0], creds[1])
        page = context.new_page()
        diag = _attach_promo_diagnostics(page, base_url)
        try:
            resp = page.goto(f"{base_url}/", wait_until="load", timeout=20000)
            assert resp is not None and resp.status == 200

            if width <= 767:
                assert not page.locator(".ax-promo-desktop-shell").is_visible(), (
                    f"[{vp}] .ax-promo-desktop-shell must be hidden at <= 767px"
                )
                assert page.locator(".lb-mobile-shell").is_visible(), (
                    f"[{vp}] .lb-mobile-shell must be visible at <= 767px"
                )
                menu_btn = page.locator("#lbMobileMenuBtn")
                assert menu_btn.is_visible(), f"[{vp}] #lbMobileMenuBtn must be visible at <= 767px"

                _assert_layout_and_controls(page, vp, is_mobile=True)

                menu_btn.click()
                sheet = page.locator("#lbMobileSheet")
                assert sheet.is_visible(), f"[{vp}] #lbMobileSheet failed to open"

                touch_audit = page.evaluate(
                    """() => {
                        const selectors = [
                            '.lb-m-hdr-cta',
                            '#lbMobileMenuBtn',
                            '.lb-mobile-sheet-link',
                            '.lb-m-btn',
                            '.lb-m-tab',
                            '.lb-m-faq-btn',
                        ];
                        const report = {};
                        for (const sel of selectors) {
                            const visibleHeights = [];
                            for (const el of document.querySelectorAll(sel)) {
                                const cs = window.getComputedStyle(el);
                                if (cs.display === 'none' || cs.visibility === 'hidden') continue;
                                if (el.offsetParent === null && cs.position !== 'fixed') continue;
                                if (typeof el.checkVisibility === 'function' && !el.checkVisibility({ checkOpacity: false, checkVisibilityCSS: true })) continue;
                                visibleHeights.push(el.getBoundingClientRect().height);
                            }
                            report[sel] = visibleHeights;
                        }
                        return report;
                    }"""
                )
                for sel, heights in touch_audit.items():
                    assert heights, f"[{vp}] Expected visible elements for {sel}"
                    too_small = [round(h, 2) for h in heights if h < 43.5]
                    assert not too_small, f"[{vp}] Touch target(s) < 44px for {sel}: {too_small}"

                page.keyboard.press("Escape")
                assert not sheet.is_visible()
            else:
                assert not page.locator(".ax-promo-header .ax-nav").is_visible(), (
                    f"[{vp}] Desktop .ax-nav must be hidden at <= 960px"
                )
                assert not page.locator(".ax-promo-header .ax-header-actions").is_visible(), (
                    f"[{vp}] Desktop .ax-header-actions must be hidden at <= 960px"
                )
                menu_btn = page.locator("#promoMobileMenuBtn")
                assert menu_btn.is_visible(), f"[{vp}] #promoMobileMenuBtn must be visible at <= 960px"

                _assert_layout_and_controls(page, vp, is_mobile=True)

                menu_btn.click()
                drawer = page.locator("#promoMobileDrawer")
                assert drawer.is_visible(), f"[{vp}] #promoMobileDrawer failed to open"
                _assert_layout_and_controls(
                    page, f"{vp}-drawer-open", is_mobile=True, scope_selector=".ax-promo-header"
                )

                touch_audit = page.evaluate(
                    """() => {
                        const selectors = [
                            '.ax-promo-header .ax-util-btn',
                            '#promoMobileMenuBtn',
                            '#promoMobileDrawer a',
                            '.ax-btn',
                            '.ax-tab-btn',
                        ];
                        const report = {};
                        for (const sel of selectors) {
                            const visibleHeights = [];
                            for (const el of document.querySelectorAll(sel)) {
                                const cs = window.getComputedStyle(el);
                                if (cs.display === 'none' || cs.visibility === 'hidden') continue;
                                if (el.offsetParent === null && cs.position !== 'fixed') continue;
                                if (typeof el.checkVisibility === 'function' && !el.checkVisibility({ checkOpacity: false, checkVisibilityCSS: true })) continue;
                                visibleHeights.push(el.getBoundingClientRect().height);
                            }
                            report[sel] = visibleHeights;
                        }
                        return report;
                    }"""
                )
                for sel, heights in touch_audit.items():
                    assert heights, f"[{vp}] Expected visible elements for {sel}"
                    too_small = [round(h, 2) for h in heights if h < 43.5]
                    assert not too_small, f"[{vp}] Touch target(s) < 44px for {sel}: {too_small}"

                page.keyboard.press("Escape")
                assert not drawer.is_visible()
            assert not diag["page_errors"], f"[{vp}] pageerror(s): {diag['page_errors']}"
            assert not diag["console_errors"], f"[{vp}] console_error(s): {diag['console_errors']}"
            assert not diag["http_errors"], f"[{vp}] http_error(s): {diag['http_errors']}"
        finally:
            context.close()
            browser.close()
