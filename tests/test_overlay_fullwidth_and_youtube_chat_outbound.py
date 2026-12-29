# -*- coding: utf-8 -*-
"""
오버레이 가로 100% 확장(좌우 8px 최소 여백) 및
유튜브 Outbound 채팅 이중 경로(로컬 PC 에이전트 릴레이 + YouTube Data API v3 OAuth) 회귀 검증.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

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
def isolated_app(monkeypatch):
    tmp_dir = tempfile.mkdtemp(prefix="yt_fw_outbound_")
    obs_db = os.path.join(tmp_dir, "live_commerce.db")
    mall_db = os.path.join(tmp_dir, "shopping_mall.db")

    monkeypatch.setattr(database, "DB_PATH", obs_db)
    database.init_db(reset=True, db_path=obs_db)
    database.ensure_default_studio_admin()
    admin_res = database.create_studio_user_by_admin(
        username="fw_admin",
        email="fw_admin@example.com",
        password="AdminPassword123!",
        display_name="테스트관리자",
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

    with live_commerce_server._outbound_relay_lock:
        live_commerce_server._outbound_relay_state["agent_updated_at"] = 0.0
        live_commerce_server._outbound_relay_state["agent_has_display"] = False
        live_commerce_server._outbound_relay_state["outbound_channels"] = {}
        live_commerce_server._outbound_relay_state["pending_commands"].clear()
    live_commerce_server._drain_local_outbound_results()
    live_commerce_server.youtube_chat_poller.video_id = ""
    live_commerce_server.youtube_oauth_client._live_chat_id_cache.clear()
    live_commerce_server.platform_tracker.clear_mock_chats()

    live_commerce_server.app.config["TESTING"] = True
    try:
        yield live_commerce_server.app, admin_user
    finally:
        with live_commerce_server._outbound_relay_lock:
            live_commerce_server._outbound_relay_state["agent_updated_at"] = 0.0
            live_commerce_server._outbound_relay_state["agent_has_display"] = False
            live_commerce_server._outbound_relay_state["outbound_channels"] = {}
            live_commerce_server._outbound_relay_state["pending_commands"].clear()
        live_commerce_server.youtube_chat_poller.video_id = ""
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _auth_client(app, user):
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["studio_user_id"] = user["id"]
        sess["studio_role"] = user["role"]
        sess["studio_username"] = user["username"]
        sess["studio_tenant_slug"] = user.get("tenant_slug") or ""
        sess["_csrf_token"] = "test-csrf-token"
    return client


def _csrf_headers():
    return {"X-CSRF-Token": "test-csrf-token"}


def test_js_syntax_and_fullwidth_overlay_contract():
    js_files = [
        os.path.join(ROOT_DIR, "static", "js", "unified_studio_obs.js"),
        os.path.join(ROOT_DIR, "static", "js", "unified_studio_broadcast.js"),
        os.path.join(ROOT_DIR, "static", "js", "local_agent_bridge.js"),
    ]
    node_bin = shutil.which("node")
    if node_bin:
        for path in js_files:
            proc = subprocess.run([node_bin, "--check", path], capture_output=True, text=True)
            assert proc.returncode == 0, f"JS 문법 오류({path}): {proc.stderr or proc.stdout}"

    with open(js_files[0], "r", encoding="utf-8") as fp:
        obs_js = fp.read()

    # RTMP 캔버스 2/3 고정폭 제거 & 100% 풀폭(좌우 8px) 적용 검증
    assert "const tkMarginX = Math.round(8 * resScale);" in obs_js
    assert "const tkW = Math.max(200, targetW - tkMarginX * 2);" in obs_js
    assert "const tmMarginX = Math.round(8 * resScale);" in obs_js
    assert "const tmW = Math.max(200, targetW - tmMarginX * 2);" in obs_js
    assert "const marginX = Math.round(8 * resScale);" in obs_js
    assert "const cardW = Math.max(200, targetW - marginX * 2);" in obs_js
    assert "(isVert ? 330 : 390) * pScale" not in obs_js
    # 방송급 와이드 3단 홈쇼핑 레이아웃 및 자막/타이머 배지 검증
    for marker in ("현재 방송 상품", "⚡ 라이브 특가", "📢 LIVE 안내", "⚡ 타임특가", "priceBoxX", "createLinearGradient", "drawEllipsisText"):
        assert marker in obs_js, f"RTMP 캔버스 디자인 요소 누락: {marker}"

    # 프리뷰/OBS HTML 좌우 8px(calc(100% - 16px)) 통일 검증
    with open(os.path.join(ROOT_DIR, "templates", "obs_overlay.html"), "r", encoding="utf-8") as fp:
        ov_html = fp.read()
    assert "width: calc(100% - 16px);" in ov_html
    assert "width: calc(100% - 16px) !important;" in ov_html
    assert "\n            width: calc(100% - 48px) !important;" not in ov_html
    assert "\n            width: calc(100% - 70px);" not in ov_html


def test_hardcoded_channel_id_removed_and_live_chat_navigation_helper():
    with open(os.path.join(ROOT_DIR, "simulcast_selectors.json"), "r", encoding="utf-8") as fp:
        sel = json.load(fp)
    assert "UCAHMDwerww8SD23NQ4fKHEQ" not in json.dumps(sel)
    assert sel["youtube"]["home_url"] == "https://studio.youtube.com/"

    with open(os.path.join(ROOT_DIR, "live_commerce_server.py"), "r", encoding="utf-8") as fp:
        src = fp.read()
    assert "UCAHMDwerww8SD23NQ4fKHEQ" not in src

    class FakePage:
        def __init__(self, url):
            self.url = url
            self.visited = []

        def goto(self, target_url, **kwargs):
            self.visited.append(target_url)
            self.url = target_url

    bridge = live_commerce_server.SimulcastAutomationBridge(tenant_slug="yt-nav-test")
    try:
        fake_page = FakePage("https://studio.youtube.com/")
        ok = bridge._ensure_youtube_live_chat_page(fake_page, "ABC123xyz")
        assert ok is True
        assert fake_page.visited == ["https://www.youtube.com/live_chat?v=ABC123xyz&is_popout=1"]
        # 이미 해당 video_id live_chat 페이지면 중복 이동하지 않음
        assert bridge._ensure_youtube_live_chat_page(fake_page, "ABC123xyz") is True
        assert len(fake_page.visited) == 1
        # Google 로그인 화면에서는 이동을 건너뜀
        login_page = FakePage("https://accounts.google.com/signin/v2/identifier")
        assert bridge._ensure_youtube_live_chat_page(login_page, "ABC123xyz") is False
        assert login_page.visited == []
    finally:
        shutil.rmtree(bridge.profiles_root, ignore_errors=True)


def test_cloud_to_local_agent_outbound_relay_e2e(isolated_app, monkeypatch):
    app, admin_user = isolated_app
    client = _auth_client(app, admin_user)
    monkeypatch.setattr(live_commerce_server, "_has_local_gui_display", lambda: False)

    live_commerce_server.youtube_chat_poller.video_id = "LIVE_VID_001"

    # 1) 로컬 PC 에이전트가 미로그인 상태로 sync → /api/chat/outbound/connect 시 OPEN_LOGIN 명령이 릴레이 큐에 적재됨
    r_sync1 = client.post(
        "/api/agent/bridge-sync?agent_bridge=1",
        json={
            "local_ip": "192.168.0.77",
            "pc_ip": "192.168.0.77",
            "agent_has_display": True,
            "outbound_channels": {
                "YOUTUBE": {"platform": "YOUTUBE", "connected": False, "browser_running": False, "logged_in": False, "state": "NOT_CONNECTED"},
            },
        },
        headers={"X-Local-Agent-Bridge": "1", "X-Test-Bridge-Sync": "1"},
    )
    assert r_sync1.status_code == 200

    r_conn = client.post(
        "/api/chat/outbound/connect",
        json={"platforms": ["YOUTUBE"]},
        headers=_csrf_headers(),
    )
    assert r_conn.status_code == 200
    assert r_conn.get_json()["via"] == "local_agent"

    r_sync2 = client.post(
        "/api/agent/bridge-sync?agent_bridge=1",
        json={
            "local_ip": "192.168.0.77",
            "pc_ip": "192.168.0.77",
            "agent_has_display": True,
            "outbound_channels": {
                "YOUTUBE": {"platform": "YOUTUBE", "connected": True, "browser_running": True, "logged_in": True, "state": "READY", "label": "연결됨"},
            },
        },
        headers={"X-Local-Agent-Bridge": "1", "X-Test-Bridge-Sync": "1"},
    )
    assert r_sync2.status_code == 200
    cmds = r_sync2.get_json()["outbound_commands"]
    assert any(c["action"] == "OPEN_LOGIN" and c["platform"] == "youtube" and c["video_id"] == "LIVE_VID_001" for c in cmds)

    # 2) 이제 관리자 채팅 발송 → QUEUED & 다음 bridge-sync 응답에 SEND_CHAT(video_id 포함) 전달
    r_send = client.post(
        "/api/chat/send",
        json={"mode": "ADMIN", "platform": "YOUTUBE", "target_platforms": ["YOUTUBE"], "message": "안녕하세요 여러분"},
        headers=_csrf_headers(),
    )
    assert r_send.status_code == 200
    send_data = r_send.get_json()
    assert send_data["outbound_status"]["YOUTUBE"]["status"] == "QUEUED"
    assert send_data["outbound_status"]["YOUTUBE"]["via"] == "local_agent"
    chat_id = send_data["chat"].get("db_id") or send_data["chat"]["id"]

    # 3) 자동답변(AUTO_REPLY)도 동일한 릴레이 큐에 적재됨
    auto_res = live_commerce_server._safe_dispatch_outbound_chat(["YOUTUBE"], "주문 접수되었습니다", chat_id=None, source="AUTO_REPLY")
    assert auto_res["outbound_status"]["YOUTUBE"]["status"] == "QUEUED"

    r_sync3 = client.post(
        "/api/agent/bridge-sync?agent_bridge=1",
        json={
            "local_ip": "192.168.0.77",
            "pc_ip": "192.168.0.77",
            "agent_has_display": True,
            "outbound_channels": {
                "YOUTUBE": {"platform": "YOUTUBE", "connected": True, "browser_running": True, "logged_in": True, "state": "READY", "label": "연결됨"},
            },
        },
        headers={"X-Local-Agent-Bridge": "1", "X-Test-Bridge-Sync": "1"},
    )
    cmds3 = r_sync3.get_json()["outbound_commands"]
    send_cmd = next((c for c in cmds3 if c["action"] == "SEND_CHAT" and c["chat_id"] == chat_id), None)
    assert send_cmd is not None
    assert send_cmd["video_id"] == "LIVE_VID_001"
    assert send_cmd["message"] == "안녕하세요 여러분"
    assert any(c["action"] == "SEND_CHAT" and c["source"] == "AUTO_REPLY" for c in cmds3)

    # 4) 로컬 PC 에이전트가 SENT 결과 보고 → 클라우드 DB/트래커에 SENT 반영 확인
    r_sync4 = client.post(
        "/api/agent/bridge-sync?agent_bridge=1",
        json={
            "local_ip": "192.168.0.77",
            "pc_ip": "192.168.0.77",
            "agent_has_display": True,
            "outbound_channels": {
                "YOUTUBE": {"platform": "YOUTUBE", "connected": True, "browser_running": True, "logged_in": True, "state": "READY", "label": "연결됨"},
            },
            "outbound_results": [
                {
                    "cmd_id": send_cmd["cmd_id"],
                    "chat_id": chat_id,
                    "tenant_slug": send_cmd["tenant_slug"],
                    "obs_db_path": send_cmd["obs_db_path"],
                    "platform": "YOUTUBE",
                    "status": "SENT",
                    "detail": "전송 완료",
                    "source": "SEND",
                    "latency_ms": 42.5,
                }
            ],
        },
        headers={"X-Local-Agent-Bridge": "1", "X-Test-Bridge-Sync": "1"},
    )
    assert r_sync4.status_code == 200
    assert r_sync4.get_json()["outbound_results_applied"] == 1

    rows = database.get_recent_chats(limit=10)
    target_row = next((r for r in rows if r["id"] == chat_id), None)
    assert target_row is not None
    ob_json = json.loads(target_row["outbound_status_json"])
    assert ob_json["YOUTUBE"]["status"] == "SENT"
    assert ob_json["YOUTUBE"]["via"] == "local_agent"


def test_youtube_oauth_api_direct_send_and_relay_fallback(isolated_app, monkeypatch):
    app, admin_user = isolated_app
    client = _auth_client(app, admin_user)

    # 설정 저장 후 GET 조회 시 client_secret 원문 비노출 검증
    r_save = client.post(
        "/api/youtube/oauth/config",
        json={"client_id": "test-client-id.apps.googleusercontent.com", "client_secret": "SUPER_SECRET_123"},
        headers=_csrf_headers(),
    )
    assert r_save.status_code == 200
    r_get = client.get("/api/youtube/oauth/config")
    g_data = r_get.get_json()
    assert g_data["configured"] is True
    assert g_data["has_client_secret"] is True
    assert "SUPER_SECRET_123" not in json.dumps(g_data)

    # refresh_token 저장 후 연동 상태 확인
    database.set_overlay_state("youtube_oauth_refresh_token", "refresh-tok-abc")
    database.set_overlay_state("youtube_oauth_access_token", "access-tok-xyz")
    database.set_overlay_state("youtube_oauth_token_expires_at", str(time.time() + 1800))
    live_commerce_server.youtube_chat_poller.video_id = "OAUTH_VID_77"

    calls = []

    def fake_http_json(url, method="GET", headers=None, body_bytes=None, timeout=6.0):
        calls.append((method, url))
        if "/videos?" in url:
            return 200, {"items": [{"liveStreamingDetails": {"activeLiveChatId": "CHAT_ID_999"}}]}
        if "/liveChat/messages?" in url:
            return 200, {"id": "msg_1"}
        return 500, {"error": "unexpected"}

    monkeypatch.setattr(live_commerce_server.youtube_oauth_client, "_http_json", fake_http_json)

    # 1순위 OAuth 직송 성공 검증
    r_send = client.post(
        "/api/chat/send",
        json={"mode": "ADMIN", "platform": "YOUTUBE", "target_platforms": ["YOUTUBE"], "message": "OAuth 직송 테스트"},
        headers=_csrf_headers(),
    )
    assert r_send.status_code == 200
    ob = r_send.get_json()["outbound_status"]["YOUTUBE"]
    assert ob["status"] == "SENT"
    assert ob["via"] == "youtube_oauth_api"
    assert any("/liveChat/messages?" in u for _, u in calls)

    # OAuth 실패 시 로컬 PC 에이전트 릴레이로 자동 폴백 검증
    def failing_http_json(url, method="GET", headers=None, body_bytes=None, timeout=6.0):
        return 403, {"error": {"message": "quotaExceeded"}}

    monkeypatch.setattr(live_commerce_server.youtube_oauth_client, "_http_json", failing_http_json)
    with live_commerce_server._outbound_relay_lock:
        live_commerce_server._outbound_relay_state["agent_updated_at"] = time.time()
        live_commerce_server._outbound_relay_state["outbound_channels"] = {
            "YOUTUBE": {"platform": "YOUTUBE", "connected": True, "browser_running": True, "logged_in": True, "state": "READY", "label": "연결됨"}
        }
    fb_res = live_commerce_server._safe_dispatch_outbound_chat(["YOUTUBE"], "폴백 테스트", chat_id=None, source="SEND")
    assert fb_res["outbound_status"]["YOUTUBE"]["status"] == "QUEUED"
    assert fb_res["outbound_status"]["YOUTUBE"]["via"] == "local_agent"
