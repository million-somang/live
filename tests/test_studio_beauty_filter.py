# -*- coding: utf-8 -*-
"""
라이브 커머스 전용 ✨ 뷰티 · 상품 스튜디오 필터 (Phase A + B + C) 검증 테스트:
- GET/POST /api/studio/beauty-filter 인증 차단(401/403), 기본값(beauty ON), 슬라이더 클램핑(0..100), 프리셋 전환, 테넌트 격리
- 기존 DEFAULT_CAMERA_COLOR_PROFILE (enabled=False, preset='off') 회귀 안전성 유지
- static/js/studio_beauty_filter.js 구문 검사 + VM 단위 테스트(4종 프리셋, normalizeProfile, WebGL 부재 무오류 폴백)
- templates/unified_studio.html 및 static/js/unified_studio_obs.js 필수 DOM ID/핸들러/하위 호환 검증
"""

import os
import shutil
import subprocess
import sys
import tempfile

import pytest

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
import tenant_provisioning
import tenant_runtime


def _read(rel_path: str) -> str:
    with open(os.path.join(ROOT_DIR, *rel_path.split("/")), "r", encoding="utf-8") as fp:
        return fp.read()


@pytest.fixture
def isolated_env(monkeypatch):
    tmp_dir = tempfile.mkdtemp(prefix="studio_beauty_")
    obs_db = os.path.join(tmp_dir, "live_commerce.db")
    mall_db = os.path.join(tmp_dir, "shopping_mall.db")
    monkeypatch.setattr(database, "DB_PATH", obs_db)
    database.init_db(reset=True, db_path=obs_db)
    database.ensure_default_studio_admin()
    admin_res = database.create_studio_user_by_admin(
        username="beauty_admin",
        email="beauty_admin@example.com",
        password="AdminPassword123!",
        display_name="뷰티관리자",
        role="ADMIN",
        status="APPROVED",
    )
    assert admin_res.get("ok"), admin_res
    admin_user = database.get_studio_user_by_id(admin_res["user_id"])

    monkeypatch.setattr(mall_database, "MALL_DB_PATH", mall_db)
    mall_database.init_mall_db(db_path=mall_db, create_default_admin=True)
    monkeypatch.setattr(tenant_provisioning, "PROJECT_ROOT", tmp_dir)
    tenant_runtime._tenant_token_epochs.clear()
    tenant_runtime._tenant_stream_stopped.clear()
    tenant_runtime._tenant_runtime_states.clear()
    security_core.rate_limiter._hits.clear()
    live_commerce_server.app.config["TESTING"] = True
    try:
        yield live_commerce_server.app, admin_user
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _make_admin_client(app, admin_user):
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["studio_user_id"] = admin_user["id"]
        sess["studio_role"] = admin_user["role"]
        sess["studio_username"] = admin_user["username"]
        sess["studio_tenant_slug"] = ""
        sess["_csrf_token"] = "csrf-beauty-ok"
    return client


def test_beauty_filter_api_auth_defaults_clamping_and_presets(isolated_env):
    app, admin_user = isolated_env
    ext = {"REMOTE_ADDR": "203.0.113.10"}

    # 비인증 접근 차단
    anon = app.test_client()
    assert anon.get("/api/studio/beauty-filter", environ_base=ext).status_code in (401, 403)
    assert anon.post("/api/studio/beauty-filter", json={"preset": "prism"}, environ_base=ext).status_code in (401, 403)

    # 기존 화이트밸런스 기본값 회귀 안전성 유지
    assert live_commerce_server.DEFAULT_CAMERA_COLOR_PROFILE["enabled"] is False
    assert live_commerce_server.DEFAULT_CAMERA_COLOR_PROFILE["preset"] == "off"

    adm = _make_admin_client(app, admin_user)
    hdrs = {"X-CSRF-Token": "csrf-beauty-ok"}

    # 초기 기본값: off (원본 FPS 우선, 사용자가 프리셋 선택 시 활성화)
    r_get = adm.get("/api/studio/beauty-filter", environ_base=ext)
    assert r_get.status_code == 200
    d_get = r_get.get_json()
    assert d_get["status"] == "ok"
    prof = d_get["profile"]
    assert prof["enabled"] is False
    assert prof["preset"] == "off"
    assert prof["productGlow"] == 0
    assert prof["skinSmooth"] == 0
    assert prof["jawSlim"] == 0
    assert prof["bodySlim"] == 0
    assert set(d_get["presets"].keys()) == {"off", "beauty", "fashion", "prism"}

    # 잘못된 프리셋 거부 (400)
    r_bad = adm.post("/api/studio/beauty-filter", json={"preset": "unknown_xyz"}, headers=hdrs, environ_base=ext)
    assert r_bad.status_code == 400

    # 슬라이더 클램핑(0..100) 및 custom 전환 저장
    r_custom = adm.post(
        "/api/studio/beauty-filter",
        json={"jawSlim": 999, "skinSmooth": -5, "bodySlim": 32},
        headers=hdrs,
        environ_base=ext,
    )
    assert r_custom.status_code == 200
    cp = r_custom.get_json()["profile"]
    assert cp["preset"] == "custom"
    assert cp["jawSlim"] == 100
    assert cp["skinSmooth"] == 0
    assert cp["bodySlim"] == 32

    # off 프리셋 전환
    r_off = adm.post("/api/studio/beauty-filter", json={"preset": "off"}, headers=hdrs, environ_base=ext)
    assert r_off.status_code == 200
    op = r_off.get_json()["profile"]
    assert op["preset"] == "off"
    assert op["enabled"] is False
    assert op["productGlow"] == 0

    # prism 프리셋 전환 및 재조회 유지
    r_prism = adm.post("/api/studio/beauty-filter", json={"preset": "prism"}, headers=hdrs, environ_base=ext)
    assert r_prism.status_code == 200
    pp = r_prism.get_json()["profile"]
    assert pp["preset"] == "prism"
    assert pp["enabled"] is True
    assert pp["skinSmooth"] == 60
    assert pp["jawSlim"] == 45

    r_check = adm.get("/api/studio/beauty-filter", environ_base=ext)
    assert r_check.get_json()["profile"]["preset"] == "prism"


def test_studio_beauty_filter_js_syntax_vm_and_webgl_fallback():
    node_bin = shutil.which("node")
    assert node_bin, "node is required"

    for rel in ("static/js/studio_beauty_filter.js", "static/js/unified_studio_obs.js"):
        p = os.path.join(ROOT_DIR, *rel.split("/"))
        pr = subprocess.run([node_bin, "--check", p], capture_output=True, text=True)
        assert pr.returncode == 0, f"JS syntax error ({rel}): {pr.stderr}"

    probe = r"""
const fs = require('fs');
const vm = require('vm');
const code = fs.readFileSync(process.argv[1], 'utf8');
const ctx = { window: {}, globalThis: {} };
vm.runInNewContext(code, ctx);
const api = ctx.window.StudioBeautyFilter;
if (!api) process.exit(1);
if (api.DEFAULT_BEAUTY_PROFILE.preset !== 'off' || api.DEFAULT_BEAUTY_PROFILE.enabled !== false) process.exit(2);
for (const p of ['off', 'beauty', 'fashion', 'prism']) {
  if (!api.BEAUTY_PRESETS[p]) process.exit(3);
}
const n = api.normalizeProfile({ preset: 'custom', enabled: true, jawSlim: 250, skinSmooth: -12, bodySlim: 44.6 });
if (n.jawSlim !== 100 || n.skinSmooth !== 0 || n.bodySlim !== 45) process.exit(4);
const off = api.normalizeProfile({ preset: 'off', enabled: true });
if (off.enabled !== false) process.exit(5);
const pipe = api.createBeautyPipeline();
if (pipe.isAvailable() !== false) process.exit(6);
if (pipe.processSource({}, 320, 568, api.DEFAULT_BEAUTY_PROFILE) !== null) process.exit(7);
pipe.dispose();
"""
    p_vm = subprocess.run(
        [node_bin, "-e", probe, os.path.join(ROOT_DIR, "static", "js", "studio_beauty_filter.js")],
        capture_output=True,
        text=True,
    )
    assert p_vm.returncode == 0, f"Beauty filter VM check failed (rc={p_vm.returncode}): {p_vm.stderr}"


def test_unified_studio_beauty_dom_wiring_and_legacy_compat():
    html = _read("templates/unified_studio.html")
    required_tokens = (
        "studio_beauty_filter.js?v=20261230h",
        "unified_studio_obs.js?v=20261230m",
        'id="monitorBeautyPreviewCanvas"',
        'id="prismWhiteBalanceCard"',
        'id="wbEnabledToggle"',
        'id="wbSyncStatusText"',
        'id="beautyFilterStatusBadge"',
        'id="beautyMasterToggle"',
        'id="btnBeautyBeforeAfter"',
        'id="beautyPresetGroup"',
        'id="beautyAdvancedAccordion"',
        'id="beautyCheck_autoWb"',
        'data-beauty-preset="off"',
        'data-beauty-preset="beauty"',
        'data-beauty-preset="fashion"',
        'data-beauty-preset="prism"',
    )
    for tok in required_tokens:
        assert tok in html, f"Missing token in unified_studio.html: {tok}"

    for slider_key in (
        "productGlow", "colorPop", "skinSmooth", "skinBright", "rosyTint",
        "jawSlim", "faceSlim", "eyeEnlarge", "noseSlim", "bodySlim",
    ):
        assert f'id="beautySlider_{slider_key}"' in html, slider_key
        assert f'id="beautyVal_{slider_key}"' in html, slider_key

    obs_js = _read("static/js/unified_studio_obs.js")
    for fn in (
        "initStudioBeautyFilter",
        "selectStudioBeautyPreset",
        "toggleStudioBeautyEnabled",
        "onStudioBeautySliderInput",
        "onStudioBeautyAutoWbChange",
        "resetStudioBeautyPreset",
    ):
        assert fn in obs_js, fn
