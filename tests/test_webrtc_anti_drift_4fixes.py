# -*- coding: utf-8 -*-
"""
4가지 WebRTC 지연 누적(drift) 방지 및 정밀 구간별 계측 검증:
1. 서버 audio_upload_needed 게이팅 (대기 중 불필요한 768 kbps TCP PCM 업로드 자동 중단)
2. webrtc_motion_helper.js v11: 송신 encode_time_ms / packet_send_delay_ms / audio_upload_active & 프로필별 SDP 비트레이트
3. OBS 스튜디오: 전체 <video> 싱크 분리/재연결 플러시, 접기 상태 #cam1MultiviewVideo 분리, rVFC metadata & inbound-rtp 계측
4. 데스크톱 OBS 뷰포트(1280×653, 1440×740, 1536×740) 오버플로우 0px 검증
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
MALL_DIR = ROOT / "shopping_mall"
if str(MALL_DIR) not in sys.path:
    sys.path.insert(0, str(MALL_DIR))

import database
import live_commerce_server as lcs
import mall_database
import security_core
import tenant_provisioning
import tenant_runtime


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def _extract_csrf(html: str) -> str:
    m = re.search(r'name=["\']csrf[_-]token["\'][^>]*?(?:value|content)=["\']([^"\']+)["\']', html, re.I)
    if not m:
        m = re.search(r'(?:value|content)=["\']([^"\']+)["\'][^>]*?name=["\']csrf[_-]token["\']', html, re.I)
    return m.group(1) if m else ""


@pytest.fixture
def isolated_studio(monkeypatch):
    tmp_dir = tempfile.mkdtemp(prefix="webrtc_antidrift_")
    obs_db = os.path.join(tmp_dir, "live_commerce.db")
    mall_db = os.path.join(tmp_dir, "shopping_mall.db")

    monkeypatch.setattr(database, "DB_PATH", obs_db)
    database.init_db(reset=True, db_path=obs_db)
    database.ensure_default_studio_admin()
    admin_res = database.create_studio_user_by_admin(
        username="ad4_admin",
        email="ad4_admin@example.com",
        password="AdminPassword123!",
        display_name="지연방지검증",
        role="ADMIN",
        status="APPROVED",
    )
    assert admin_res.get("ok"), admin_res

    monkeypatch.setattr(mall_database, "MALL_DB_PATH", mall_db)
    mall_database.init_mall_db(db_path=mall_db, create_default_admin=True)
    monkeypatch.setattr(tenant_provisioning, "PROJECT_ROOT", tmp_dir)

    tenant_runtime._tenant_token_epochs.clear()
    tenant_runtime._tenant_stream_stopped.clear()
    tenant_runtime._tenant_runtime_states.clear()
    lcs._cached_tenant_cam_tokens.clear()
    lcs._cached_tenant_ov_tokens.clear()
    security_core.rate_limiter._hits.clear()
    lcs.app.config["TESTING"] = True

    try:
        yield lcs.app
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _login_client(client):
    lp = client.get("/auth/login")
    csrf = _extract_csrf(lp.get_data(as_text=True))
    hdrs = {"X-CSRF-Token": csrf} if csrf else {}
    data = {"login_id": "ad4_admin", "password": "AdminPassword123!"}
    if csrf:
        data["csrf_token"] = csrf
    resp = client.post("/auth/login", data=data, headers=hdrs, follow_redirects=False)
    assert resp.status_code in (302, 200)
    st = client.get("/live-studio")
    return _extract_csrf(st.get_data(as_text=True)) or csrf


def test_webrtc_helper_v11_sdp_profiles_and_outbound_latency_deltas():
    js_path = str(ROOT / "static/js/webrtc_motion_helper.js")
    script = r"""
const fs = require('fs');
const vm = require('vm');
const code = fs.readFileSync(process.argv[1], 'utf8');
const sandbox = { window: {}, console, Date, Math, Promise, Array, Object, Number, String, Boolean, Set, RegExp };
sandbox.global = sandbox;
vm.runInNewContext(code, sandbox);
const h = sandbox.window.LiveBridgeWebRtcHelper;
if (!h) throw new Error('missing LiveBridgeWebRtcHelper');

const rawSdp = [
  'v=0',
  'm=video 9 UDP/TLS/RTP/SAVPF 96 102',
  'a=rtpmap:96 VP8/90000',
  'a=fmtp:96 max-fs=12288',
  'a=rtpmap:102 H264/90000',
  'a=fmtp:102 level-asymmetry-allowed=1;packetization-mode=1'
].join('\r\n');

const ull = h.boostH264BitrateInSdp(rawSdp, { videoProfile: 'ultra_low_latency' });
const p480 = h.boostH264BitrateInSdp(rawSdp, { videoProfile: 'fps30_480p' });
const p540 = h.boostH264BitrateInSdp(rawSdp, { videoProfile: 'fps30_540p' });
const hd = h.boostH264BitrateInSdp(rawSdp, { videoProfile: 'hd720', highRes: false });
const hr = h.boostH264BitrateInSdp(rawSdp, { highRes: true });

(async () => {
  let step = 0;
  const fakePc = {
    connectionState: 'connected',
    iceConnectionState: 'connected',
    async getStats() {
      step += 1;
      const entries = new Map();
      if (step === 1) {
        entries.set('out', {
          type: 'outbound-rtp',
          kind: 'video',
          bytesSent: 100000,
          framesEncoded: 100,
          totalEncodeTime: 1.0,
          totalPacketSendDelay: 0.5,
          packetsSent: 100
        });
      } else {
        entries.set('out', {
          type: 'outbound-rtp',
          kind: 'video',
          bytesSent: 250000,
          framesEncoded: 130,
          totalEncodeTime: 1.45,
          totalPacketSendDelay: 0.86,
          packetsSent: 130
        });
      }
      return entries;
    }
  };
  const prev = {};
  const first = await h.collectOutboundTelemetry([fakePc], null, prev, { audio_upload_active: false });
  await new Promise((r) => setTimeout(r, 150));
  const second = await h.collectOutboundTelemetry([fakePc], null, prev, { audio_upload_active: true });
  console.log(JSON.stringify({ ull, p480, p540, hd, hr, first, second }));
})().catch((e) => { console.error(e); process.exit(1); });
"""
    proc = subprocess.run(["node", "-e", script, js_path], capture_output=True, text=True, timeout=15)
    assert proc.returncode == 0, proc.stderr or proc.stdout
    res = json.loads(proc.stdout.strip())

    assert "x-google-min-bitrate=150;x-google-start-bitrate=650;x-google-max-bitrate=1200" in res["ull"]
    assert "x-google-min-bitrate=200;x-google-start-bitrate=800;x-google-max-bitrate=1350" in res["p480"]
    assert "x-google-min-bitrate=250;x-google-start-bitrate=950;x-google-max-bitrate=1650" in res["p540"]
    assert "x-google-min-bitrate=300;x-google-start-bitrate=1200;x-google-max-bitrate=3500" in res["hd"]
    assert "x-google-min-bitrate=400;x-google-start-bitrate=1800;x-google-max-bitrate=4500" in res["hr"]

    assert res["first"]["helper_version"] == "v12"
    assert res["first"]["audio_upload_active"] is False
    assert res["first"]["encode_time_ms"] is None
    assert res["first"]["packet_send_delay_ms"] is None

    assert res["second"]["helper_version"] == "v12"
    assert res["second"]["audio_upload_active"] is True
    assert res["second"]["encode_time_ms"] == pytest.approx(15.0, abs=0.2)
    assert res["second"]["packet_send_delay_ms"] == pytest.approx(12.0, abs=0.2)


def test_server_audio_upload_needed_and_extended_telemetry(isolated_studio):
    yt = lcs.youtube_direct_streamer
    orig_yt_active = getattr(yt, "active", False)
    orig_yt_req = getattr(yt, "_user_requested_active", False)
    orig_pull_ts = getattr(yt, "_last_monitor_audio_pull_ts", 0.0)
    tt = getattr(lcs, "tiktok_direct_streamer", None)
    ig = getattr(lcs, "instagram_direct_streamer", None)
    orig_tt = (getattr(tt, "active", False), getattr(tt, "_user_requested_active", False)) if tt else None
    orig_ig = (getattr(ig, "active", False), getattr(ig, "_user_requested_active", False)) if ig else None

    try:
        yt.active = False
        yt._user_requested_active = False
        yt._last_monitor_audio_pull_ts = 0.0
        if tt:
            tt.active = False
            tt._user_requested_active = False
        if ig:
            ig.active = False
            ig._user_requested_active = False

        assert lcs.is_mobile_audio_upload_needed() is False

        client = isolated_studio.test_client()
        csrf = _login_client(client)
        hdrs = {"X-CSRF-Token": csrf} if csrf else {}

        # Idle GET sender-telemetry returns audio_upload_needed=False
        resp_idle = client.get("/api/camera/sender-telemetry?cam=1")
        assert resp_idle.status_code == 200
        assert resp_idle.get_json()["audio_upload_needed"] is False

        # POST saves extended latency fields and echoes audio_upload_needed
        resp_post = client.post(
            "/api/camera/sender-telemetry?cam=1",
            headers=hdrs,
            json={
                "cam": 1,
                "client_page": "host_mobile",
                "helper_version": "v11",
                "encode_time_ms": 18.4,
                "packet_send_delay_ms": 22.7,
                "audio_upload_active": False,
                "webrtc_peers": 1,
                "transport": "P2P",
            },
        )
        assert resp_post.status_code == 200
        d_post = resp_post.get_json()
        assert d_post["audio_upload_needed"] is False
        assert d_post["telemetry"]["encode_time_ms"] == 18.4
        assert d_post["telemetry"]["packet_send_delay_ms"] == 22.7
        assert d_post["telemetry"]["audio_upload_active"] is False

        # Pulling monitor audio with v=2 marks audio_upload_needed=True
        pull_resp = client.get("/api/camera/audio/pull?v=2&after_seq=0")
        assert pull_resp.status_code == 200
        assert lcs.is_mobile_audio_upload_needed() is True

        resp_after_pull = client.get("/api/camera/sender-telemetry?cam=1")
        assert resp_after_pull.status_code == 200
        assert resp_after_pull.get_json()["audio_upload_needed"] is True

        # Expired pull (>6s) returns False again unless streamer is active
        yt._last_monitor_audio_pull_ts = time.time() - 10.0
        assert lcs.is_mobile_audio_upload_needed() is False

        # Active RTMP streamer requires audio upload
        yt.active = True
        assert lcs.is_mobile_audio_upload_needed() is True
    finally:
        yt.active = orig_yt_active
        yt._user_requested_active = orig_yt_req
        yt._last_monitor_audio_pull_ts = orig_pull_ts
        if tt and orig_tt is not None:
            tt.active, tt._user_requested_active = orig_tt
        if ig and orig_ig is not None:
            ig.active, ig._user_requested_active = orig_ig


def test_mobile_and_obs_static_anti_drift_contracts():
    hm = _read("templates/host_mobile.html")
    mc = _read("templates/mobile_cam.html")
    rc = _read("templates/remote_cam.html")
    ov = _read("templates/obs_overlay.html")
    pr = _read("templates/host_prompter.html")
    st_html = _read("templates/unified_studio.html")
    st_js = _read("static/js/unified_studio_obs.js")

    for html in (hm, mc, rc, ov, st_html):
        assert "webrtc_motion_helper.js?v=12" in html
    # host_prompter must remain untouched at ?v=1
    assert "webrtc_motion_helper.js?v=1" in pr
    assert "webrtc_motion_helper.js?v=12" not in pr

    assert "isHostAudioUploadPaused" in hm
    assert "videoProfile: hostVideoProfile" in hm
    assert "audio_upload_active" in hm
    assert "audio_upload_needed" in hm

    assert "isMobileAudioUploadPaused" in mc
    assert "videoProfile: mobileVideoProfile" in mc
    assert "audio_upload_active" in mc
    assert "audio_upload_needed" in mc

    assert "isRemoteAudioUploadPaused" in rc
    assert "videoProfile: remoteVideoProfile" in rc
    assert "audio_upload_active" in rc
    assert "audio_upload_needed" in rc

    assert 'id="diagTxLatencyDetail"' in st_html
    assert 'id="diagRxPipelineDetail"' in st_html
    assert "unified_studio_obs.js?v=20270102c" in st_html

    # All-sink detach before rebind, collapsed dock detach, rVFC metadata, inbound-rtp pipeline stats
    assert "['monitorVideo', 'cam1MultiviewVideo', 'cam2MultiviewVideo', 'subMonitorVideo']" in st_js
    assert "if (slot === targetSlot && hasLiveStream && mvVid && !isDualCamPreviewCollapsed)" in st_js
    assert "syncMultiviewWebRtcBinding(studioWebRtcCamSlot, studioWebRtcStream);" in st_js
    assert "metadata.presentationTime - metadata.receiveTime" in st_js
    assert "rep.jitterBufferMinimumDelay" in st_js
    assert "rep.totalProcessingDelay" in st_js
    assert "rep.totalAssemblyTime" in st_js
    assert "rep.framesAssembledFromMultiplePackets" in st_js
    assert "diagTxLatencyDetail" in st_js
    assert "diagRxPipelineDetail" in st_js


def test_obs_studio_viewport_zero_overflow_and_diag_rows(isolated_studio):
    pw = pytest.importorskip("playwright.sync_api")
    from werkzeug.serving import make_server

    server = make_server("127.0.0.1", 0, isolated_studio, threaded=True)
    port = server.server_port
    th = threading.Thread(target=server.serve_forever, daemon=True)
    th.start()
    try:
        with pw.sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                page = browser.new_page(viewport={"width": 1280, "height": 653})
                page.goto(f"http://127.0.0.1:{port}/auth/login", wait_until="domcontentloaded")
                page.fill('input[name="login_id"], #login_id', "ad4_admin")
                page.fill('input[name="password"], #password', "AdminPassword123!")
                with page.expect_navigation(wait_until="domcontentloaded"):
                    page.click('button[type="submit"]')

                page.goto(f"http://127.0.0.1:{port}/live-studio", wait_until="domcontentloaded", timeout=20000)
                page.wait_for_selector("#monitorLiveRxStrip", timeout=10000)
                page.wait_for_timeout(600)

                assert page.locator("#diagTxLatencyDetail").count() == 1
                assert page.locator("#diagRxPipelineDetail").count() == 1

                for vw, vh in [(1280, 653), (1440, 740), (1536, 740)]:
                    page.set_viewport_size({"width": vw, "height": vh})
                    page.wait_for_timeout(200)
                    overflow = page.evaluate(
                        "() => ({ x: Math.max(0, document.documentElement.scrollWidth - window.innerWidth), "
                        "y: Math.max(0, document.documentElement.scrollHeight - window.innerHeight) })"
                    )
                    assert overflow["x"] == 0 and overflow["y"] == 0, f"{vw}x{vh} overflow={overflow}"
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()
