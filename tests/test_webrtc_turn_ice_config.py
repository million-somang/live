# -*- coding: utf-8 -*-
"""
WebRTC TURN(coturn) 동적 ICE 자격증명 API 및 4개 클라이언트 연동 검증 테스트:
- 비인증 GET /api/camera/webrtc/ice-config 차단 (401/403)
- cam_token / ov_token / 스튜디오 관리자 세션 허용 (200)
- WEBRTC_TURN_SECRET 미설정 시 STUN 전용 폴백 (turn_enabled=False)
- WEBRTC_TURN_HOST/PORT/SECRET 설정 시 HMAC-SHA1 임시 자격증명 및 UDP/TCP TURN URL 정확성 검증
- unified_studio_obs.js / mobile_cam.html / remote_cam.html / obs_overlay.html 연동 & keepalive 확인
"""

import base64
import hashlib
import hmac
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


@pytest.fixture
def isolated_env(monkeypatch):
    tmp_dir = tempfile.mkdtemp(prefix="webrtc_turn_")
    obs_db = os.path.join(tmp_dir, "live_commerce.db")
    mall_db = os.path.join(tmp_dir, "shopping_mall.db")
    monkeypatch.setattr(database, "DB_PATH", obs_db)
    database.init_db(reset=True, db_path=obs_db)
    database.ensure_default_studio_admin()
    admin_res = database.create_studio_user_by_admin(
        username="turn_admin",
        email="turn_admin@example.com",
        password="AdminPassword123!",
        display_name="턴관리자",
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


def test_ice_config_auth_and_stun_fallback(isolated_env, monkeypatch):
    app, admin_user = isolated_env
    monkeypatch.delenv("WEBRTC_TURN_HOST", raising=False)
    monkeypatch.delenv("WEBRTC_TURN_SECRET", raising=False)
    monkeypatch.delenv("WEBRTC_TURN_URL", raising=False)

    ext = {"REMOTE_ADDR": "203.0.113.10"}
    anon = app.test_client()
    assert anon.get("/api/camera/webrtc/ice-config", environ_base=ext).status_code in (401, 403)

    cam_tok = live_commerce_server.get_studio_cam_token()
    r_cam = anon.get(f"/api/camera/webrtc/ice-config?cam_token={cam_tok}", environ_base=ext)
    assert r_cam.status_code == 200
    d_cam = r_cam.get_json()
    assert d_cam["status"] == "ok"
    assert d_cam["turn_enabled"] is False
    assert any("stun.l.google.com:19302" in str(s.get("urls")) for s in d_cam["ice_servers"])

    ov_anon = app.test_client()
    ov_tok = live_commerce_server.get_studio_overlay_token()
    r_ov = ov_anon.get(f"/api/camera/webrtc/ice-config?ov_token={ov_tok}", environ_base=ext)
    assert r_ov.status_code == 200

    adm = app.test_client()
    with adm.session_transaction() as sess:
        sess["studio_user_id"] = admin_user["id"]
        sess["studio_role"] = admin_user["role"]
        sess["studio_username"] = admin_user["username"]
        sess["studio_tenant_slug"] = ""
        sess["_csrf_token"] = "csrf-ok"
    assert adm.get("/api/camera/webrtc/ice-config", environ_base=ext).status_code == 200


def test_ice_config_generates_valid_hmac_sha1_turn_credentials(isolated_env, monkeypatch):
    app, _admin_user = isolated_env
    monkeypatch.setenv("WEBRTC_TURN_HOST", "49.50.132.140")
    monkeypatch.setenv("WEBRTC_TURN_PORT", "3478")
    monkeypatch.setenv("WEBRTC_TURN_SECRET", "unit-test-turn-secret")

    cam_tok = live_commerce_server.get_studio_cam_token()
    r = app.test_client().get(f"/api/camera/webrtc/ice-config?cam_token={cam_tok}")
    assert r.status_code == 200
    data = r.get_json()
    assert data["turn_enabled"] is True

    turn_entry = next((s for s in data["ice_servers"] if "username" in s and "credential" in s), None)
    assert turn_entry is not None
    assert "turn:49.50.132.140:3478?transport=udp" in turn_entry["urls"]
    assert "turn:49.50.132.140:3478?transport=tcp" in turn_entry["urls"]

    expected_cred = base64.b64encode(
        hmac.new(b"unit-test-turn-secret", turn_entry["username"].encode("utf-8"), hashlib.sha1).digest()
    ).decode("ascii")
    assert turn_entry["credential"] == expected_cred


def test_all_four_webrtc_clients_wired_with_ice_config_and_keepalive():
    obs_js_path = os.path.join(ROOT_DIR, "static", "js", "unified_studio_obs.js")
    node_bin = shutil.which("node")
    if node_bin:
        proc = subprocess.run([node_bin, "--check", obs_js_path], capture_output=True, text=True)
        assert proc.returncode == 0, f"JS syntax error: {proc.stderr or proc.stdout}"

    with open(obs_js_path, "r", encoding="utf-8") as fp:
        obs_js = fp.read()
    assert "/api/camera/webrtc/ice-config" in obs_js
    assert "const MAX_STUDIO_WEBRTC_ATTEMPTS = 4;" in obs_js
    assert "setTimeout(finish, 3500);" in obs_js
    assert "typ relay" in obs_js
    assert "TURN 릴레이" in obs_js

    with open(os.path.join(ROOT_DIR, "templates", "mobile_cam.html"), "r", encoding="utf-8") as fp:
        mc = fp.read()
    assert "/api/camera/webrtc/ice-config" in mc
    assert "waitForIceGathering(pc, 2500);" in mc
    assert "(webrtcConnectedCount > 0) ? 1000 : minIntervalMs" in mc

    with open(os.path.join(ROOT_DIR, "templates", "remote_cam.html"), "r", encoding="utf-8") as fp:
        rc = fp.read()
    assert "/api/camera/webrtc/ice-config" in rc
    assert "setTimeout(resolve, 2500);" in rc
    assert "hasActiveRemoteWebRtcPeer() ? 1000 : minIntervalMs" in rc

    with open(os.path.join(ROOT_DIR, "templates", "obs_overlay.html"), "r", encoding="utf-8") as fp:
        ov = fp.read()
    assert "/api/camera/webrtc/ice-config" in ov
    assert "setTimeout(resolve, 2500);" in ov
