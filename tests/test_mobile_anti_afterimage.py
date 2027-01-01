# -*- coding: utf-8 -*-
"""
모바일 카메라 잔상(모션 블러 & WebRTC 고스팅) 제거 파이프라인 검증 테스트:
- static/js/webrtc_motion_helper.js 구문 검증 및 4개 핵심 헬퍼 함수 노출 확인
- remote_cam.html / mobile_cam.html: motion hint, H.264 우선 협상, ⚡ 잔상 제거 토글, applyAntiBlurCameraConstraints 연동
- unified_studio_obs.js / unified_studio.html / host_prompter.html / obs_overlay.html: H.264 preferH264OnPeer 연동
- /api/camera/anti-blur GET/POST 엔드포인트 (cam=1, cam=2 분리 및 인증 검사)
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


@pytest.fixture
def isolated_env(monkeypatch):
    tmp_dir = tempfile.mkdtemp(prefix="anti_blur_")
    obs_db = os.path.join(tmp_dir, "live_commerce.db")
    mall_db = os.path.join(tmp_dir, "shopping_mall.db")
    monkeypatch.setattr(database, "DB_PATH", obs_db)
    database.init_db(reset=True, db_path=obs_db)
    database.ensure_default_studio_admin()
    monkeypatch.setattr(mall_database, "MALL_DB_PATH", mall_db)
    mall_database.init_mall_db(db_path=mall_db, create_default_admin=True)
    monkeypatch.setattr(tenant_provisioning, "PROJECT_ROOT", tmp_dir)
    tenant_runtime._tenant_token_epochs.clear()
    tenant_runtime._tenant_stream_stopped.clear()
    tenant_runtime._tenant_runtime_states.clear()
    security_core.rate_limiter._hits.clear()
    live_commerce_server.app.config["TESTING"] = True
    try:
        yield live_commerce_server.app
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def test_webrtc_motion_helper_syntax_and_exports():
    helper_path = os.path.join(ROOT_DIR, "static", "js", "webrtc_motion_helper.js")
    assert os.path.isfile(helper_path)

    node_bin = shutil.which("node")
    if node_bin:
        for rel in ("static/js/webrtc_motion_helper.js", "static/js/unified_studio_obs.js"):
            p = os.path.join(ROOT_DIR, *rel.split("/"))
            proc = subprocess.run([node_bin, "--check", p], capture_output=True, text=True)
            assert proc.returncode == 0, f"JS syntax error ({rel}): {proc.stderr or proc.stdout}"

    with open(helper_path, "r", encoding="utf-8") as fp:
        js = fp.read()

    for sym in (
        "LiveBridgeWebRtcHelper",
        "applyMotionHint",
        "preferH264OnPeer",
        "applyAntiBlurSenderParams",
        "applyAntiBlurCameraConstraints",
    ):
        assert sym in js
    assert "track.contentHint = 'motion'" in js
    assert "video/h264" in js
    assert "setCodecPreferences" in js
    assert "degradationPreference: 'maintain-resolution'" in js
    assert "degradationPreference: 'maintain-framerate'" in js
    assert "params.degradationPreference = cfg.degradationPreference" in js
    assert "boostH264BitrateInSdp" in js
    assert "exposureMode: 'manual'" not in js
    assert "isUdpRelayCandidate" in js


def test_mobile_and_remote_cam_anti_afterimage_wiring():
    for rel in ("templates/remote_cam.html", "templates/mobile_cam.html"):
        p = os.path.join(ROOT_DIR, *rel.split("/"))
        with open(p, "r", encoding="utf-8") as fp:
            html = fp.read()
        assert "webrtc_motion_helper.js?v=12" in html, rel
        assert "LiveBridgeWebRtcHelper.applyMotionHint" in html, rel
        assert "LiveBridgeWebRtcHelper.preferH264OnPeer" in html, rel
        assert "LiveBridgeWebRtcHelper.applyAntiBlurSenderParams" in html, rel
        assert "LiveBridgeWebRtcHelper.applyAntiBlurCameraConstraints" in html, rel
        assert "livebridge_anti_blur" in html, rel
        assert "잔상 제거" in html, rel
        assert "/api/camera/anti-blur" in html, rel


def test_offerers_load_and_call_prefer_h264():
    with open(os.path.join(ROOT_DIR, "templates", "unified_studio.html"), "r", encoding="utf-8") as fp:
        studio_html = fp.read()
    assert "webrtc_motion_helper.js?v=12" in studio_html

    with open(os.path.join(ROOT_DIR, "static", "js", "unified_studio_obs.js"), "r", encoding="utf-8") as fp:
        obs_js = fp.read()
    assert "LiveBridgeWebRtcHelper.preferH264OnPeer(pc)" in obs_js

    with open(os.path.join(ROOT_DIR, "templates", "host_prompter.html"), "r", encoding="utf-8") as fp:
        prompter_html = fp.read()
    assert "webrtc_motion_helper.js?v=1" in prompter_html
    assert prompter_html.count("LiveBridgeWebRtcHelper.preferH264OnPeer(pc)") >= 2

    with open(os.path.join(ROOT_DIR, "templates", "obs_overlay.html"), "r", encoding="utf-8") as fp:
        overlay_html = fp.read()
    assert "webrtc_motion_helper.js?v=12" in overlay_html
    assert "LiveBridgeWebRtcHelper.preferH264OnPeer(pc)" in overlay_html


def test_api_camera_anti_blur_get_and_post(isolated_env):
    app = isolated_env
    ext = {"REMOTE_ADDR": "203.0.113.10"}

    anon = app.test_client()
    assert anon.get("/api/camera/anti-blur?cam=1", environ_base=ext).status_code in (401, 403)
    assert anon.post("/api/camera/anti-blur", json={"cam": 1, "enabled": True}, environ_base=ext).status_code in (401, 403)

    cam_tok = live_commerce_server.get_studio_cam_token()
    r_get1 = anon.get(f"/api/camera/anti-blur?cam=1&cam_token={cam_tok}", environ_base=ext)
    assert r_get1.status_code == 200
    d1 = r_get1.get_json()
    assert d1["status"] == "ok"
    assert d1["cam"] == 1
    assert d1["enabled"] is False

    r_post1 = anon.post(
        f"/api/camera/anti-blur?cam_token={cam_tok}",
        json={"cam": 1, "enabled": True},
        environ_base=ext,
    )
    assert r_post1.status_code == 200
    p1 = r_post1.get_json()
    assert p1["cam"] == 1
    assert p1["enabled"] is True

    # cam=2는 독립적으로 기본값 False 유지
    r_get2 = anon.get(f"/api/camera/anti-blur?cam=2&cam_token={cam_tok}", environ_base=ext)
    assert r_get2.status_code == 200
    assert r_get2.get_json()["enabled"] is False

    # cam=1 재조회 시 True 유지
    r_get1_after = anon.get(f"/api/camera/anti-blur?cam=1&cam_token={cam_tok}", environ_base=ext)
    assert r_get1_after.status_code == 200
    assert r_get1_after.get_json()["enabled"] is True
