# -*- coding: utf-8 -*-
"""
유튜브 라이브 채팅 연동, 클라우드-로컬 에이전트 상태 병합,
오버레이 캔버스(상품 카드/특가 타이머/상단 자막) 렌더링 및 즉시 업로드 회귀 테스트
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

import database
import live_commerce_server
import security_core
import tenant_runtime


@pytest.fixture
def isolated_yt_env(monkeypatch):
    tmp_dir = tempfile.mkdtemp(prefix="yt_ov_sync_")
    obs_db = os.path.join(tmp_dir, "live_commerce.db")
    monkeypatch.setattr(database, "DB_PATH", obs_db)
    database.init_db(reset=True, db_path=obs_db)
    admin_res = database.create_studio_user_by_admin(
        username="yt_admin",
        email="yt_admin@example.com",
        password="AdminPassword123!",
        display_name="YT Admin",
        role="ADMIN",
        status="APPROVED",
    )
    tenant_runtime._tenant_token_epochs.clear()
    tenant_runtime._tenant_stream_stopped.clear()
    tenant_runtime._tenant_runtime_states.clear()
    security_core.rate_limiter._hits.clear()
    live_commerce_server.app.config["TESTING"] = True
    try:
        yield {"tmp_dir": tmp_dir, "admin_user": database.get_studio_user_by_id(admin_res["user_id"])}
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _read_text(rel_path):
    with open(os.path.join(ROOT_DIR, rel_path), "r", encoding="utf-8") as f:
        return f.read()


def test_local_agent_bridge_merges_youtube_status_and_syncs_cloud_chat():
    bridge_js = _read_text("static/js/local_agent_bridge.js")
    assert "pathStr.startsWith('/api/simulcast/rtmp/')" in bridge_js
    assert "async function fetchMergedYouTubeStatus(" in bridge_js
    assert "relPath.startsWith('/api/youtube/status')" in bridge_js
    assert "function buildLocalRtmpInit(" in bridge_js
    assert "function triggerCloudChatSyncForLocalRtmp(" in bridge_js
    assert "skip_chat_poller: true" in bridge_js
    assert "X-CSRF-Token" in bridge_js

    # Node.js VM으로 실제 병합 및 클라우드 채팅 자동 연결 로직 검증
    node_script = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

const calls = [];
const sandbox = {
    console,
    URL,
    Headers,
    Response: class Response {
        constructor(body, init) {
            this.body = body;
            this.status = (init && init.status) || 200;
            this.ok = this.status >= 200 && this.status < 300;
            this.headers = (init && init.headers) || {};
        }
        async json() { return JSON.parse(this.body); }
    },
    AbortController: class AbortController { constructor() { this.signal = {}; } abort() {} },
    setTimeout,
    clearTimeout,
    setInterval: () => 1,
    clearInterval: () => {},
    window: null,
    document: {
        querySelector: (sel) => sel === 'meta[name="csrf-token"]' ? { getAttribute: () => 'csrf-abc' } : null,
        getElementById: () => null,
        addEventListener: () => {},
        readyState: 'complete',
    },
    location: { hostname: 'cloud.example.com', origin: 'https://cloud.example.com', pathname: '/live-studio' },
    StudioCommon: {
        getCsrfToken: () => 'csrf-abc',
        getObsBaseUrl: () => '',
        escapeHtml: (s) => String(s || ''),
    },
    fetch: async (url, init) => {
        const u = String(url);
        calls.push({ url: u, init: init || {} });
        if (u.startsWith('http://127.0.0.1:5000/api/youtube/status')) {
            return {
                ok: true,
                status: 200,
                json: async () => ({
                    status: 'ok',
                    broadcast_active: true,
                    rtmp: { active: true, current_fps: 29.8, frames_sent: 120 },
                    tiktok_rtmp: { active: false },
                    instagram_rtmp: { active: false },
                    chat: { active: false, video_id: 'VID_LOCAL_1' },
                    video_diagnostics: { source: 'local' },
                    audio_diagnostics: { source: 'local' },
                }),
            };
        }
        if (u.startsWith('/api/youtube/status')) {
            return {
                ok: true,
                status: 200,
                json: async () => ({
                    status: 'ok',
                    broadcast_active: false,
                    rtmp: { active: false },
                    tiktok_rtmp: { active: false },
                    instagram_rtmp: { active: false },
                    chat: { active: true, video_id: '', collected_count: 5, status_text: '🟢 수신 중' },
                    simulcast_bridge: { current_step: 6 },
                    broadcast_reset_seq: 42,
                }),
            };
        }
        if (u.startsWith('http://127.0.0.1:5000/api/agent/health')) {
            return { ok: true, status: 200, json: async () => ({ ok: true, cam_token: 'cam-tok' }) };
        }
        return { ok: true, status: 200, json: async () => ({ status: 'ok' }) };
    },
};
sandbox.window = sandbox;
const code = fs.readFileSync('static/js/local_agent_bridge.js', 'utf8');
vm.runInNewContext(code, sandbox);

(async () => {
    sandbox.__ZERO_TRAFFIC_AGENT_BRIDGE__.connected = true;
    sandbox.__ZERO_TRAFFIC_AGENT_BRIDGE__.agentBaseUrl = 'http://127.0.0.1:5000';
    sandbox.__ZERO_TRAFFIC_AGENT_BRIDGE__.health = { cam_token: 'cam-tok' };

    const stRes = await sandbox.fetch('/api/youtube/status');
    const st = await stRes.json();
    assert.strictEqual(st.broadcast_active, true);
    assert.strictEqual(st.rtmp.active, true);
    assert.strictEqual(st.chat.active, true);
    assert.strictEqual(st.chat.collected_count, 5);
    assert.strictEqual(st.chat.video_id, 'VID_LOCAL_1');
    assert.strictEqual(st.video_diagnostics.source, 'local');
    assert.strictEqual(st.simulcast_bridge.current_step, 6);
    assert.strictEqual(st.broadcast_reset_seq, 42);

    calls.length = 0;
    await sandbox.fetch('/api/youtube/rtmp/start', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ stream_key: 'sk-test', channel_input: '@mychannel' }),
    });
    const localStart = calls.find(c => c.url.startsWith('http://127.0.0.1:5000/api/youtube/rtmp/start'));
    const cloudConnect = calls.find(c => c.url === '/api/youtube/chat/connect');
    const cloudConfig = calls.find(c => c.url === '/api/youtube/config');
    assert.ok(localStart, 'local RTMP start must be called');
    assert.strictEqual(JSON.parse(localStart.init.body).skip_chat_poller, true);
    assert.ok(cloudConnect, 'cloud chat connect must be called');
    assert.strictEqual(cloudConnect.init.headers['X-CSRF-Token'], 'csrf-abc');
    assert.strictEqual(JSON.parse(cloudConnect.init.body).channel_input, '@mychannel');
    assert.ok(cloudConfig, 'cloud config save must be called');

    calls.length = 0;
    await sandbox.fetch('/api/simulcast/rtmp/start', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ yt_stream_key: 'k', yt_channel_input: '@yt', tt_channel_input: '@tt', ig_channel_input: '@ig' }),
    });
    const simLocal = calls.find(c => c.url.startsWith('http://127.0.0.1:5000/api/simulcast/rtmp/start'));
    assert.ok(simLocal && JSON.parse(simLocal.init.body).skip_chat_poller === true);
    assert.ok(calls.find(c => c.url === '/api/youtube/chat/connect'));
    assert.ok(calls.find(c => c.url === '/api/tiktok/chat/connect'));
    assert.ok(calls.find(c => c.url === '/api/instagram/chat/connect'));

    calls.length = 0;
    await sandbox.fetch('/api/youtube/rtmp/stop', { method: 'POST' });
    assert.ok(calls.find(c => c.url === '/api/youtube/chat/disconnect'));

    // 로컬 에이전트가 401 반환 시 클라우드 서버로 자동 폴백(원래 body 유지, skip_chat_poller 미포함) 검증
    const origFetch = sandbox.fetch;
    const fbCalls = [];
    sandbox.__ZERO_TRAFFIC_AGENT_BRIDGE__.connected = true;
    // 임시로 401 응답하는 로컬 에이전트 VM 구성
    const sandbox2 = Object.assign({}, sandbox, {
        fetch: async (url, init) => {
            const u = String(url);
            fbCalls.push({ url: u, init: init || {} });
            if (u.startsWith('http://127.0.0.1:5000/api/simulcast/rtmp/start')) {
                return { ok: false, status: 401, json: async () => ({ status: 'error', code: 'AUTH_REQUIRED' }) };
            }
            return { ok: true, status: 200, json: async () => ({ status: 'ok', fallback: true }) };
        },
    });
    sandbox2.window = sandbox2;
    vm.runInNewContext(code, sandbox2);
    sandbox2.__ZERO_TRAFFIC_AGENT_BRIDGE__.connected = true;
    sandbox2.__ZERO_TRAFFIC_AGENT_BRIDGE__.agentBaseUrl = 'http://127.0.0.1:5000';
    const fbRes = await sandbox2.fetch('/api/simulcast/rtmp/start', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ yt_stream_key: 'k', yt_channel_input: '@yt' }),
    });
    assert.strictEqual(fbRes.ok, true);
    const fbLocal = fbCalls.find(c => c.url.startsWith('http://127.0.0.1:5000/api/simulcast/rtmp/start'));
    const fbCloud = fbCalls.find(c => c.url === '/api/simulcast/rtmp/start');
    assert.ok(fbLocal, 'should try local agent first');
    assert.ok(fbCloud, 'should fallback to cloud on 401');
    assert.strictEqual('skip_chat_poller' in JSON.parse(fbCloud.init.body), false, 'fallback body must not include skip_chat_poller');
    assert.ok(!fbCalls.find(c => c.url === '/api/youtube/chat/connect'), 'should not call cloud chat sync when local call failed');

    console.log('BRIDGE_OK');
})().catch(err => { console.error(err); process.exit(1); });
"""
    proc = subprocess.run(["node", "-e", node_script], cwd=ROOT_DIR, capture_output=True, text=True, timeout=15)
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    assert "BRIDGE_OK" in proc.stdout


def test_obs_overlay_exposes_window_last_overlay_data_and_updates_layout():
    html = _read_text("templates/obs_overlay.html")
    assert "window.lastOverlayData = null;" in html
    assert "window.lastOverlayData = data;" in html
    assert html.count("updateTopWidgetsLayout();") >= 6


def test_unified_studio_obs_canvas_overlays_and_toggle_controls():
    obs_js = _read_text("static/js/unified_studio_obs.js")
    assert "function isAnyDirectRtmpActive()" in obs_js
    assert "let ytPendingOverlayResync = false;" in obs_js
    assert "async function captureAndSendCompositeFrame(forceOverlayUpload = false)" in obs_js
    # 엄격한 토글 기반 표시 (기존 !== false 제거)
    assert "const showTicker = Boolean(document.getElementById('toggleTicker')?.checked);" in obs_js
    assert "const showTimer = Boolean(document.getElementById('toggleTimerShow')?.checked);" in obs_js
    assert "const showPinned = Boolean(document.getElementById('togglePinnedShow')?.checked);" in obs_js
    assert "document.getElementById('toggleTicker')?.checked !== false" not in obs_js
    # 고정 상품 카드 및 타이머 캔버스 렌더링 + 재전송 큐
    assert "let activePinnedProduct =" in obs_js
    assert "ytPinnedImgCache" in obs_js
    assert "shouldUploadOverlay = forceOverlayUpload || ytPendingOverlayResync || overlayChanged || needKeepalive" in obs_js
    assert "STUDIO_OVERLAY_CLIENT_ID" in obs_js
    assert "X-Overlay-Rev" in obs_js
    assert "ytLastUploadedOverlayDigest" in obs_js
    assert "data.overlay_visibility" in obs_js
    assert "captureAndSendCompositeFrame(true)" in obs_js
    # unified_studio.html 채널 자동 저장 및 캐시 버스팅
    st_html = _read_text("templates/unified_studio.html")
    assert 'id="ytChannelInput"' in st_html and 'onchange="saveYouTubeDirectConfig()"' in st_html
    assert 'id="ttChannelInput"' in st_html and 'onchange="saveTikTokDirectConfig()"' in st_html
    assert "local_agent_bridge.js?v=20261230j" in st_html
    assert "unified_studio_obs.js?v=20261230j" in st_html


def test_server_skip_chat_poller_bridge_channels_and_compositor_guard(isolated_yt_env, monkeypatch):
    admin_user = isolated_yt_env["admin_user"]
    assert admin_user is not None
    client = live_commerce_server.app.test_client()
    csrf = "csrf-yt-test"
    with client.session_transaction() as sess:
        sess["studio_user_id"] = admin_user["id"]
        sess["studio_role"] = "ADMIN"
        sess["studio_username"] = "admin"
        sess["_csrf_token"] = csrf

    connected_calls = []
    orig_yt_connect = live_commerce_server.YouTubeDirectChatPoller.connect
    monkeypatch.setattr(live_commerce_server.YouTubeDirectStreamer, "start", lambda self, **kw: {"ok": True, "message": "started"})
    monkeypatch.setattr(live_commerce_server, "_trigger_youtube_background_onair", lambda: None)
    monkeypatch.setattr(live_commerce_server.YouTubeDirectChatPoller, "connect", lambda self, ch, **kw: connected_calls.append(ch))
    orig_poller = live_commerce_server.youtube_chat_poller._resolve() if hasattr(live_commerce_server.youtube_chat_poller, "_resolve") else None
    if orig_poller is not None:
        monkeypatch.setattr(orig_poller, "active", False)
    else:
        live_commerce_server.youtube_chat_poller.active = False

    # 1) skip_chat_poller=True 일 때 로컬 에이전트에서 중복 채팅 폴러를 켜지 않음
    rv1 = client.post(
        "/api/youtube/rtmp/start",
        data=json.dumps({
            "stream_key": "sk-1234",
            "channel_input": "@testch",
            "skip_chat_poller": True,
        }),
        content_type="application/json",
        headers={"X-CSRF-Token": csrf},
    )
    assert rv1.status_code == 200
    assert connected_calls == []

    # 2) skip_chat_poller 생략 시 기존처럼 자동 연결
    rv2 = client.post(
        "/api/youtube/rtmp/start",
        data=json.dumps({
            "stream_key": "sk-1234",
            "channel_input": "@testch",
        }),
        content_type="application/json",
        headers={"X-CSRF-Token": csrf},
    )
    assert rv2.status_code == 200
    assert connected_calls == ["@testch"]

    # 3) api_simulcast_bridge_start 에서 채널 입력값 DB 저장
    monkeypatch.setattr(
        live_commerce_server.SimulcastAutomationBridge,
        "start_oneclick_simulcast",
        lambda self, **kw: {"ok": True, "message": "ok", "state": {}},
    )
    rv3 = client.post(
        "/api/simulcast/bridge/start",
        data=json.dumps({
            "title": "테스트 방송",
            "yt_channel_input": "@bridge_yt",
            "tt_channel_input": "@bridge_tt",
            "ig_channel_input": "@bridge_ig",
        }),
        content_type="application/json",
        headers={"X-CSRF-Token": csrf},
    )
    assert rv3.status_code == 200
    assert database.get_overlay_state("youtube_channel_input", "") == "@bridge_yt"
    assert database.get_overlay_state("tiktok_channel_input", "") == "@bridge_tt"
    assert database.get_overlay_state("instagram_channel_input", "") == "@bridge_ig"

    # 4) YouTubeDirectStreamer.build_server_composite_frame: 카메라 없이 최근 2.5초 내 PC 합성 프레임 보호
    from PIL import Image
    monkeypatch.setattr(live_commerce_server, "latest_camera_frame", None)
    monkeypatch.setitem(live_commerce_server.camera_channels[1], "frame", None)
    monkeypatch.setitem(live_commerce_server.camera_channels[2], "frame", None)
    streamer = live_commerce_server.YouTubeDirectStreamer()
    sentinel = b"\xff\xd8\xff\xe0FAKE_PC_COMP"
    with streamer.lock:
        streamer.latest_composite_frame = sentinel
        streamer.latest_composite_ts = time.time()
        streamer.latest_overlay_rgba = Image.new("RGBA", (720, 1280), (0, 0, 0, 0))
    assert streamer.build_server_composite_frame() == sentinel

    # 5) 로컬 에이전트 브릿지 요청(127.0.0.1 + X-Local-Agent-Bridge: 1)으로 /api/simulcast/rtmp/start 호출 시 401이 아닌 200 반환
    rv_bridge_sim = client.post(
        "/api/simulcast/rtmp/start?agent_bridge=1",
        data=json.dumps({"yt_stream_key": "sk-bridge", "skip_chat_poller": True}),
        content_type="application/json",
        headers={"X-Local-Agent-Bridge": "1"},
        environ_base={"REMOTE_ADDR": "127.0.0.1"},
    )
    assert rv_bridge_sim.status_code == 200, rv_bridge_sim.get_data(as_text=True)

    # 6) 비로그인 상태에서도 127.0.0.1 + X-Local-Agent-Bridge: 1로 /api/simulcast/rtmp/start 허용 검증
    anon_client = live_commerce_server.app.test_client()
    rv_bridge_anon = anon_client.post(
        "/api/simulcast/rtmp/start?agent_bridge=1",
        data=json.dumps({"yt_stream_key": "sk-bridge-anon", "skip_chat_poller": True}),
        content_type="application/json",
        headers={"X-Local-Agent-Bridge": "1"},
        environ_base={"REMOTE_ADDR": "127.0.0.1"},
    )
    assert rv_bridge_anon.status_code == 200, rv_bridge_anon.get_data(as_text=True)

    # 7) YouTubeDirectChatPoller.connect(vid, persist_channel_input=False) 시 DB youtube_channel_input 보호 검증
    database.set_overlay_state("youtube_channel_input", "@original_channel")
    p = live_commerce_server.YouTubeDirectChatPoller()
    monkeypatch.setattr(p, "_spawn_worker", lambda target, args=(): None)
    orig_yt_connect(p, "dQw4w9WgXcQ", persist_channel_input=False)
    assert database.get_overlay_state("youtube_channel_input", "") == "@original_channel"

    # 8) 다중 기기 / 구버전 탭 오버레이 깜빡임 차단 테스트
    import io as _io
    from PIL import Image as _Image
    def _png(color):
        buf = _io.BytesIO()
        _Image.new("RGBA", (16, 16), color).save(buf, format="PNG")
        return buf.getvalue()
    png_red = _png((255, 0, 0, 255))
    png_empty = _png((0, 0, 0, 0))
    png_blue = _png((0, 0, 255, 255))

    rv_set_a = client.post(
        "/api/overlay/settings",
        data=json.dumps({"show_pinned": True}),
        content_type="application/json",
        headers={"X-CSRF-Token": csrf, "X-Studio-Client-Id": "clientA"},
    )
    assert rv_set_a.status_code == 200
    rev_a = rv_set_a.get_json()["overlay_rev"]
    assert rev_a >= 1

    rv_ov_a = client.post(
        "/api/youtube/rtmp/overlay",
        data=png_red,
        content_type="image/png",
        headers={"X-CSRF-Token": csrf, "X-Studio-Client-Id": "clientA", "X-Overlay-Rev": str(rev_a), "X-Overlay-Force": "1"},
    )
    assert rv_ov_a.status_code == 200 and rv_ov_a.get_json()["status"] == "ok"

    # 구버전 탭(헤더 없음) 덮어쓰기 차단
    rv_legacy = client.post(
        "/api/youtube/rtmp/overlay",
        data=png_empty,
        content_type="image/png",
        headers={"X-CSRF-Token": csrf},
    )
    assert rv_legacy.status_code == 200
    assert rv_legacy.get_json()["status"] == "ignored"
    assert rv_legacy.get_json()["reason"] == "legacy_client_ignored"

    # 구 리비전 탭 덮어쓰기 차단
    rv_stale = client.post(
        "/api/youtube/rtmp/overlay",
        data=png_empty,
        content_type="image/png",
        headers={"X-CSRF-Token": csrf, "X-Studio-Client-Id": "clientB", "X-Overlay-Rev": str(rev_a - 1)},
    )
    assert rv_stale.status_code == 200
    assert rv_stale.get_json()["status"] == "ignored"
    assert rv_stale.get_json()["reason"] == "stale_rev_ignored"

    # 비-오너 탭 주기 덮어쓰기 차단
    rv_non_owner = client.post(
        "/api/youtube/rtmp/overlay",
        data=png_empty,
        content_type="image/png",
        headers={"X-CSRF-Token": csrf, "X-Studio-Client-Id": "clientB", "X-Overlay-Rev": str(rev_a)},
    )
    assert rv_non_owner.status_code == 200
    assert rv_non_owner.get_json()["status"] == "ignored"
    assert rv_non_owner.get_json()["reason"] == "non_owner_ignored"

    # clientB가 직접 설정 변경 시 오너권 인계 & 새 리비전 업로드 허용
    rv_set_b = client.post(
        "/api/overlay/settings",
        data=json.dumps({"show_ticker": True}),
        content_type="application/json",
        headers={"X-CSRF-Token": csrf, "X-Studio-Client-Id": "clientB"},
    )
    assert rv_set_b.status_code == 200
    rev_b = rv_set_b.get_json()["overlay_rev"]
    assert rev_b > rev_a
    rv_ov_b = client.post(
        "/api/youtube/rtmp/overlay",
        data=png_blue,
        content_type="image/png",
        headers={"X-CSRF-Token": csrf, "X-Studio-Client-Id": "clientB", "X-Overlay-Rev": str(rev_b), "X-Overlay-Force": "1"},
    )
    assert rv_ov_b.status_code == 200 and rv_ov_b.get_json()["status"] == "ok"

    # 9) 서버 소스 레벨 확인: 동적 INNERTUBE_CLIENT_VERSION, self.video_id 참조, youtube DOM 수집 분기
    srv_src = _read_text("live_commerce_server.py")
    assert 'known_vid = (self.video_id or "").strip()' in srv_src
    assert 'INNERTUBE_CLIENT_VERSION' in srv_src
    assert 'elif platform == "youtube":' in srv_src
    assert 'yt-live-chat-text-message-renderer' in srv_src
    assert 'persist_channel_input=False' in srv_src
