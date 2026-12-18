# -*- coding: utf-8 -*-
"""
Milestone 5 Stabilization Regression Suite (Root Platform & Studio)
Covers:
- R1 extracted modules & preserved exports (`studio_common`, `stream_pollers`,
  `_SecondaryPlatformDirectStreamer`, `live_commerce_server`, `database`,
  `static/js/studio_common.js`, `static/js/cam_audio_worker.js`, `components/header.html`)
- R2 input validation & error guards (non-dict/malformed JSON -> 400, strict int/float
  NaN/Inf/bounds rejection, `after_request` regex backslash safety)
- R2 cross-tenant runtime teardown isolation (`_teardown_live_server_runtime_for_tenant`)
- R3 & Playwright UI stabilization checks (desktop 1440x900 & mobile 390x844 across
  studio, `/admin`, tenant `/<slug>/obs/...`, tenant `/<slug>/mall/...` with
  `wait_until="domcontentloaded"` avoiding SSE `networkidle` hang)
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import types

import pytest
from playwright.sync_api import sync_playwright
from werkzeug.serving import make_server

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)
MALL_DIR = os.path.join(ROOT_DIR, "shopping_mall")
if MALL_DIR not in sys.path:
    sys.path.insert(0, MALL_DIR)

import database
import live_commerce_server
import mall_database
import security_core
import stream_pollers
import studio_common
import tenant_core
import tenant_provisioning
import tenant_runtime
from shopping_mall import app as mall_app_mod


@pytest.fixture
def isolated_env(monkeypatch):
    tmp_dir = tempfile.mkdtemp(prefix="stab_reg_")
    obs_db_path = os.path.join(tmp_dir, "live_commerce.db")
    mall_db_path = os.path.join(tmp_dir, "shopping_mall.db")

    monkeypatch.setattr(database, "DB_PATH", obs_db_path)
    database.init_db(reset=True, db_path=obs_db_path)
    database.ensure_default_studio_admin()

    monkeypatch.setattr(mall_database, "MALL_DB_PATH", mall_db_path)
    mall_database.init_mall_db(db_path=mall_db_path, create_default_admin=True)
    monkeypatch.setattr(tenant_provisioning, "PROJECT_ROOT", tmp_dir)

    tenant_runtime._tenant_token_epochs.clear()
    tenant_runtime._tenant_stream_stopped.clear()
    tenant_runtime._tenant_runtime_states.clear()
    live_commerce_server._cached_tenant_cam_tokens.clear()
    live_commerce_server._cached_tenant_ov_tokens.clear()
    security_core.rate_limiter._hits.clear()

    live_commerce_server.app.config["TESTING"] = True
    mall_app_mod.app.config["TESTING"] = True
    try:
        yield tmp_dir
    finally:
        tenant_runtime._tenant_token_epochs.clear()
        tenant_runtime._tenant_stream_stopped.clear()
        tenant_runtime._tenant_runtime_states.clear()
        live_commerce_server._cached_tenant_cam_tokens.clear()
        live_commerce_server._cached_tenant_ov_tokens.clear()
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _create_approved_tenant(slug: str, username: str, base_dir: str) -> tuple[dict, dict]:
    res = database.create_studio_user(
        username=username,
        email=f"{username}@example.com",
        password="SellerPassword123!",
        display_name=f"스토어 {slug}",
        phone="010-1234-5678",
        tenant_slug=slug,
        require_slug=True,
    )
    assert res.get("ok"), res
    uid = res["user_id"]
    prov = tenant_provisioning.provision_tenant_for_user(uid, base_dir=base_dir)
    assert prov.get("ok"), prov
    return database.get_studio_user_by_id(uid), database.get_tenant_by_slug(slug)


def _login_studio_client(client, username: str, password: str) -> str:
    r_page = client.get("/auth/login")
    assert r_page.status_code == 200
    m = re.search(r'<meta\s+name="csrf-token"\s+content="([^"]+)"', r_page.get_data(as_text=True))
    csrf = m.group(1) if m else ""
    r_login = client.post(
        "/auth/login",
        headers={"X-CSRF-Token": csrf} if csrf else {},
        json={"login_id": username, "password": password},
    )
    assert r_login.status_code == 200, r_login.get_data(as_text=True)
    data = r_login.get_json() or {}
    return data.get("csrf_token") or csrf


def _login_platform_admin(client) -> str:
    admin_user = "stab_platform_admin"
    admin_pw = "AdminPassword123!"
    res = database.create_studio_user_by_admin(
        username=admin_user,
        email="stab_platform_admin@example.com",
        password=admin_pw,
        display_name="안정화관리자",
        role="ADMIN",
        status="APPROVED",
    )
    assert res.get("ok") or "이미" in str(res.get("message") or ""), res
    r_page = client.get("/admin/login")
    assert r_page.status_code == 200
    m = re.search(r'name="csrf_token"\s+value="([^"]+)"', r_page.get_data(as_text=True))
    csrf = m.group(1) if m else ""
    r_post = client.post(
        "/admin/login",
        data={"login_id": admin_user, "password": admin_pw, "csrf_token": csrf},
        follow_redirects=False,
    )
    assert r_post.status_code in (200, 302), r_post.get_data(as_text=True)
    r_dash = client.get("/admin/")
    assert r_dash.status_code == 200
    m2 = re.search(r'<meta\s+name="csrf-token"\s+content="([^"]+)"', r_dash.get_data(as_text=True))
    return m2.group(1) if m2 else csrf


# ---------------------------------------------------------------------------
# 1. R1 Component & Export Verification
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw,min_v,max_v,default,clamp,expected",
    [
        (42, 0, 100, None, False, 42),
        (" 17 ", 0, 100, None, False, 17),
        (True, 0, 100, -1, False, -1),
        (False, 0, 100, -1, False, -1),
        (float("nan"), 0, 100, -1, False, -1),
        (float("inf"), 0, 100, -1, False, -1),
        (3.5, 0, 100, -1, False, -1),
        (4.0, 0, 100, -1, False, 4),
        ("abc", 0, 100, None, False, None),
        (-5, 0, 100, None, False, None),
        (-5, 0, 100, None, True, 0),
        (500, 0, 100, None, True, 100),
    ],
)
def test_r1_studio_common_parse_strict_int(raw, min_v, max_v, default, clamp, expected):
    assert studio_common.parse_strict_int(raw, min_val=min_v, max_val=max_v, default=default, clamp=clamp) == expected


@pytest.mark.parametrize(
    "raw,min_v,max_v,default,clamp,expected",
    [
        (3.25, 0.0, 10.0, None, False, 3.25),
        (" 2.5 ", 0.0, 10.0, None, False, 2.5),
        (True, 0.0, 10.0, -1.0, False, -1.0),
        ("NaN", 0.0, 10.0, None, False, None),
        ("inf", 0.0, 10.0, None, False, None),
        ("-Infinity", 0.0, 10.0, None, False, None),
        (float("nan"), 0.0, 10.0, None, False, None),
        (float("inf"), 0.0, 10.0, None, False, None),
        (-1.0, 0.0, 10.0, None, True, 0.0),
        (25.0, 0.0, 10.0, None, True, 10.0),
    ],
)
def test_r1_studio_common_parse_strict_float(raw, min_v, max_v, default, clamp, expected):
    res = studio_common.parse_strict_float(raw, min_val=min_v, max_val=max_v, default=default, clamp=clamp)
    if expected is None:
        assert res is None
    else:
        assert math.isclose(res, expected)


def test_r1_studio_common_read_json_dict_and_resolve_public_url(monkeypatch):
    with live_commerce_server.app.test_request_context(
        "/api/test",
        method="POST",
        data="[]",
        content_type="application/json",
    ):
        parsed, err = studio_common.read_json_dict()
        assert parsed is None
        resp, code = err
        assert code == 400
        assert resp.get_json()["status"] == "error"

    with live_commerce_server.app.test_request_context(
        "/api/test",
        method="POST",
        data='{"ok": 1}',
        content_type="application/json",
    ):
        parsed, err = studio_common.read_json_dict()
        assert err is None
        assert parsed == {"ok": 1}

    monkeypatch.delenv("TEST_PUBLIC_MALL_URL", raising=False)
    with live_commerce_server.app.test_request_context(
        "/",
        headers={"X-Forwarded-Host": "live.example.com:8443", "X-Forwarded-Proto": "https"},
    ):
        url = studio_common.resolve_public_url(6001, env_var_name="TEST_PUBLIC_MALL_URL")
        assert url == "https://live.example.com:6001"


def test_r1_pollers_secondary_streamers_and_preserved_exports():
    # BaseDirectChatPoller inheritance
    for cls in (
        live_commerce_server.YouTubeDirectChatPoller,
        live_commerce_server.TikTokDirectChatPoller,
        live_commerce_server.InstagramDirectChatPoller,
    ):
        assert issubclass(cls, stream_pollers.BaseDirectChatPoller)

    poller = live_commerce_server.TikTokDirectChatPoller(tenant_slug="ShopA")
    assert poller.tenant_slug == "shopa"
    gen = poller._begin_connect("@seller", "연결 중", "테스트 방송")
    assert poller._mark_chat_seen_and_count(["id_1", "norm_1"]) is True
    assert poller._mark_chat_seen_and_count(["id_1", "norm_1"]) is False
    poller._record_worker_error(gen, "timeout", "오류")
    st = poller.get_state()
    assert st["active"] is True
    assert st["collected_count"] == 1
    assert st["last_error"] == "timeout"
    disc = poller.disconnect()
    assert disc["ok"] is True
    assert disc["state"]["active"] is False

    # _SecondaryPlatformDirectStreamer inheritance & schema
    sec_base = live_commerce_server._SecondaryPlatformDirectStreamer
    for s_cls in (live_commerce_server.TikTokDirectStreamer, live_commerce_server.InstagramDirectStreamer):
        assert issubclass(s_cls, sec_base)
        assert issubclass(s_cls, live_commerce_server.YouTubeDirectStreamer)

    tt = live_commerce_server.TikTokDirectStreamer(tenant_slug="shopa")
    ig = live_commerce_server.InstagramDirectStreamer(tenant_slug="shopa")
    for inst in (tt, ig):
        s_state = inst.get_state()
        for key in ("active", "status_text", "rtmp_url", "width", "height", "fps", "is_verified_live", "live_stage"):
            assert key in s_state
        stop_res = inst.stop()
        assert stop_res["ok"] is True
        assert stop_res["state"]["active"] is False

    # Preserved module exports
    for attr in (
        "app",
        "platform_tracker",
        "youtube_chat_poller",
        "youtube_direct_streamer",
        "tiktok_chat_poller",
        "tiktok_direct_streamer",
        "instagram_chat_poller",
        "instagram_direct_streamer",
        "simulcast_automation_bridge",
        "_teardown_live_server_runtime_for_tenant",
    ):
        assert hasattr(live_commerce_server, attr)
    for db_attr in (
        "sync_to_shopping_mall",
        "sync_all_products_to_shopping_mall",
        "get_cloud_mall_config",
        "_mall_sync_lock",
    ):
        assert hasattr(database, db_attr)


def test_r1_studio_js_and_header_template_contracts():
    # Static template invariants (header shim + no internal vertical scroll in /admin)
    header_html = open(os.path.join(ROOT_DIR, "templates", "components", "header.html"), encoding="utf-8").read()
    assert '<meta name="obs-base-url"' in header_html
    assert '<meta name="mall-base-url"' in header_html
    assert "obsHeaderBootstrap" in header_html
    assert "window.BroadcastChannel" in header_html
    assert "window.EventSource" in header_html

    for tpl_rel in ("templates/admin/dashboard.html", "templates/studio_admin_users.html"):
        txt = open(os.path.join(ROOT_DIR, tpl_rel), encoding="utf-8").read()
        # No fixed max-height + overflow-y internal vertical scroll on body sections
        assert not re.search(r"max-height\s*:\s*\d+px\s*;[^}]*overflow-y\s*:\s*(?:auto|scroll)", txt, re.IGNORECASE)

    if not shutil.which("node"):
        pytest.skip("Node.js runtime required for studio_common.js / cam_audio_worker.js VM verification")

    studio_common_js = os.path.join(ROOT_DIR, "static", "js", "studio_common.js")
    cam_worker_js = os.path.join(ROOT_DIR, "static", "js", "cam_audio_worker.js")
    script = f"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

const sandbox = {{
  window: {{}},
  location: {{ pathname: '/shop1/obs/host/mobile' }},
  document: {{
    querySelector: (sel) => sel.includes('obs-base-url')
      ? {{ getAttribute: () => '/shop1/obs' }}
      : (sel.includes('csrf-token') ? {{ getAttribute: () => 'tok123' }} : null)
  }},
}};
sandbox.window = sandbox;
vm.runInNewContext(fs.readFileSync({json.dumps(studio_common_js)}, 'utf8'), sandbox);
assert.strictEqual(sandbox.StudioCommon.obsUrl('/overlay/obs?ov_token=x'), '/shop1/obs/overlay?ov_token=x');
assert.strictEqual(sandbox.StudioCommon.obsUrl('/api/host/data'), '/shop1/obs/api/host/data');
assert.strictEqual(sandbox.StudioCommon.escapeHtml('<img onerror=1>'), '&lt;img onerror=1&gt;');
const sanitized = sandbox.StudioCommon.renderChatHtml('<b onclick="alert(1)">hi</b><script>evil()</script>');
assert(!sanitized.includes('<script') && !sanitized.includes('<b') && sanitized.includes('&lt;b') && sanitized.includes('&lt;script&gt;'));

// Gate 2 XSS regression assertions for StudioCommon.renderChatHtml
const xssCases = [
  '<scr<script></script>ipt>alert(1)</script>',
  '<script>alert(1)',
  '<img src=x/onerror=alert(1)>',
  '<details open/ontoggle=alert(1)>',
  '<img src="/static/emojis/../../evil.png">',
  '<img src="https://evil.example/a.png">',
  'javascript&#58;alert(1)',
  '1 < 2 and 3 > 1',
];
for (const payload of xssCases) {{
  const out = sandbox.StudioCommon.renderChatHtml(payload);
  assert(!/<(?:script|img|details|b|svg|iframe)/i.test(out), 'Unexpected HTML tag in: ' + out);
  assert(!/onerror|ontoggle/i.test(out.replace(/&[a-z0-9#]+;/gi, '').replace(/&#/g, '')) || out.includes('&lt;'), 'Expected escaped angle brackets in: ' + out);
}}
assert.strictEqual(sandbox.StudioCommon.renderChatHtml('1 < 2 and 3 > 1'), '1 &lt; 2 and 3 &gt; 1');
const emojiOut = sandbox.StudioCommon.renderChatHtml('<img src="/static/emojis/smile.png" alt="😊">');
assert(emojiOut.includes('<img ') && emojiOut.includes('/static/emojis/smile.png'), 'Valid emoji img should render: ' + emojiOut);

assert.deepStrictEqual(sandbox.StudioCommon.parseDatasetJson({{ dataset: {{ cfg: '{{bad' }} }}, 'cfg', {{ ok: false }}), {{ ok: false }});

const wSandbox = {{ window: {{}} }};
wSandbox.window = wSandbox;
vm.runInNewContext(fs.readFileSync({json.dumps(cam_worker_js)}, 'utf8'), wSandbox);
const mobSrc = wSandbox.CamAudioWorker.buildWorkerSource({{ maxInFlight: 2, maxBufferSamples: 48000 }});
const remSrc = wSandbox.CamAudioWorker.buildWorkerSource({{ maxInFlight: 1, maxBufferSamples: 36000 }});
assert(mobSrc.includes('MAX_AUDIO_IN_FLIGHT = 2') && mobSrc.includes('MAX_BUFFER_SAMPLES = 48000'));
assert(remSrc.includes('MAX_AUDIO_IN_FLIGHT = 1') && remSrc.includes('MAX_BUFFER_SAMPLES = 36000'));
"""
    proc = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr or proc.stdout


# ---------------------------------------------------------------------------
# 2. R2 Input Validation & Error Guards
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad_body", ["[]", '"hello"', "123", "true", "null", "{malformed"])
@pytest.mark.parametrize(
    "endpoint",
    [
        "/api/overlay/timer",
        "/api/host/timer",
        "/api/lottery/draw",
        "/api/customers/toggle-flag",
        "/api/agent/bridge-sync",
    ],
)
def test_r2_studio_routes_reject_non_dict_and_malformed_json_with_400(isolated_env, bad_body, endpoint):
    _create_approved_tenant("valshop", "valseller", isolated_env)
    with live_commerce_server.app.test_client() as client:
        csrf = _login_studio_client(client, "valseller", "SellerPassword123!")
        headers = {"X-CSRF-Token": csrf}
        if endpoint == "/api/agent/bridge-sync":
            headers["X-Local-Agent-Bridge"] = "1"
        resp = client.post(f"/valshop/obs{endpoint}", headers=headers, data=bad_body, content_type="application/json")
        assert resp.status_code == 400, f"{endpoint} with {bad_body!r} returned {resp.status_code}: {resp.get_data(as_text=True)}"


@pytest.mark.parametrize("bad_body", ["[]", '"hello"', "123", "{malformed"])
@pytest.mark.parametrize(
    "endpoint",
    [
        "/admin/api/users/status",
        "/admin/api/users/1/slug",
        "/admin/api/users/1/reject",
        "/admin/api/invite-codes",
    ],
)
def test_r2_admin_routes_reject_non_dict_and_malformed_json_with_400(isolated_env, bad_body, endpoint):
    with live_commerce_server.app.test_client() as client:
        csrf = _login_platform_admin(client)
        resp = client.post(
            endpoint,
            headers={"X-CSRF-Token": csrf},
            data=bad_body,
            content_type="application/json",
        )
        assert resp.status_code == 400, f"{endpoint} with {bad_body!r} returned {resp.status_code}: {resp.get_data(as_text=True)}"


@pytest.mark.parametrize("bad_num", ["NaN", "Inf", "-Infinity", "abc", True, -1, 99999])
def test_r2_timer_and_lottery_reject_invalid_numeric_inputs(isolated_env, bad_num):
    _create_approved_tenant("numshop", "numseller", isolated_env)
    with live_commerce_server.app.test_client() as client:
        csrf = _login_studio_client(client, "numseller", "SellerPassword123!")
        headers = {"X-CSRF-Token": csrf}

        r_host = client.post("/numshop/obs/api/host/timer", headers=headers, json={"action": "start", "minutes": bad_num})
        assert r_host.status_code == 400

        r_ov = client.post("/numshop/obs/api/overlay/timer", headers=headers, json={"active": True, "minutes": bad_num})
        assert r_ov.status_code == 400

        r_lot = client.post(
            "/numshop/obs/api/lottery/draw",
            headers=headers,
            json={"winner_count": bad_num, "candidates": ["u1", "u2"]},
        )
        assert r_lot.status_code == 400


def test_r2_after_request_shim_injection_backslash_safe(isolated_env):
    _create_approved_tenant("shimshop", "shimseller", isolated_env)
    # Verify after_request shim injection when obs_base_url or HTML contains backslashes (\1)
    with live_commerce_server.app.test_request_context("/shimshop/obs/status"):
        from flask import g, make_response

        g.obs_base_url = r"/shimshop/obs\1"
        g.mall_base_url = r"/shimshop/mall\1"
        g.tenant_slug = "shimshop"
        resp = make_response("<html><head><title>t</title></head><body>ok</body></html>")
        resp.headers["Content-Type"] = "text/html; charset=utf-8"
        out = live_commerce_server._add_private_network_cors_headers(resp)
        assert out.status_code == 200
        html = out.get_data(as_text=True)
        assert "obs-base-url" in html


# ---------------------------------------------------------------------------
# 3. R2 Cross-Tenant Runtime Teardown Isolation
# ---------------------------------------------------------------------------


def test_r2_cross_tenant_teardown_does_not_touch_hq_or_other_tenants(isolated_env):
    _create_approved_tenant("alpha", "user_alpha", isolated_env)
    _create_approved_tenant("beta", "user_beta", isolated_env)

    class _DummyStreamer:
        def __init__(self, slug: str):
            self.tenant_slug = slug
            self.stopped = 0

        def stop(self):
            self.stopped += 1
            return {"ok": True}

    class _DummyPoller:
        def __init__(self, slug: str):
            self.tenant_slug = slug
            self.active = True
            self.disconnected = 0

        def disconnect(self):
            self.active = False
            self.disconnected += 1
            return {"ok": True}

    class _DummyBridge:
        def __init__(self, slug: str):
            self.tenant_slug = slug
            self.stopped_all = 0

        def stop_all(self, close_browsers=True):
            self.stopped_all += 1

    class _DummyMirror:
        def __init__(self):
            self.stopped = 0

        def stop(self):
            self.stopped += 1

    hq_state = tenant_runtime.get_tenant_runtime_state("")
    alpha_state = tenant_runtime.get_tenant_runtime_state("alpha")
    beta_state = tenant_runtime.get_tenant_runtime_state("beta")

    for slug_key, st in (("", hq_state), ("alpha", alpha_state), ("beta", beta_state)):
        st["services"]["youtube_direct_streamer"] = _DummyStreamer(slug_key)
        st["services"]["tiktok_direct_streamer"] = _DummyStreamer(slug_key)
        st["services"]["youtube_chat_poller"] = _DummyPoller(slug_key)
        st["services"]["simulcast_automation_bridge"] = _DummyBridge(slug_key)
        st["services"]["host_site_mirror"] = _DummyMirror()
        st["remote_bridged_local_host_info"] = {
            "local_ip": f"192.168.0.{10 if slug_key == '' else (20 if slug_key == 'alpha' else 30)}",
            "pc_ip": "10.0.0.1",
            "cameras": {"1": {"ok": True}},
            "updated_at": 1234.0,
        }

    with live_commerce_server._token_cache_lock:
        live_commerce_server._cached_tenant_cam_tokens["alpha"] = "cam_a"
        live_commerce_server._cached_tenant_cam_tokens["beta"] = "cam_b"
        live_commerce_server._cached_tenant_ov_tokens["alpha"] = "ov_a"
        live_commerce_server._cached_tenant_ov_tokens["beta"] = "ov_b"

    result = tenant_runtime.teardown_tenant_runtime("alpha", reason="suspend_test")
    assert result["ok"] is True

    # Alpha was torn down
    assert alpha_state["services"]["youtube_direct_streamer"].stopped >= 1
    assert alpha_state["services"]["tiktok_direct_streamer"].stopped >= 1
    assert alpha_state["services"]["youtube_chat_poller"].disconnected >= 1
    assert alpha_state["services"]["simulcast_automation_bridge"].stopped_all >= 1
    assert alpha_state["services"]["host_site_mirror"].stopped >= 1
    assert alpha_state["remote_bridged_local_host_info"]["local_ip"] == ""
    assert "alpha" not in live_commerce_server._cached_tenant_cam_tokens
    assert "alpha" not in live_commerce_server._cached_tenant_ov_tokens

    # HQ and Beta remained completely untouched
    for untouched_st in (hq_state, beta_state):
        assert untouched_st["services"]["youtube_direct_streamer"].stopped == 0
        assert untouched_st["services"]["tiktok_direct_streamer"].stopped == 0
        assert untouched_st["services"]["youtube_chat_poller"].active is True
        assert untouched_st["services"]["youtube_chat_poller"].disconnected == 0
        assert untouched_st["services"]["simulcast_automation_bridge"].stopped_all == 0
        assert untouched_st["services"]["host_site_mirror"].stopped == 0
        assert untouched_st["remote_bridged_local_host_info"]["local_ip"] != ""
    assert live_commerce_server._cached_tenant_cam_tokens["beta"] == "cam_b"
    assert live_commerce_server._cached_tenant_ov_tokens["beta"] == "ov_b"


# ---------------------------------------------------------------------------
# 4. R3 & Playwright UI Stabilization Check
# ---------------------------------------------------------------------------


def test_r3_playwright_desktop_and_mobile_stabilization(isolated_env):
    _, tenant = _create_approved_tenant("stabshop", "stabseller", isolated_env)
    with mall_database.tenant_mall_db_context(tenant["mall_db_path"], tenant_slug="stabshop"):
        mall_database.upsert_product_from_obs({
            "obs_product_id": 9101,
            "num": 1,
            "name": "안정화 테스트 자켓",
            "category": "OUTER",
            "price": 59000,
            "consumer_price": 79000,
            "live_price": 49000,
            "options": [{"color": "블랙", "size": "M", "stock": 10}],
            "specs": "안정화 검증 상품",
        })

    admin_user = "stab_pw_admin"
    admin_pw = "AdminPassword123!"
    res_adm = database.create_studio_user_by_admin(
        username=admin_user,
        email="stab_pw_admin@example.com",
        password=admin_pw,
        display_name="PW관리자",
        role="ADMIN",
        status="APPROVED",
    )
    assert res_adm.get("ok"), res_adm

    server = make_server("127.0.0.1", 0, live_commerce_server.app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                for vw, vh in ((1440, 900), (390, 844)):
                    ctx = browser.new_context(viewport={"width": vw, "height": vh})
                    page = ctx.new_page()
                    console_errors: list[str] = []
                    page_errors: list[str] = []
                    asset_404s: list[str] = []

                    def _on_console(msg):
                        if msg.type == "error":
                            txt = msg.text or ""
                            if "127.0.0.1:5000" in txt or "ERR_CONNECTION_REFUSED" in txt or "fonts.googleapis" in txt:
                                return
                            console_errors.append(txt)

                    def _on_resp(res):
                        if res.status == 404 and any(
                            k in res.url for k in ("mall_common.js", "mall_admin.js", "studio_common.js", "cam_audio_worker.js")
                        ):
                            asset_404s.append(f"{res.status} {res.url}")

                    page.on("console", _on_console)
                    page.on("pageerror", lambda err: page_errors.append(str(err)))
                    page.on("response", _on_resp)

                    # Login as tenant seller -> /stabshop/obs/live-studio
                    page.goto(f"{base_url}/auth/login", wait_until="domcontentloaded")
                    page.locator('input[name="login_id"]').fill("stabseller")
                    page.locator('input[name="password"]').fill("SellerPassword123!")
                    page.locator('button[type="submit"]').click()
                    page.wait_for_load_state("domcontentloaded")
                    page.wait_for_timeout(450)

                    # Visit tenant studio, tenant mall storefront, tenant mall /live, tenant mall /admin
                    for route in (
                        "/stabshop/obs/live-studio",
                        "/stabshop/obs/host/mobile",
                        "/stabshop/mall/",
                        "/stabshop/mall/live",
                    ):
                        page.goto(f"{base_url}{route}", wait_until="domcontentloaded")
                        page.wait_for_timeout(450)
                        overflow = page.evaluate(
                            "document.documentElement.scrollWidth > window.innerWidth + 2"
                        )
                        assert not overflow, f"Horizontal overflow at {route} ({vw}x{vh})"

                    # Check /stabshop/mall/ body has no internal vertical scroll containers (outside dialogs)
                    page.goto(f"{base_url}/stabshop/mall/", wait_until="domcontentloaded")
                    page.wait_for_timeout(350)
                    mall_scroll_boxes = page.evaluate("""() => {
                        const bad = [];
                        for (const el of document.querySelectorAll('main, section, .ax-section, table, .ax-grid')) {
                            if (el.closest('.ax-dialog-card, .ax-dialog-body, dialog')) continue;
                            const st = getComputedStyle(el);
                            if ((st.overflowY === 'auto' || st.overflowY === 'scroll') && el.scrollHeight > el.clientHeight + 2) {
                                bad.push(el.tagName + '#' + el.id + '.' + el.className);
                            }
                        }
                        return bad;
                    }""")
                    assert not mall_scroll_boxes, f"Unexpected internal vertical scroll in mall: {mall_scroll_boxes}"

                    # Platform admin login -> /admin/ no internal vertical scroll
                    page.goto(f"{base_url}/admin/login", wait_until="domcontentloaded")
                    page.locator('input[name="login_id"]').fill(admin_user)
                    page.locator('input[name="password"]').fill(admin_pw)
                    page.locator('button[type="submit"]').click()
                    page.wait_for_load_state("domcontentloaded")
                    page.wait_for_timeout(450)
                    admin_scroll_boxes = page.evaluate("""() => {
                        const bad = [];
                        for (const el of document.querySelectorAll('.table-wrap, .section-card, table, tbody')) {
                            if (el.closest('.modal-card, .ax-dialog-card')) continue;
                            const st = getComputedStyle(el);
                            if ((st.overflowY === 'auto' || st.overflowY === 'scroll') && st.maxHeight !== 'none' && el.scrollHeight > el.clientHeight + 2) {
                                bad.push(el.tagName + '.' + el.className);
                            }
                        }
                        return bad;
                    }""")
                    assert not admin_scroll_boxes, f"Unexpected internal vertical scroll in /admin: {admin_scroll_boxes}"

                    assert not asset_404s, f"Shared JS 404s at {vw}x{vh}: {asset_404s}"
                    assert not page_errors, f"Uncaught pageerrors at {vw}x{vh}: {page_errors}"
                    assert not console_errors, f"Console errors at {vw}x{vh}: {console_errors}"
                    ctx.close()
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()


# ---------------------------------------------------------------------------
# 5. Gate 2 Empirical Regression Tests (Non-Playwright)
# ---------------------------------------------------------------------------


def test_r2_audio_settings_and_clips_reject_infinity_overflow(isolated_env, monkeypatch):
    import io
    import studio_assist_core

    _create_approved_tenant("infshop", "infseller", isolated_env)
    monkeypatch.setattr(
        studio_assist_core,
        "validate_clip_upload",
        lambda *_a, **_kw: {"ok": True, "ext": ".mp4", "mime_type": "video/mp4", "file_size": 10},
    )
    monkeypatch.setattr(
        studio_assist_core,
        "ensure_vertical_9_16_clip",
        lambda **_kw: {"file_name": "x.mp4", "file_size": 10, "duration_sec": 5.0, "width": 720, "height": 1280, "aspect_ratio": "9:16"},
    )

    with live_commerce_server.app.test_client() as client:
        csrf = _login_studio_client(client, "infseller", "SellerPassword123!")
        headers = {"X-CSRF-Token": csrf}

        for key in ("attack_ms", "hold_ms", "release_ms"):
            for bad_inf in ("Infinity", "-Infinity"):
                security_core.rate_limiter._hits.clear()
                resp = client.post(
                    "/infshop/obs/api/studio/audio/settings",
                    headers=headers,
                    json={key: bad_inf},
                )
                assert resp.status_code < 500, f"audio/settings {key}={bad_inf!r} returned {resp.status_code}"

        security_core.rate_limiter._hits.clear()
        resp_clip = client.post(
            "/infshop/obs/api/studio/clips",
            headers=headers,
            data={"file": (io.BytesIO(b"\x00\x00\x00\x18ftypmp42"), "clip.mp4"), "clip_window_sec": "Infinity"},
            content_type="multipart/form-data",
        )
        assert resp_clip.status_code < 500, f"studio/clips clip_window_sec=Infinity returned {resp_clip.status_code}"


def test_r2_json_dict_fields_reject_or_coerce_non_string_non_list_safely(isolated_env, monkeypatch):
    _create_approved_tenant("typeshop", "typeseller", isolated_env)
    monkeypatch.setattr(database, "sync_to_shopping_mall", lambda *_a, **_kw: None)
    monkeypatch.setattr(live_commerce_server.SimulcastAutomationBridge, "start_oneclick_simulcast", lambda *_a, **_kw: {"ok": False, "state": {}})
    monkeypatch.setattr(live_commerce_server.HostSiteMirrorManager, "start", lambda *_a, **_kw: {"ok": False})
    monkeypatch.setattr(live_commerce_server.YouTubeDirectChatPoller, "connect", lambda *_a, **_kw: {"ok": False, "state": {}})
    monkeypatch.setattr(live_commerce_server.TikTokDirectChatPoller, "connect", lambda *_a, **_kw: {"ok": False, "state": {}})
    monkeypatch.setattr(live_commerce_server.InstagramDirectChatPoller, "connect", lambda *_a, **_kw: {"ok": False, "state": {}})
    monkeypatch.setattr(live_commerce_server.YouTubeDirectStreamer, "start", lambda *_a, **_kw: {"ok": False, "state": {}})

    cases = [
        ("/typeshop/obs/api/orders/update-status", {"order_id": 1, "status": 123, "memo": 123}),
        ("/typeshop/obs/api/orders/bundle", {"buyer_name": "홍길동", "order_ids": 123, "platform": 123}),
        ("/typeshop/obs/api/inventory/product/add", {"name": "상품", "price": [], "options": 123}),
        ("/typeshop/obs/api/inventory/product/delete", {"id": True}),
        ("/typeshop/obs/api/host/cue", {"message": 123}),
        ("/typeshop/obs/api/host/pin-question", {"question": 123}),
        ("/typeshop/obs/api/simulcast/bridge/action/youtube", {"action": 123}),
        ("/typeshop/obs/api/simulcast/bridge/start", {"title": 123}),
        ("/typeshop/obs/api/host/site-mirror/start", {"url": 123}),
        ("/typeshop/obs/api/youtube/config", {"channel_input": 123}),
        ("/typeshop/obs/api/tiktok/config", {"channel_input": 123}),
        ("/typeshop/obs/api/instagram/config", {"channel_input": 123}),
        ("/typeshop/obs/api/youtube/chat/connect", {"channel_input": 123}),
        ("/typeshop/obs/api/youtube/rtmp/start", {"stream_key": 123, "rtmp_url": 123}),
    ]

    with live_commerce_server.app.test_client() as client:
        csrf = _login_studio_client(client, "typeseller", "SellerPassword123!")
        headers = {"X-CSRF-Token": csrf}
        for path, payload in cases:
            security_core.rate_limiter._hits.clear()
            resp = client.post(path, headers=headers, json=payload)
            assert resp.status_code < 500, f"{path} with {payload!r} returned {resp.status_code}"


def test_r2_pull_sync_handles_malformed_nested_orders_safely(isolated_env, monkeypatch):
    import urllib.request

    class _FakeResp:
        def __init__(self, raw_bytes):
            self._b = raw_bytes

        def read(self):
            return self._b

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    for bad_json in (
        b'{"status": "ok", "orders": "not_a_list"}',
        b'{"status": "ok", "orders": ["not_a_dict"]}',
        b'{"status": "ok", "orders": [{"id": "abc", "order_code": "ORD1"}]}',
    ):
        monkeypatch.setattr(urllib.request, "urlopen", lambda *_a, _b=bad_json, **_kw: _FakeResp(_b))
        res = live_commerce_server.pull_and_apply_pending_mall_orders(
            mall_url="http://127.0.0.1:6001",
            sync_secret="sec",
        )
        assert isinstance(res, dict)


def test_r2_false_boolean_not_treated_as_zero_port_or_dimension(isolated_env, monkeypatch):
    _create_approved_tenant("boolshop", "boolseller", isolated_env)
    monkeypatch.setattr(
        live_commerce_server.SimulcastAutomationBridge,
        "start_oneclick_simulcast",
        lambda *_a, **_kw: {"ok": False, "state": {}},
    )
    with live_commerce_server.app.test_client() as client:
        csrf = _login_studio_client(client, "boolseller", "SellerPassword123!")
        r1 = client.post(
            "/boolshop/obs/api/simulcast/bridge/start",
            headers={"X-CSRF-Token": csrf},
            json={"width": False, "height": 1280, "fps": 30},
        )
        assert r1.status_code == 400

        r2 = client.post(
            "/boolshop/obs/api/agent/bridge-sync",
            headers={"X-CSRF-Token": csrf, "X-Local-Agent-Bridge": "1"},
            json={"https_port": False, "http_port": 5000},
        )
        assert r2.status_code == 400


# ---------------------------------------------------------------------------
# 6. Gate 2 Permanent Regression Tests (Tokens, Streamers, Bridge, Validation)
# ---------------------------------------------------------------------------


def test_gate2_tokens_inside_tenant_obs_db_context_without_request(isolated_env):
    _, tenant = _create_approved_tenant("tokctx", "tokseller", isolated_env)
    with database.tenant_obs_db_context(tenant["obs_db_path"], tenant_slug="tokctx"):
        cam_tok = live_commerce_server.get_studio_cam_token()
        ov_tok = live_commerce_server.get_studio_overlay_token()
        assert isinstance(cam_tok, str) and len(cam_tok) > 10
        assert isinstance(ov_tok, str) and len(ov_tok) > 10


def test_gate2_youtube_compositor_tenant_context_and_secondary_streamers(isolated_env):
    _, tenant = _create_approved_tenant("compctx", "compseller", isolated_env)
    with database.tenant_obs_db_context(tenant["obs_db_path"], tenant_slug="compctx"):
        yt = live_commerce_server._resolve_tenant_youtube_streamer("compctx")
        assert getattr(yt, "_secondary_streamers_bound", False) is True
        assert len(getattr(yt, "_secondary_streamers", [])) == 2

        observed_slugs = []

        class _FakeProc:
            def __init__(self, streamer):
                self._s = streamer
                self._polls = 0

            def poll(self):
                self._polls += 1
                if self._polls > 1:
                    self._s._stop_flag = True
                    return 0
                return None

        orig_build = yt.build_server_composite_frame
        try:
            def _spy_build():
                observed_slugs.append(database.get_tenant_slug_context())
                yt._stop_flag = True
                return b""

            yt.build_server_composite_frame = _spy_build
            yt.active = True
            yt._stop_flag = False
            yt._compositor_loop(_FakeProc(yt))
        finally:
            yt.build_server_composite_frame = orig_build
            yt.active = False
            yt._stop_flag = False

        assert observed_slugs == ["compctx"]


def test_gate2_simulcast_bridge_stop_all_resets_youtube_flags(isolated_env):
    bridge = live_commerce_server.SimulcastAutomationBridge(tenant_slug="brshop")
    with bridge.lock:
        bridge.active = True
        bridge.platforms["youtube"]["go_live_clicked"] = True
        bridge.platforms["youtube"]["chat_collecting"] = True
        bridge._worker_stop_flags["youtube"] = False

    bridge.stop_all(close_browsers=True)
    assert bridge.active is False
    assert bridge._worker_stop_flags["youtube"] is True
    assert bridge.platforms["youtube"]["go_live_clicked"] is False
    assert bridge.platforms["youtube"]["chat_collecting"] is False


def test_gate2_secondary_streamer_preserves_youtube_state_and_ig_min_bitrate(isolated_env, monkeypatch):
    _, tenant = _create_approved_tenant("secshop", "secseller", isolated_env)
    with database.tenant_obs_db_context(tenant["obs_db_path"], tenant_slug="secshop"):
        database.set_overlay_state("youtube_stream_key", "yt-keep-key-123")
        database.set_overlay_state("youtube_video_bitrate_kbps", 4500)

        yt = live_commerce_server.YouTubeDirectStreamer(tenant_slug="secshop", obs_db_path=tenant["obs_db_path"])
        tt = live_commerce_server.TikTokDirectStreamer(master_streamer=yt, tenant_slug="secshop", obs_db_path=tenant["obs_db_path"])
        ig = live_commerce_server.InstagramDirectStreamer(master_streamer=yt, secondary_master=tt, tenant_slug="secshop", obs_db_path=tenant["obs_db_path"])

        captured_bitrates = []

        def _fake_yt_start(self, **kwargs):
            captured_bitrates.append((self._platform_key, kwargs.get("video_bitrate_kbps")))
            return {"ok": True, "state": self.get_state()}

        monkeypatch.setattr(live_commerce_server.YouTubeDirectStreamer, "start", _fake_yt_start)

        res_tt = tt.start(stream_key="tt-key", video_bitrate_kbps=2500)
        assert res_tt["ok"] is True
        res_ig = ig.start(stream_key="ig-key", video_bitrate_kbps=400)
        assert res_ig["ok"] is True

        assert ("instagram", 800) in captured_bitrates
        assert database.get_overlay_state("youtube_stream_key") == "yt-keep-key-123"
        assert int(database.get_overlay_state("youtube_video_bitrate_kbps")) == 4500


def test_gate2_inventory_chat_reply_and_mall_webhook_invalid_types(isolated_env):
    _, tenant = _create_approved_tenant("invtype", "invseller", isolated_env)
    with live_commerce_server.app.test_client() as client:
        csrf = _login_studio_client(client, "invseller", "SellerPassword123!")
        headers = {"X-CSRF-Token": csrf}

        r_inv_up = client.post(
            "/invtype/obs/api/inventory/update",
            headers=headers,
            json={"item_id": True, "color": 123, "size": "M", "stock": "bad"},
        )
        assert r_inv_up.status_code == 400

        r_inv_add = client.post(
            "/invtype/obs/api/inventory/product/add",
            headers=headers,
            json={"name": 123, "price": "bad", "options": "not-list"},
        )
        assert r_inv_add.status_code == 400

        r_inv_del = client.post(
            "/invtype/obs/api/inventory/product/delete",
            headers=headers,
            json={"id": True},
        )
        assert r_inv_del.status_code == 400

        r_chat = client.post(
            "/invtype/obs/api/chat/reply",
            headers=headers,
            json={"chat_id": True, "user": 123, "reply_text": 123},
        )
        assert r_chat.status_code == 400

        wh_sec = str(tenant.get("webhook_secret") or "")
        r_wh = client.post(
            "/invtype/obs/api/mall/order-webhook",
            headers={"X-Webhook-Secret": wh_sec},
            json={"order_code": "WH-BAD-1", "items": 123},
        )
        assert r_wh.status_code in (200, 400)
        assert r_wh.status_code < 500


def test_gate2_product_add_handles_null_and_empty_optional_fields(isolated_env, monkeypatch):
    _create_approved_tenant("nullprod", "nullseller", isolated_env)
    monkeypatch.setattr(database, "sync_to_shopping_mall", lambda *_a, **_kw: None)
    with live_commerce_server.app.test_client() as client:
        csrf = _login_studio_client(client, "nullseller", "SellerPassword123!")
        headers = {"X-CSRF-Token": csrf}

        r_ok = client.post(
            "/nullprod/obs/api/inventory/product/add",
            headers=headers,
            json={
                "name": "NullPriceTest",
                "num": "",
                "price": None,
                "consumer_price": "",
                "live_price": None,
                "cost_price": "",
                "options": [{"color": "Black", "size": "M", "stock": ""}],
            },
        )
        assert r_ok.status_code == 200, r_ok.get_data(as_text=True)

        r_bool_stock = client.post(
            "/nullprod/obs/api/inventory/product/add",
            headers=headers,
            json={
                "name": "BoolStockTest",
                "options": [{"color": "Black", "size": "M", "stock": False}],
            },
        )
        assert r_bool_stock.status_code == 400, r_bool_stock.get_data(as_text=True)



