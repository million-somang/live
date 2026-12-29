# -*- coding: utf-8 -*-
"""프리즘(PRISM) 스타일 실시간 자동 화이트 보정(자동 화이트밸런스 + 맑은 화사함) 검증."""

import json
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
import tenant_core
import tenant_provisioning
import tenant_runtime


PRISM_JS_PATH = os.path.join(ROOT_DIR, "static", "js", "prism_white_balance.js")


def _setup_isolated_env(monkeypatch):
    tmp_dir = tempfile.mkdtemp(prefix="prism_wb_")
    obs_db = os.path.join(tmp_dir, "live_commerce.db")
    mall_db = os.path.join(tmp_dir, "shopping_mall.db")

    monkeypatch.setattr(database, "DB_PATH", obs_db)
    database.init_db(reset=True, db_path=obs_db)
    database.ensure_default_studio_admin()
    admin_res = database.create_studio_user_by_admin(
        username="wb_admin",
        email="wb_admin@example.com",
        password="AdminPassword123!",
        display_name="화이트보정관리자",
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
    live_commerce_server._cached_tenant_cam_tokens.clear()
    live_commerce_server._cached_tenant_ov_tokens.clear()
    security_core.rate_limiter._hits.clear()

    live_commerce_server.app.config["TESTING"] = True
    return tmp_dir, admin_user


def _set_session(client, user, csrf="wb-csrf"):
    with client.session_transaction() as sess:
        sess["studio_user_id"] = user["id"]
        sess["studio_role"] = user["role"]
        sess["studio_username"] = user["username"]
        sess["studio_tenant_slug"] = user.get("tenant_slug") or ""
        sess["_csrf_token"] = csrf


def test_prism_js_syntax_and_templates_wired():
    assert os.path.isfile(PRISM_JS_PATH)
    node_bin = shutil.which("node")
    if node_bin:
        for p in (
            PRISM_JS_PATH,
            os.path.join(ROOT_DIR, "static", "js", "unified_studio_obs.js"),
            os.path.join(ROOT_DIR, "static", "js", "local_agent_bridge.js"),
        ):
            proc = subprocess.run([node_bin, "--check", p], capture_output=True, text=True)
            assert proc.returncode == 0, f"JS 문법 오류({p}): {proc.stderr or proc.stdout}"

    for rel, markers in (
        ("templates/host_mobile.html", ("prism_white_balance.js", "btnMobileHostWbToggle", "hostColorProcessor")),
        ("templates/mobile_cam.html", ("prism_white_balance.js", "btnMobileCamWbToggle", "camColorProcessor")),
        ("templates/remote_cam.html", ("prism_white_balance.js", "btnRemoteCamWbToggle", "remoteColorProcessor")),
        ("templates/unified_studio.html", ("prism_white_balance.js", "prismWhiteBalanceCard", "wbEnabledToggle")),
    ):
        with open(os.path.join(ROOT_DIR, rel), "r", encoding="utf-8") as fp:
            html = fp.read()
        for m in markers:
            assert m in html, f"{rel}에 {m} 누락"


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js runtime required")
def test_prism_white_balance_algorithm_via_node():
    node_bin = shutil.which("node")
    script = f"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

const code = fs.readFileSync({json.dumps(PRISM_JS_PATH)}, 'utf8');
const sandbox = {{ window: {{}}, console }};
sandbox.globalThis = sandbox.window;
vm.runInNewContext(code, sandbox);
const wb = sandbox.window.PrismWhiteBalance;
assert.ok(wb, 'PrismWhiteBalance exported');
assert.strictEqual(wb.DEFAULT_PROFILE.enabled, true);
assert.strictEqual(wb.DEFAULT_PROFILE.preset, 'bright');

// 1) 누런 실내 조명 프레임 (R=185, G=150, B=110) -> 자동 WB 중화 + 밝기 톤업 검증
const pixelCount = 48 * 48;
const warmRgba = new Uint8ClampedArray(pixelCount * 4);
for (let i = 0; i < pixelCount; i++) {{
    warmRgba[i * 4] = 185;
    warmRgba[i * 4 + 1] = 150;
    warmRgba[i * 4 + 2] = 110;
    warmRgba[i * 4 + 3] = 255;
}}
const st = wb.createEstimatorState();
for (let t = 0; t < 15; t++) {{
    wb.analyzePixels(warmRgba, pixelCount, st, wb.PRESETS.bright);
}}
assert.ok(st.gainB > st.gainR, `Expected gainB(${{st.gainB}}) > gainR(${{st.gainR}}) for warm cast`);
assert.ok(st.gainR >= 0.84 && st.gainR <= 1.22);
assert.ok(st.gainB >= 0.84 && st.gainB <= 1.22);

const luts = wb.buildChannelLuts({{ enabled: true, preset: 'bright', auto_wb: true }}, st);
const outR = luts.lutR[185];
const outG = luts.lutG[150];
const outB = luts.lutB[110];
const beforeSpread = 185 - 110;
const afterSpread = Math.abs(outR - outB);
const beforeLuma = 0.299 * 185 + 0.587 * 150 + 0.114 * 110;
const afterLuma = 0.299 * outR + 0.587 * outG + 0.114 * outB;
assert.ok(afterSpread < beforeSpread * 0.65, `Expected yellow cast reduction: before=${{beforeSpread}}, after=${{afterSpread}}`);
assert.ok(afterLuma > beforeLuma + 5, `Expected clean brightening: before=${{beforeLuma}}, after=${{afterLuma}}`);
assert.ok(outR < 255 && outG < 255 && outB < 255, 'Must not harshly clip midtones');

// 2) 고채도 원색(빨강) 상품 프레임 -> 게인 클램핑 안전성 검증
const redRgba = new Uint8ClampedArray(pixelCount * 4);
for (let i = 0; i < pixelCount; i++) {{
    redRgba[i * 4] = 220;
    redRgba[i * 4 + 1] = 30;
    redRgba[i * 4 + 2] = 30;
    redRgba[i * 4 + 3] = 255;
}}
const stRed = wb.createEstimatorState();
for (let t = 0; t < 15; t++) {{
    wb.analyzePixels(redRgba, pixelCount, stRed, wb.PRESETS.bright);
}}
assert.ok(stRed.gainR >= 0.84 && stRed.gainR <= 1.22);
assert.ok(stRed.gainG >= 0.84 && stRed.gainG <= 1.22);
assert.ok(stRed.gainB >= 0.84 && stRed.gainB <= 1.22);

// 3) OFF/바이패스 -> 원본 픽셀 완전 동일
const offLuts = wb.buildChannelLuts({{ enabled: false, preset: 'bright', auto_wb: true }}, st);
assert.strictEqual(offLuts.lutR[185], 185);
assert.strictEqual(offLuts.lutG[150], 150);
assert.strictEqual(offLuts.lutB[110], 110);

console.log('PRISM_ALGO_OK', {{ outR, outG, outB, beforeSpread, afterSpread, beforeLuma: beforeLuma.toFixed(1), afterLuma: afterLuma.toFixed(1) }});
"""
    proc = subprocess.run([node_bin, "-e", script], capture_output=True, text=True)
    assert proc.returncode == 0, f"알고리즘 검증 실패: {proc.stderr or proc.stdout}"
    assert "PRISM_ALGO_OK" in proc.stdout


def test_camera_color_profile_api_auth_cam_token_and_tenant_isolation(monkeypatch):
    tmp_dir, admin_user = _setup_isolated_env(monkeypatch)
    try:
        app = live_commerce_server.app
        # 1) 비인증 GET 차단 (401/403)
        anon = app.test_client()
        assert anon.get("/api/camera/color-profile").status_code in (401, 403)

        # 2) 유효한 cam_token GET 허용 (200), POST 변경 차단 (401/403)
        tok = live_commerce_server.get_studio_cam_token()
        assert anon.post(f"/api/camera/color-profile?cam_token={tok}", json={"preset": "off"}).status_code in (401, 403)
        r_tok = anon.get(f"/api/camera/color-profile?cam_token={tok}")
        assert r_tok.status_code == 200
        d_tok = r_tok.get_json()
        assert d_tok["profile"]["enabled"] is True
        assert d_tok["profile"]["preset"] == "bright"
        assert d_tok["profile"]["auto_wb"] is True

        # 3) 관리자 세션 POST 변경 & rev 증가, 잘못된 preset 400
        admin_client = app.test_client()
        _set_session(admin_client, admin_user, csrf="adm-csrf")
        r_bad = admin_client.post(
            "/api/camera/color-profile",
            json={"preset": "invalid_preset"},
            headers={"X-CSRF-Token": "adm-csrf"},
        )
        assert r_bad.status_code == 400

        r_upd = admin_client.post(
            "/api/camera/color-profile",
            json={"preset": "vivid", "enabled": True, "auto_wb": True},
            headers={"X-CSRF-Token": "adm-csrf"},
        )
        assert r_upd.status_code == 200
        prof = r_upd.get_json()["profile"]
        assert prof["preset"] == "vivid"
        assert prof["enabled"] is True
        assert prof["rev"] >= 2

        # 4) preset='off' 저장 시 enabled 자동 false
        r_off = admin_client.post(
            "/api/camera/color-profile",
            json={"preset": "off"},
            headers={"X-CSRF-Token": "adm-csrf"},
        )
        assert r_off.status_code == 200
        assert r_off.get_json()["profile"]["enabled"] is False

        # 5) 테넌트 격리 검증
        t_res = database.create_studio_user(
            username="wb_seller",
            email="wb_seller@example.com",
            password="SellerPassword123!",
            display_name="보정셀러",
            phone="010-2222-3333",
            tenant_slug="wbshop",
            require_slug=True,
        )
        assert t_res.get("ok"), t_res
        uid = t_res.get("user_id") or (t_res.get("user") or {}).get("id")
        prov = tenant_provisioning.provision_tenant_for_user(uid, base_dir=tmp_dir)
        assert prov.get("ok"), prov
        t_user = database.get_studio_user_by_id(uid)

        t_client = app.test_client()
        _set_session(t_client, t_user, csrf="t-csrf")
        r_t_get = t_client.get("/wbshop/obs/api/camera/color-profile")
        assert r_t_get.status_code == 200
        # 루트를 off로 바꿨어도 테넌트 기본값은 bright ON 유지
        assert r_t_get.get_json()["profile"]["enabled"] is True
        assert r_t_get.get_json()["profile"]["preset"] == "bright"
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
