# -*- coding: utf-8 -*-
"""
카메라 초기 시작 시 모든 오버레이(타이머/상품카드/안내자막/알림/HUD/장면배지) OFF 기본값 회귀 테스트
"""

import os
import re
import shutil
import sys
import tempfile

import pytest

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

import database
import live_commerce_server
import security_core
import tenant_provisioning
import tenant_runtime


@pytest.fixture
def isolated_clean_overlay_env(monkeypatch):
    tmp_dir = tempfile.mkdtemp(prefix="clean_overlay_")
    obs_db = os.path.join(tmp_dir, "live_commerce.db")
    monkeypatch.setattr(database, "DB_PATH", obs_db)
    database.init_db(reset=True, db_path=obs_db)
    database.ensure_default_studio_admin()
    tenant_runtime._tenant_token_epochs.clear()
    tenant_runtime._tenant_stream_stopped.clear()
    tenant_runtime._tenant_runtime_states.clear()
    security_core.rate_limiter._hits.clear()
    live_commerce_server.app.config["TESTING"] = True
    try:
        yield tmp_dir
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def test_default_overlay_settings_all_off_and_scene_preset_enables_badge(isolated_clean_overlay_env):
    defaults = live_commerce_server.DEFAULT_OVERLAY_SETTINGS
    for key in (
        "show_timer",
        "show_toast",
        "show_pinned",
        "show_ticker",
        "show_telemetry",
        "show_scene_badge",
        "show_logo",
        "show_custom_image",
    ):
        assert defaults.get(key) is False, f"{key} must default to False"

    reg = database.create_studio_user(
        username="clean_owner",
        email="clean_owner@example.com",
        password="SellerPassword123!",
        display_name="클린 테스트",
        phone="010-1234-5678",
        tenant_slug="clean1",
        require_slug=True,
    )
    assert reg.get("ok"), reg
    prov = tenant_provisioning.provision_tenant_for_user(reg["user_id"], base_dir=isolated_clean_overlay_env)
    assert prov.get("ok"), prov

    client = live_commerce_server.app.test_client()
    csrf = "csrf-clean1"
    with client.session_transaction() as sess:
        sess["studio_user_id"] = reg["user_id"]
        sess["studio_role"] = "BROADCASTER"
        sess["studio_username"] = "clean_owner"
        sess["studio_tenant_slug"] = "clean1"
        sess["_csrf_token"] = csrf

    # 1) 신규 테넌트 오버레이 기본값 전부 OFF
    rv_set = client.get("/clean1/obs/api/overlay/settings")
    assert rv_set.status_code == 200
    settings = rv_set.get_json()["settings"]
    for key in ("show_timer", "show_toast", "show_pinned", "show_ticker", "show_telemetry", "show_scene_badge"):
        assert settings[key] is False, f"expected {key}=False, got {settings.get(key)}"

    # 2) obs_overlay.html 초기 JS 상태 전부 false + 만료 타이머 숨김 가드 포함
    rv_ov = client.get("/clean1/obs/overlay?mode=monitor")
    assert rv_ov.status_code == 200
    ov_html = rv_ov.get_data(as_text=True)
    for token in (
        "show_timer: false",
        "show_pinned: false",
        "show_toast: false",
        "show_ticker: false",
        "show_telemetry: false",
        "show_scene_badge: false",
    ):
        assert token in ov_html, f"missing overlay default: {token}"
    assert "Date.now() - endMs" in ov_html

    # 3) /live-studio 모든 오버레이 스위치 초기 unchecked + 장면 프리셋 배지 토글 존재
    rv_st = client.get("/clean1/obs/live-studio")
    assert rv_st.status_code == 200
    st_html = rv_st.get_data(as_text=True)
    assert 'id="toggleSceneBadgeShow"' in st_html
    for tid in (
        "toggleProductQuick",
        "toggleTickerQuick",
        "togglePinnedQuick",
        "toggleTimerQuick",
        "toggleTicker",
        "togglePinnedShow",
        "toggleTimerShow",
        "toggleTickerStyle",
        "toggleToast",
        "toggleTelemetryShow",
        "toggleSceneBadgeShow",
    ):
        m = re.search(rf'<input[^>]*id="{tid}"[^>]*>', st_html)
        assert m, f"missing checkbox #{tid}"
        tag_no_handlers = re.sub(r'\bon[a-z]+="[^"]*"', "", m.group(0), flags=re.IGNORECASE)
        assert not re.search(r"\bchecked\b", tag_no_handlers, flags=re.IGNORECASE), f"#{tid} must NOT start checked: {m.group(0)}"

    # 4) 명시적 장면 프리셋(closing) 적용 시 show_scene_badge=True 활성화
    with client.session_transaction() as sess:
        active_csrf = sess.get("_csrf_token") or csrf
    rv_scene = client.post(
        "/clean1/obs/api/studio/scene",
        json={"scene_id": "closing"},
        headers={"X-CSRF-Token": active_csrf},
    )
    assert rv_scene.status_code == 200, rv_scene.get_data(as_text=True)
    sc_settings = rv_scene.get_json()["settings"]
    assert sc_settings["show_scene_badge"] is True
    assert sc_settings["show_pinned"] is True
    assert sc_settings["show_timer"] is True
    assert sc_settings["show_ticker"] is True


def test_load_initial_settings_forces_all_overlays_off_on_first_open():
    import subprocess
    obs_js_path = os.path.join(ROOT_DIR, "static", "js", "unified_studio_obs.js")
    script = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');
const code = fs.readFileSync(process.env.OBS_JS_PATH, 'utf8');

function makeEl(id) {
    return {
        id,
        value: '',
        checked: true,
        innerText: '',
        innerHTML: '',
        style: {},
        dataset: {},
        options: [],
        classList: { add() {}, remove() {}, toggle() {}, contains: () => false },
        addEventListener() {},
        setAttribute() {},
        getAttribute: () => null,
        querySelector: () => null,
        querySelectorAll: () => [],
    };
}

const ids = [
    'togglePinnedShow', 'togglePinnedQuick', 'togglePinnedBottomQuick', 'toggleProductQuick', 'toggleProduct',
    'toggleTicker', 'toggleTickerQuick', 'toggleTickerStyle',
    'toggleTimerShow', 'toggleTimerQuick', 'toggleTimerBottomQuick',
    'toggleToast', 'toggleToastQuick',
    'toggleTelemetryShow', 'toggleSceneBadgeShow',
    'toggleLogoShow', 'toggleLogoQuick', 'toggleCustomImage',
    'productQuickStatusBadge', 'tickerQuickStatusBadge', 'pinnedVisStatusBadge', 'tickerStatusBadge',
    'customImageBadge', 'logoStatusBadge', 'tickerInput', 'themeSelect', 'aspectRatioSelect', 'productPosSelect',
    'overlayIframe'
];
const dom = new Map(ids.map((id) => [id, makeEl(id)]));
const posted = [];
const bcMsgs = [];
const noop = () => {};

const staleSettings = {
    aspect_ratio: '9:16',
    resolution_w: 720,
    resolution_h: 1280,
    theme: 'modern-white',
    ticker_message: '이전 방송 자막 텍스트',
    show_timer: true,
    show_toast: true,
    show_pinned: true,
    show_ticker: true,
    show_telemetry: true,
    show_scene_badge: true,
    show_logo: true,
    show_custom_image: true,
};

const sandbox = {
    console, Date, Math, Number, String, Boolean, Array, Object, Map, Set, JSON, Promise, Error, RegExp, URLSearchParams, parseInt, parseFloat, isNaN,
    setTimeout, clearTimeout, setInterval: () => 0, clearInterval: noop, requestAnimationFrame: noop,
    BroadcastChannel: class { postMessage(m) { bcMsgs.push(m); } addEventListener() {} },
    localStorage: { getItem: () => null, setItem: noop },
    navigator: { mediaDevices: {} },
    showToast: noop,
    addEventListener: noop,
    removeEventListener: noop,
    fetch: async (url, opts) => {
        const u = String(url);
        const jsonHeaders = { get: (k) => String(k || '').toLowerCase() === 'content-type' ? 'application/json' : null };
        if (u === '/api/overlay/settings' && (!opts || !opts.method || opts.method === 'GET')) {
            return { ok: true, headers: jsonHeaders, json: async () => ({ status: 'ok', settings: staleSettings }) };
        }
        if (u === '/api/overlay/settings' && opts && opts.method === 'POST') {
            posted.push(JSON.parse(opts.body));
            return { ok: true, headers: jsonHeaders, json: async () => ({ status: 'ok' }) };
        }
        return { ok: true, headers: jsonHeaders, json: async () => ({ status: 'ok' }) };
    },
    document: {
        getElementById: (id) => dom.get(id) || null,
        querySelector: () => null,
        querySelectorAll: () => [],
        createElement: (t) => makeEl(t),
        addEventListener: noop,
    },
};
sandbox.window = sandbox;
sandbox.window.matchMedia = () => ({ matches: false, addEventListener: noop });
vm.runInNewContext(code, sandbox);

(async () => {
    await sandbox.loadInitialSettings();
    const toggleIds = [
        'togglePinnedShow', 'togglePinnedQuick', 'togglePinnedBottomQuick', 'toggleProductQuick', 'toggleProduct',
        'toggleTicker', 'toggleTickerQuick', 'toggleTickerStyle',
        'toggleTimerShow', 'toggleTimerQuick', 'toggleTimerBottomQuick',
        'toggleToast', 'toggleToastQuick',
        'toggleTelemetryShow', 'toggleSceneBadgeShow',
        'toggleLogoShow', 'toggleLogoQuick', 'toggleCustomImage'
    ];
    for (const id of toggleIds) {
        assert.strictEqual(dom.get(id).checked, false, `#${id} must be unchecked on initial open`);
    }
    assert.ok(posted.length >= 1, 'must POST all-off overlay settings on initial open');
    const saved = posted[0];
    for (const k of ['show_timer', 'show_toast', 'show_pinned', 'show_ticker', 'show_telemetry', 'show_scene_badge', 'show_logo', 'show_custom_image']) {
        assert.strictEqual(saved[k], false, `POSTed ${k} must be false`);
    }
    assert.strictEqual(dom.get('tickerInput').value, '이전 방송 자막 텍스트', 'must preserve ticker text input');
    assert.strictEqual(saved.theme, 'modern-white', 'must preserve theme');
    assert.strictEqual(saved.aspect_ratio, '9:16', 'must preserve aspect ratio');
    console.log('OK');
})().catch((e) => { console.error(e); process.exit(1); });
"""
    env = dict(os.environ)
    env["OBS_JS_PATH"] = obs_js_path
    proc = subprocess.run(["node", "-e", script], capture_output=True, text=True, encoding="utf-8", env=env, timeout=15)
    assert proc.returncode == 0, f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    assert "OK" in proc.stdout
