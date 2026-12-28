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

    # 3) /live-studio 모든 오버레이 스위치 초기 unchecked + 장면 프리셋 배지 토글 존재 + 팝오버 위치 검증
    rv_st = client.get("/clean1/obs/live-studio")
    assert rv_st.status_code == 200
    st_html = rv_st.get_data(as_text=True)
    assert 'id="toggleSceneBadgeShow"' in st_html
    assert 'class="scene-preset-popover"' in st_html
    assert 'id="btnScenePresetPopover"' in st_html
    assert 'id="btnSceneClearAllOverlays"' in st_html
    idx_quick = st_html.index('id="obsQuickOverlayBar"')
    idx_trigger = st_html.index('id="btnScenePresetPopover"')
    idx_pop = st_html.index('id="scenePresetBar"')
    idx_strip = st_html.index('id="camQuickControlStrip"')
    idx_tel = st_html.index('id="ytMonitorTelemetryBar"')
    assert idx_quick < idx_trigger < idx_pop < idx_strip < idx_tel, "scenePresetBar must live inside top #obsQuickOverlayBar popover"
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


def test_scene_preset_popover_lifecycle_and_clear_all():
    import subprocess
    assist_js_path = os.path.join(ROOT_DIR, "static", "js", "studio_assist.js")
    script = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');
const code = fs.readFileSync(process.env.ASSIST_JS_PATH, 'utf8');

function makeClassList() {
    const s = new Set();
    return {
        add: (c) => s.add(c),
        remove: (c) => s.delete(c),
        toggle: (c, force) => {
            if (force === undefined) {
                if (s.has(c)) { s.delete(c); return false; }
                s.add(c); return true;
            }
            if (force) s.add(c); else s.delete(c);
            return !!force;
        },
        contains: (c) => s.has(c),
    };
}

function makeEl(id) {
    const attrs = new Map();
    const listeners = new Map();
    return {
        id,
        value: '',
        checked: false,
        innerText: '',
        innerHTML: '',
        style: {},
        dataset: {},
        classList: makeClassList(),
        setAttribute: (k, v) => attrs.set(k, String(v)),
        getAttribute: (k) => attrs.has(k) ? attrs.get(k) : null,
        addEventListener: (ev, fn) => {
            if (!listeners.has(ev)) listeners.set(ev, []);
            listeners.get(ev).push(fn);
        },
        contains: () => false,
        querySelector: () => null,
        querySelectorAll: () => [],
    };
}

const domIds = [
    'scenePresetPopoverWrap', 'btnScenePresetPopover', 'scenePresetBar', 'activeSceneBadge',
    'btnScene_waiting', 'btnScene_opening', 'btnScene_showcase', 'btnScene_closing',
    'toggleSceneBadgeShow', 'themeSelect', 'tickerInput', 'overlayIframe',
    'productQuickStatusBadge', 'tickerQuickStatusBadge', 'pinnedVisStatusBadge', 'tickerStatusBadge',
    'toggleProductQuick', 'togglePinnedQuick', 'togglePinnedShow', 'togglePinnedBottomQuick', 'toggleProduct',
    'toggleTickerQuick', 'toggleTicker', 'toggleTickerStyle',
    'toggleTimerQuick', 'toggleTimerShow', 'toggleTimerBottomQuick',
];
const dom = new Map(domIds.map((id) => [id, makeEl(id)]));
const wrap = dom.get('scenePresetPopoverWrap');
const pop = dom.get('scenePresetBar');
const trigger = dom.get('btnScenePresetPopover');
const badge = dom.get('activeSceneBadge');
const sceneBtns = ['waiting', 'opening', 'showcase', 'closing'].map((sid) => {
    const b = dom.get(`btnScene_${sid}`);
    b.setAttribute('data-scene-id', sid);
    return b;
});
wrap.contains = (target) => target === wrap || target === pop || target === trigger;

const docListeners = new Map();
let hideAllCalled = 0;
let overlayTouched = 0;
const noop = () => {};

const sandbox = {
    console, Date, Math, Number, String, Boolean, Array, Object, Map, Set, JSON, Promise, Error, RegExp, URLSearchParams,
    setTimeout, clearTimeout, setInterval: () => 0, clearInterval: noop,
    BroadcastChannel: class { postMessage() {} addEventListener() {} },
    showToast: noop,
    hideAllStudioOverlays: () => { hideAllCalled += 1; },
    __markStudioOverlayTouched: () => { overlayTouched += 1; },
    __studioCleanOverlaysApplied: true,
    fetch: async (url, opts) => {
        const u = String(url);
        if (u === '/api/studio/scenes') {
            return { ok: true, json: async () => ({ active_scene: { scene_id: 'closing', label: '마감 임박' } }) };
        }
        if (u === '/api/studio/scene' && opts && opts.method === 'POST') {
            return {
                ok: true,
                json: async () => ({
                    status: 'ok',
                    active_scene: { scene_id: 'closing', label: '마감 임박' },
                    settings: { theme: 'vivid-pink', show_pinned: true, show_ticker: true, show_timer: true, show_scene_badge: true },
                    timer: { active: true, minutes: 5, label: '마감 임박' },
                    ticker_message: '마감 임박!',
                }),
            };
        }
        return { ok: true, json: async () => ({ status: 'ok' }) };
    },
    document: {
        getElementById: (id) => dom.get(id) || null,
        querySelector: (sel) => sel === 'meta[name="csrf-token"]' ? { getAttribute: () => 'tok' } : null,
        querySelectorAll: (sel) => String(sel).includes('data-scene-id') ? sceneBtns : [],
        addEventListener: (ev, fn) => {
            if (!docListeners.has(ev)) docListeners.set(ev, []);
            docListeners.get(ev).push(fn);
        },
    },
};
sandbox.window = sandbox;
vm.runInNewContext(code, sandbox);

(async () => {
    // Trigger DOMContentLoaded to bind popover outside-click/Escape handlers
    for (const fn of (docListeners.get('DOMContentLoaded') || [])) fn();
    await new Promise((r) => setTimeout(r, 20));

    // Clean initial open ignores stale DB active_scene
    assert.strictEqual(badge.innerText, '기본 화면');
    assert.strictEqual(trigger.classList.contains('has-scene'), false);

    // Toggle open
    sandbox.StudioAssist.toggleScenePresetPopover();
    assert.strictEqual(pop.classList.contains('open'), true);
    assert.strictEqual(pop.getAttribute('aria-hidden'), 'false');
    assert.strictEqual(trigger.getAttribute('aria-expanded'), 'true');

    // Inside click keeps open
    for (const fn of (docListeners.get('click') || [])) fn({ target: pop });
    assert.strictEqual(pop.classList.contains('open'), true);

    // Outside click closes
    for (const fn of (docListeners.get('click') || [])) fn({ target: makeEl('outside') });
    assert.strictEqual(pop.classList.contains('open'), false);
    assert.strictEqual(trigger.getAttribute('aria-expanded'), 'false');

    // Escape closes
    sandbox.StudioAssist.toggleScenePresetPopover();
    assert.strictEqual(pop.classList.contains('open'), true);
    for (const fn of (docListeners.get('keydown') || [])) fn({ key: 'Escape' });
    assert.strictEqual(pop.classList.contains('open'), false);

    // applyScenePreset updates badge, has-scene, marks touched, and auto-closes popover
    sandbox.StudioAssist.openScenePresetPopover();
    await sandbox.StudioAssist.applyScenePreset('closing');
    assert.strictEqual(pop.classList.contains('open'), false);
    assert.strictEqual(badge.innerText, '마감 임박');
    assert.strictEqual(trigger.classList.contains('has-scene'), true);
    assert.strictEqual(overlayTouched, 1);

    // clearAllOverlaysAndScene invokes hideAllStudioOverlays and resets UI
    sandbox.StudioAssist.openScenePresetPopover();
    sandbox.StudioAssist.clearAllOverlaysAndScene();
    assert.strictEqual(hideAllCalled, 1);
    assert.strictEqual(badge.innerText, '기본 화면');
    assert.strictEqual(trigger.classList.contains('has-scene'), false);
    assert.strictEqual(pop.classList.contains('open'), false);
    console.log('OK');
})().catch((e) => { console.error(e); process.exit(1); });
"""
    env = dict(os.environ)
    env["ASSIST_JS_PATH"] = assist_js_path
    proc = subprocess.run(["node", "-e", script], capture_output=True, text=True, encoding="utf-8", env=env, timeout=15)
    assert proc.returncode == 0, f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    assert "OK" in proc.stdout
