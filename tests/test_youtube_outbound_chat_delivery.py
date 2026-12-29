# -*- coding: utf-8 -*-
"""
유튜브 관리자 채팅 송출 안정화 및 UX 개선 검증 테스트:
- 실제 Chrome → Edge → 내장 Chromium 폴백 기동 (--enable-automation 제외)
- Google __Secure-* 인증 쿠키 판별 및 최신 YouTube yt-button-shape 셀렉터
- 미연결 상태에서 보낸 관리자 채팅의 자동 재전송(Auto-Retry) 큐 적재
- PC 에이전트 bridge-sync READY 전환 시 동일 응답에 SEND_CHAT 즉시 플러시
- YouTube OAuth 콜백 완료 시 대기 채팅 자동 직송
- POST /api/chat/outbound/retry 단건/전체 수동 재시도
- bridge-sync active_youtube_video_id 사전 동기화
- 스튜디오 #ytOutboundConnectModal 및 클릭형 경고 배지 계약 검증
"""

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
import tenant_provisioning
import tenant_runtime


@pytest.fixture
def isolated_app(monkeypatch):
    tmp_dir = tempfile.mkdtemp(prefix="yt_chat_delivery_")
    obs_db = os.path.join(tmp_dir, "live_commerce.db")
    mall_db = os.path.join(tmp_dir, "shopping_mall.db")

    monkeypatch.setattr(database, "DB_PATH", obs_db)
    database.init_db(reset=True, db_path=obs_db)
    database.ensure_default_studio_admin()
    admin_res = database.create_studio_user_by_admin(
        username="yt_delivery_admin",
        email="yt_delivery_admin@example.com",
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
    with live_commerce_server._pending_outbound_retry_lock:
        live_commerce_server._pending_outbound_retry_queue.clear()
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
        with live_commerce_server._pending_outbound_retry_lock:
            live_commerce_server._pending_outbound_retry_queue.clear()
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


def test_real_chrome_channel_fallback_and_automation_flag_removed():
    calls = []

    class FakeChromium:
        def __init__(self, fail_channels=()):
            self.fail_channels = set(fail_channels)

        def launch_persistent_context(self, **kwargs):
            ch = kwargs.get("channel")
            calls.append(kwargs)
            if ch in self.fail_channels:
                raise RuntimeError(f"{ch} not installed")
            return {"launched": ch or "chromium"}

    class FakePW:
        def __init__(self, fail_channels=()):
            self.chromium = FakeChromium(fail_channels=fail_channels)

    bridge = live_commerce_server.SimulcastAutomationBridge(tenant_slug="chrome-fallback-test")
    try:
        # 1) chrome 우선 기동, --enable-automation 제외 및 구형 Chrome/126 UA 미강제
        ctx, ch = bridge._launch_persistent_browser_context(FakePW(), bridge.profiles_root, False, ["--no-sandbox"])
        assert ch == "chrome"
        assert calls[-1]["channel"] == "chrome"
        assert "--enable-automation" in calls[-1]["ignore_default_args"]
        assert "user_agent" not in calls[-1]

        # 2) chrome 실패 → msedge 폴백
        calls.clear()
        ctx, ch = bridge._launch_persistent_browser_context(FakePW(fail_channels=("chrome",)), bridge.profiles_root, False, [])
        assert ch == "msedge"
        assert [c.get("channel") for c in calls] == ["chrome", "msedge"]

        # 3) chrome/msedge 모두 실패 → 내장 chromium 폴백
        calls.clear()
        ctx, ch = bridge._launch_persistent_browser_context(FakePW(fail_channels=("chrome", "msedge")), bridge.profiles_root, False, [])
        assert ch == "chromium"
        assert [c.get("channel") for c in calls] == ["chrome", "msedge", None]
        assert "--enable-automation" in calls[-1]["ignore_default_args"]
    finally:
        shutil.rmtree(bridge.profiles_root, ignore_errors=True)


def test_youtube_secure_cookies_and_modern_send_button_selectors():
    with open(os.path.join(ROOT_DIR, "simulcast_selectors.json"), "r", encoding="utf-8") as fp:
        sel = json.load(fp)
    yt = sel["youtube"]
    for ck in ("__Secure-3PAPISID", "__Secure-1PAPISID", "__Secure-3PSID", "__Secure-1PSID"):
        assert ck in yt["logged_in_cookie_names"], f"누락된 쿠키: {ck}"
    assert "#send-button yt-button-shape button" in yt["chat_send_btn_selectors"]
    assert "yt-live-chat-message-input-renderer #send-button button" in yt["chat_send_btn_selectors"]
    assert "yt-live-chat-text-input-field-renderer #input" in yt["chat_input_selectors"]

    class FakeContext:
        def __init__(self, cookies):
            self._cookies = cookies

        def cookies(self):
            return self._cookies

    class FakePage:
        url = "https://www.youtube.com/live_chat?v=TEST123&is_popout=1"

        def evaluate(self, script, arg=None):
            return False

    bridge = live_commerce_server.SimulcastAutomationBridge(tenant_slug="cookie-test")
    try:
        defaults = bridge._get_default_chat_selectors("youtube")
        assert "#send-button yt-button-shape button" in defaults["chat_send_btn_selectors"]
        assert bridge._check_page_login_state(
            FakeContext([{"name": "__Secure-3PAPISID", "value": "valid_token"}]),
            FakePage(),
            "youtube",
        ) is True
    finally:
        shutil.rmtree(bridge.profiles_root, ignore_errors=True)


def test_unconnected_admin_chat_auto_retries_on_bridge_sync_ready(isolated_app, monkeypatch):
    app, admin_user = isolated_app
    client = _auth_client(app, admin_user)
    monkeypatch.setattr(live_commerce_server, "_has_local_gui_display", lambda: False)
    live_commerce_server.youtube_chat_poller.video_id = "WOG-hLOzZW4"

    # 1) PC 에이전트가 미연결 상태로 bridge-sync
    r_sync1 = client.post(
        "/api/agent/bridge-sync?agent_bridge=1",
        json={
            "local_ip": "192.168.0.77",
            "pc_ip": "192.168.0.77",
            "agent_has_display": True,
            "outbound_channels": {
                "YOUTUBE": {"platform": "YOUTUBE", "connected": False, "state": "NOT_CONNECTED"},
            },
        },
        headers={"X-Local-Agent-Bridge": "1", "X-Test-Bridge-Sync": "1"},
    )
    assert r_sync1.status_code == 200
    assert r_sync1.get_json()["active_youtube_video_id"] == "WOG-hLOzZW4"

    # 2) 미연결 상태에서 관리자 채팅 전송 → NOT_CONNECTED + auto_retry_queued=True
    r_send = client.post(
        "/api/chat/send",
        json={"mode": "ADMIN", "platform": "YOUTUBE", "target_platforms": ["YOUTUBE"], "message": "특가 곧 마감됩니다!"},
        headers=_csrf_headers(),
    )
    assert r_send.status_code == 200
    sd = r_send.get_json()
    assert sd["outbound_status"]["YOUTUBE"]["status"] == "NOT_CONNECTED"
    assert sd["outbound_status"]["YOUTUBE"]["auto_retry_queued"] is True
    assert sd["auto_retry_queued"] is True
    assert sd["pending_retry_count"] == 1
    chat_id = sd["chat"].get("db_id") or sd["chat"]["id"]

    # 3) PC 에이전트가 로그인 완료(READY)로 전환 → 동일 bridge-sync 응답에 SEND_CHAT 자동 포함!
    r_sync2 = client.post(
        "/api/agent/bridge-sync?agent_bridge=1",
        json={
            "local_ip": "192.168.0.77",
            "pc_ip": "192.168.0.77",
            "agent_has_display": True,
            "outbound_channels": {
                "YOUTUBE": {"platform": "YOUTUBE", "connected": True, "state": "READY", "label": "연결됨"},
            },
        },
        headers={"X-Local-Agent-Bridge": "1", "X-Test-Bridge-Sync": "1"},
    )
    assert r_sync2.status_code == 200
    cmds = r_sync2.get_json()["outbound_commands"]
    matched = [c for c in cmds if c["action"] == "SEND_CHAT" and c["chat_id"] == chat_id]
    assert len(matched) == 1
    assert matched[0]["message"] == "특가 곧 마감됩니다!"
    assert matched[0]["video_id"] == "WOG-hLOzZW4"
    assert matched[0]["source"].endswith("_RETRY")
    assert live_commerce_server._get_pending_outbound_retry_count("YOUTUBE") == 0


def test_unconnected_admin_chat_auto_retries_on_oauth_callback(isolated_app, monkeypatch):
    app, admin_user = isolated_app
    client = _auth_client(app, admin_user)
    monkeypatch.setattr(live_commerce_server, "_has_local_gui_display", lambda: False)
    live_commerce_server.youtube_chat_poller.video_id = "OAUTH_VID_77"

    r_send = client.post(
        "/api/chat/send",
        json={"mode": "ADMIN", "platform": "YOUTUBE", "target_platforms": ["YOUTUBE"], "message": "OAuth 자동 재전송 테스트"},
        headers=_csrf_headers(),
    )
    assert r_send.status_code == 200
    sd = r_send.get_json()
    assert sd["auto_retry_queued"] is True
    chat_id = sd["chat"].get("db_id") or sd["chat"]["id"]

    sent_calls = []
    monkeypatch.setattr(live_commerce_server.youtube_oauth_client, "exchange_code", lambda code, redirect_uri: (True, "OK"))
    monkeypatch.setattr(live_commerce_server.youtube_oauth_client, "is_connected", lambda: True)
    monkeypatch.setattr(
        live_commerce_server.youtube_oauth_client,
        "send_live_chat_message",
        lambda vid, msg: (sent_calls.append((vid, msg)) or True, "YouTube API 전송 완료"),
    )

    state_tok = "oauth-test-state-123"
    with live_commerce_server._yt_oauth_states_lock:
        live_commerce_server._yt_oauth_pending_states[state_tok] = {
            "ts": 9999999999.0,
            "tenant_slug": "",
            "obs_db_path": str(database.DB_PATH),
            "redirect_uri": "http://localhost/api/youtube/oauth/callback",
        }

    r_cb = client.get(f"/api/youtube/oauth/callback?state={state_tok}&code=dummy_code")
    assert r_cb.status_code == 200
    html_body = r_cb.get_data(as_text=True)
    assert "자동 전송" in html_body
    assert "flushed:1" in html_body
    assert sent_calls == [("OAUTH_VID_77", "OAuth 자동 재전송 테스트")]

    recent = live_commerce_server.platform_tracker.get_recent_chats(20)
    target = next((c for c in recent if c.get("db_id") == chat_id or c.get("id") == chat_id), None)
    assert target is not None
    assert target["outbound_status"]["YOUTUBE"]["status"] == "SENT"


def test_manual_retry_endpoint(isolated_app, monkeypatch):
    app, admin_user = isolated_app
    client = _auth_client(app, admin_user)
    monkeypatch.setattr(live_commerce_server, "_has_local_gui_display", lambda: False)
    live_commerce_server.youtube_chat_poller.video_id = "RETRY_VID_99"

    r_send = client.post(
        "/api/chat/send",
        json={"mode": "ADMIN", "platform": "YOUTUBE", "target_platforms": ["YOUTUBE"], "message": "수동 재시도 메시지"},
        headers=_csrf_headers(),
    )
    assert r_send.status_code == 200
    chat_id = r_send.get_json()["chat"].get("db_id") or r_send.get_json()["chat"]["id"]

    # OAuth 연결 후 단건 수동 재시도
    monkeypatch.setattr(live_commerce_server.youtube_oauth_client, "is_connected", lambda: True)
    monkeypatch.setattr(
        live_commerce_server.youtube_oauth_client,
        "send_live_chat_message",
        lambda vid, msg: (True, "YouTube API 전송 완료"),
    )
    r_retry = client.post(
        "/api/chat/outbound/retry",
        json={"chat_id": chat_id, "platform": "YOUTUBE"},
        headers=_csrf_headers(),
    )
    assert r_retry.status_code == 200
    rd = r_retry.get_json()
    assert rd["retried"] is True
    assert rd["outbound_status"]["YOUTUBE"]["status"] == "SENT"


def test_studio_modal_markup_and_js_hooks():
    js_path = os.path.join(ROOT_DIR, "static", "js", "unified_studio_broadcast.js")
    node_bin = shutil.which("node")
    if node_bin:
        proc = subprocess.run([node_bin, "--check", js_path], capture_output=True, text=True)
        assert proc.returncode == 0, f"JS 문법 오류: {proc.stderr or proc.stdout}"

    with open(os.path.join(ROOT_DIR, "templates", "unified_studio.html"), "r", encoding="utf-8") as fp:
        html = fp.read()
    for marker in (
        'id="ytOutboundConnectModal"',
        'id="btnYtModalPcLogin"',
        'id="btnYtModalOAuth"',
        'id="btnYtModalPopout"',
        'id="chkYtModalSuppressAuto"',
        'id="ytModalConnStatusText"',
        'id="ytModalPendingCount"',
        'id="btnChatTargetConnectHint"',
        'id="dotChatTargetYoutube"',
        'id="ytOAuthAccordion"',
    ):
        assert marker in html, f"HTML 요소 누락: {marker}"

    with open(js_path, "r", encoding="utf-8") as fp:
        js = fp.read()
    for marker in (
        "유튜브 미전송 · 연결 필요",
        "openYoutubeOutboundConnectModal",
        "closeYoutubeOutboundConnectModal",
        "triggerYoutubePcChromeLoginFromModal",
        "triggerYoutubeOAuthFromModal",
        "retryOutboundChat",
        "toggleYtModalSuppressAuto",
        "YT_OAUTH_CONNECTED",
    ):
        assert marker in js, f"JS 핸들러/라벨 누락: {marker}"
