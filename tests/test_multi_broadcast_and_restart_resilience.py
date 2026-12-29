# -*- coding: utf-8 -*-
"""
다중 방송(100개+ 슬롯) 격리, 방송 종료 후 즉시 재시작 안정성,
포트 충돌 자동 회피 및 /api/agent/health 신원 검증 테스트
"""

import http.server
import os
import shutil
import socketserver
import subprocess
import sys
import tempfile
import threading
import time

import pytest
from PIL import Image

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

import database
import live_commerce_server
import tenant_runtime


def _read_text(rel_path):
    with open(os.path.join(ROOT_DIR, rel_path), "r", encoding="utf-8") as f:
        return f.read()


def test_100_concurrent_broadcast_slots_are_strictly_isolated(monkeypatch):
    tmp_dir = tempfile.mkdtemp(prefix="multi_slot_100_")
    obs_db = os.path.join(tmp_dir, "live_commerce.db")
    monkeypatch.setattr(database, "DB_PATH", obs_db)
    database.init_db(reset=True, db_path=obs_db)
    tenant_runtime._tenant_runtime_states.clear()

    try:
        assert tenant_runtime.MAX_CONCURRENT_BROADCAST_SLOTS >= 100

        states = {}
        streamers = {}
        pollers = {}
        bridges = {}
        for i in range(1, 101):
            slug = f"slot-{i:03d}"
            with live_commerce_server._bind_tenant_runtime_context(slug, obs_db):
                st = tenant_runtime.get_tenant_runtime_state(slug)
                states[slug] = st
                streamers[slug] = live_commerce_server._resolve_tenant_youtube_streamer(slug)
                pollers[slug] = live_commerce_server.youtube_chat_poller._target()
                bridges[slug] = live_commerce_server.simulcast_automation_bridge._target()

        # 모든 100개 슬롯이 완전히 독립된 인스턴스여야 함
        assert len({id(v) for v in states.values()}) == 100
        assert len({id(v) for v in streamers.values()}) == 100
        assert len({id(v) for v in pollers.values()}) == 100
        assert len({id(v) for v in bridges.values()}) == 100

        # slot-001 상태 변경이 slot-002 ~ slot-100에 전혀 전파되지 않음 검증
        ov1 = Image.new("RGBA", (16, 16), (255, 0, 0, 255))
        with streamers["slot-001"].lock:
            streamers["slot-001"].latest_overlay_rgba = ov1
        states["slot-001"]["camera_channels"][1]["seq"] = 777
        with pollers["slot-001"].lock:
            pollers["slot-001"].video_id = "VID_ONLY_001"

        for i in range(2, 101):
            slug = f"slot-{i:03d}"
            assert streamers[slug].latest_overlay_rgba is None
            assert states[slug]["camera_channels"][1]["seq"] == 0
            assert pollers[slug].video_id == ""

        # OBS 자막 파일 경로도 슬롯별로 분리됨 검증
        with live_commerce_server._bind_tenant_runtime_context("slot-001", obs_db):
            f1 = live_commerce_server._resolve_obs_text_file()
        with live_commerce_server._bind_tenant_runtime_context("slot-002", obs_db):
            f2 = live_commerce_server._resolve_obs_text_file()
        assert f1 != f2
        assert "slot-001" in f1 and "slot-002" in f2

        # 슬롯 요약 정보 확인
        summary = tenant_runtime.get_active_broadcast_slots_summary()
        assert summary["registered_slots"] >= 100
        assert summary["max_slots"] >= 100
    finally:
        tenant_runtime._tenant_runtime_states.clear()
        shutil.rmtree(tmp_dir, ignore_errors=True)


def test_broadcast_stop_and_immediate_restart_5_cycles(monkeypatch):
    tmp_dir = tempfile.mkdtemp(prefix="restart_5x_")
    obs_db = os.path.join(tmp_dir, "live_commerce.db")
    monkeypatch.setattr(database, "DB_PATH", obs_db)
    database.init_db(reset=True, db_path=obs_db)
    tenant_runtime._tenant_runtime_states.clear()

    try:
        streamer = live_commerce_server.YouTubeDirectStreamer(tenant_slug="cycle-test", obs_db_path=obs_db)
        poller = live_commerce_server.YouTubeDirectChatPoller(tenant_slug="cycle-test", obs_db_path=obs_db)
        bridge = live_commerce_server.SimulcastAutomationBridge(tenant_slug="cycle-test", obs_db_path=obs_db)
        monkeypatch.setattr(bridge, "ensure_platform_worker", lambda platform, visible_window=True, headless=None: None)

        for cycle in range(1, 6):
            # 가짜 활성 상태 세팅
            with streamer.lock:
                streamer.active = True
                streamer._user_requested_active = True
                streamer._latest_server_built_frame = b"frame_cycle_" + str(cycle).encode()
                streamer.latest_composite_frame = b"comp_cycle_" + str(cycle).encode()
                streamer._last_comp_cam_seq = cycle * 10
                streamer._last_comp_ov_ts = float(cycle)
                streamer.last_error = f"err_{cycle}"

            with poller.lock:
                poller.active = True
                poller.video_id = f"OLD_VID_{cycle}"
                poller._initialized_video_id = f"OLD_VID_{cycle}"

            # 1) 방송 종료
            streamer.stop(user_initiated=True)
            poller.disconnect()
            bridge.stop_all(close_browsers=False)

            assert streamer.active is False
            assert streamer._latest_server_built_frame is None
            assert streamer.latest_composite_frame is None
            assert streamer._last_comp_cam_seq == -1
            assert streamer._last_comp_ov_ts == -1.0
            assert streamer.last_error == ""
            assert poller.video_id == ""
            assert poller._initialized_video_id == ""
            assert bridge._stop_requested is True

            # 2) 즉시 다음 방송 시작 시 _stop_requested 자동 해제 확인
            bridge.enqueue_platform_cmd("youtube", "YT_CHECK_AND_GO_LIVE", {"timeout": 10.0})
            assert bridge._stop_requested is False
    finally:
        tenant_runtime._tenant_runtime_states.clear()
        shutil.rmtree(tmp_dir, ignore_errors=True)


def test_port_conflict_detection_and_fallback_port_selection():
    class _NotFoundHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(404)
            self.end_headers()
            self.wfile.write(b"not live bridge")

        def log_message(self, format, *args):
            pass

    srv = socketserver.TCPServer(("127.0.0.1", 0), _NotFoundHandler)
    busy_port = srv.server_address[1]
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        assert live_commerce_server.is_live_bridge_agent_running(busy_port) is False
        cand_http, cand_https, already_running = live_commerce_server.resolve_available_server_ports(
            preferred_http=busy_port,
            preferred_https=5443,
            fallback_http_range=range(5160, 5169),
            fallback_https_base=5553,
        )
        assert already_running is False
        assert cand_http != busy_port
        assert 5160 <= cand_http <= 5168
        assert 5553 <= cand_https <= 5561
    finally:
        srv.shutdown()
        srv.server_close()


def test_agent_health_identity_and_cors_slot_header():
    client = live_commerce_server.app.test_client()
    rv = client.get("/api/agent/health", environ_base={"REMOTE_ADDR": "127.0.0.1"})
    assert rv.status_code == 200
    data = rv.get_json()
    assert data["status"] == "ok"
    assert data["service"] == "live_bridge_agent"
    assert "slots_summary" in data
    assert data["slots_summary"]["max_slots"] >= 100

    allow_headers = rv.headers.get("Access-Control-Allow-Headers", "")
    assert "X-Broadcast-Slot" in allow_headers


def test_local_agent_bridge_discovers_fallback_port_and_forwards_slot_via_node():
    node_script = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

const calls = [];
const sandbox = {
    console,
    URL,
    URLSearchParams,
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
        querySelector: () => null,
        getElementById: () => null,
        addEventListener: () => {},
        readyState: 'complete',
    },
    location: {
        protocol: 'https:',
        hostname: 'cloud.example.com',
        origin: 'https://cloud.example.com',
        pathname: '/shop42/obs/live-studio',
        search: '',
    },
    __OBS_TENANT_SLUG__: 'shop42',
    __OBS_BASE_URL__: '/shop42/obs',
    StudioCommon: {
        getCsrfToken: () => 'csrf-xyz',
        getObsBaseUrl: () => '/shop42/obs',
        escapeHtml: (s) => String(s || ''),
    },
    fetch: async (url, init) => {
        const u = String(url);
        calls.push({ url: u, init: init || {} });
        if (u.startsWith('http://127.0.0.1:5000/api/agent/health')) {
            return { ok: false, status: 404, json: async () => ({ error: 'roofai' }) };
        }
        if (u.startsWith('http://127.0.0.1:5150/api/agent/health')) {
            return {
                ok: true,
                status: 200,
                json: async () => ({
                    status: 'ok',
                    service: 'live_bridge_agent',
                    local_ip: '192.168.0.10',
                    cam_token: 'tok42',
                }),
            };
        }
        return { ok: true, status: 200, json: async () => ({ status: 'ok' }) };
    },
};
sandbox.window = sandbox;
const code = fs.readFileSync('static/js/local_agent_bridge.js', 'utf8');
vm.runInNewContext(code, sandbox);

(async () => {
    await sandbox.checkLocalAgentHealthNow();
    assert.strictEqual(sandbox.__ZERO_TRAFFIC_AGENT_BRIDGE__.connected, true, 'must connect to fallback port 5150');
    assert.strictEqual(sandbox.__ZERO_TRAFFIC_AGENT_BRIDGE__.agentBaseUrl, 'http://127.0.0.1:5150');

    calls.length = 0;
    await sandbox.fetch('/shop42/obs/api/youtube/rtmp/start', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ stream_key: 'sk-42' }),
    });
    const localCall = calls.find(c => c.url.startsWith('http://127.0.0.1:5150/api/youtube/rtmp/start'));
    assert.ok(localCall, 'must route to fallback port 5150');
    assert.ok(localCall.url.includes('slot=shop42'), 'must include slot=shop42 query');
    assert.strictEqual(localCall.init.headers.get('X-Broadcast-Slot'), 'shop42');
    console.log('MULTI_OK');
})().catch(err => { console.error(err); process.exit(1); });
"""
    proc = subprocess.run(["node", "-e", node_script], cwd=ROOT_DIR, capture_output=True, text=True, timeout=15)
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    assert "MULTI_OK" in proc.stdout
