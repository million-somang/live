# -*- coding: utf-8 -*-
"""
OBS Studio responsiveness & WebRTC delivery verification:
1. /api/camera/latest-frame ?after_seq= returns 204 when unchanged, 200 + X-Frame-Seq on new/reset seq
2. Real Playwright Chromium E2E on /live-studio:
   - ZERO /api/camera/stream infinite MJPEG requests (prevents HTTP/1.1 6-socket exhaustion)
   - Sequential /api/camera/frame uploads update #monitorStreamImg and #cam1MultiviewImg smoothly
   - Opening/closing #studioControlModal responds quickly with zero console/page errors
3. Real Playwright Chromium 2-peer WebRTC test:
   - Offerer uses addTransceiver('video', { direction: 'recvonly' }) + event.streams[0] || new MediaStream([event.track])
   - Answerer uses setRemoteDescription -> vTrans.direction='sendonly' -> replaceTrack(track) -> setStreams(stream) -> createAnswer
   - Verifies receiver <video> reaches videoWidth > 0 && readyState >= 2 and decodes live frames
"""

import io
import os
import re
import shutil
import sys
import tempfile
import threading
import time

import pytest
from PIL import Image
from playwright.sync_api import sync_playwright
from werkzeug.serving import make_server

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


def _make_jpeg(color=(30, 144, 255), size=(160, 284)) -> bytes:
    img = Image.new("RGB", size, color)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=75)
    return buf.getvalue()


@pytest.fixture
def isolated_server(monkeypatch):
    tmp_dir = tempfile.mkdtemp(prefix="studio_resp_webrtc_")
    obs_db_path = os.path.join(tmp_dir, "live_commerce.db")
    mall_db_path = os.path.join(tmp_dir, "shopping_mall.db")

    monkeypatch.setattr(database, "DB_PATH", obs_db_path)
    database.init_db(reset=True, db_path=obs_db_path)
    database.ensure_default_studio_admin()
    admin_res = database.create_studio_user_by_admin(
        username="resp_test_admin",
        email="resp_test_admin@example.com",
        password="AdminPassword123!",
        display_name="응답검증관리자",
        role="ADMIN",
        status="APPROVED",
    )
    assert admin_res.get("ok"), admin_res

    monkeypatch.setattr(mall_database, "MALL_DB_PATH", mall_db_path)
    mall_database.init_mall_db(db_path=mall_db_path, create_default_admin=True)
    monkeypatch.setattr(tenant_provisioning, "PROJECT_ROOT", tmp_dir)

    tenant_runtime._tenant_token_epochs.clear()
    tenant_runtime._tenant_stream_stopped.clear()
    tenant_runtime._tenant_runtime_states.clear()
    live_commerce_server._cached_tenant_cam_tokens.clear()
    live_commerce_server._cached_tenant_ov_tokens.clear()
    security_core.rate_limiter._hits.clear()

    # Reset root camera channels to deterministic empty state
    with live_commerce_server.latest_camera_lock:
        for slot in (1, 2):
            live_commerce_server.camera_channels[slot]["frame"] = None
            live_commerce_server.camera_channels[slot]["seq"] = 0
            live_commerce_server.camera_channels[slot]["timestamp"] = 0.0
        live_commerce_server.latest_camera_frame = None
        live_commerce_server.latest_camera_seq = 0
        live_commerce_server.latest_camera_timestamp = 0.0

    live_commerce_server.app.config["TESTING"] = True
    server = make_server("127.0.0.1", 0, live_commerce_server.app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    try:
        yield base_url, live_commerce_server.app
    finally:
        server.shutdown()
        server.server_close()
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _extract_csrf(html: str) -> str:
    m = re.search(r'name=["\']csrf[_-]token["\'][^>]*?(?:value|content)=["\']([^"\']+)["\']', html, re.I)
    if not m:
        m = re.search(r'(?:value|content)=["\']([^"\']+)["\'][^>]*?name=["\']csrf[_-]token["\']', html, re.I)
    return m.group(1) if m else ""


def _login_admin(client_or_page, base_url=None):
    if base_url is None:
        login_page = client_or_page.get("/auth/login")
        csrf = _extract_csrf(login_page.get_data(as_text=True))
        headers = {"X-CSRF-Token": csrf} if csrf else {}
        data = {"login_id": "resp_test_admin", "password": "AdminPassword123!"}
        if csrf:
            data["csrf_token"] = csrf
        resp = client_or_page.post(
            "/auth/login",
            data=data,
            headers=headers,
            follow_redirects=False,
        )
        assert resp.status_code in (302, 200), f"login failed: {resp.status_code} {resp.get_data(as_text=True)[:200]}"
        studio_page = client_or_page.get("/live-studio")
        return _extract_csrf(studio_page.get_data(as_text=True)) or csrf
    page = client_or_page
    page.goto(f"{base_url}/auth/login", wait_until="domcontentloaded")
    page.fill('input[name="login_id"], #login_id', "resp_test_admin")
    page.fill('input[name="password"], #password', "AdminPassword123!")
    with page.expect_navigation(wait_until="domcontentloaded"):
        page.click('button[type="submit"]')
    return ""


def test_latest_frame_after_seq_204_and_reconnect_reset(isolated_server):
    _, app = isolated_server
    client = app.test_client()
    csrf = _login_admin(client)
    hdrs = {"X-CSRF-Token": csrf} if csrf else {}

    r0 = client.get("/api/camera/latest-frame?cam=1")
    assert r0.status_code == 200
    assert r0.headers.get("X-Frame-Seq") == "0"
    assert r0.headers.get("X-Camera-Active") == "0"

    r_same_0 = client.get("/api/camera/latest-frame?cam=1&after_seq=0")
    assert r_same_0.status_code == 204
    assert r_same_0.data == b""
    assert r_same_0.headers.get("X-Frame-Seq") == "0"

    jpeg7 = _make_jpeg((255, 80, 40))
    up7 = client.post("/api/camera/frame?cam=1&seq=7", data=jpeg7, content_type="image/jpeg", headers=hdrs)
    assert up7.status_code == 200

    r7 = client.get("/api/camera/latest-frame?cam=1&after_seq=0")
    assert r7.status_code == 200
    assert r7.data == jpeg7
    assert r7.headers.get("X-Frame-Seq") == "7"
    assert r7.headers.get("X-Camera-Active") == "1"

    r_same_7 = client.get("/api/camera/latest-frame?cam=1&after_seq=7")
    assert r_same_7.status_code == 204
    assert r_same_7.data == b""
    assert r_same_7.headers.get("X-Frame-Seq") == "7"

    # Phone reconnect resets seq from 7 -> 1; equality check delivers frame 1 immediately
    jpeg1 = _make_jpeg((40, 200, 100))
    up1 = client.post("/api/camera/frame?cam=1&seq=1", data=jpeg1, content_type="image/jpeg", headers=hdrs)
    assert up1.status_code == 200

    r_reset = client.get("/api/camera/latest-frame?cam=1&after_seq=7")
    assert r_reset.status_code == 200
    assert r_reset.data == jpeg1
    assert r_reset.headers.get("X-Frame-Seq") == "1"


def test_studio_zero_mjpeg_streams_smooth_frames_and_responsive_ui(isolated_server):
    base_url, app = isolated_server
    client = app.test_client()
    csrf = _login_admin(client)
    hdrs = {"X-CSRF-Token": csrf} if csrf else {}

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        page = context.new_page()
        page_errors = []
        console_errors = []
        stream_requests = []
        latest_frame_hits = []
        page.on("pageerror", lambda err: page_errors.append(str(err)))
        page.on(
            "console",
            lambda msg: console_errors.append(msg.text)
            if msg.type == "error" and "favicon" not in msg.text.lower()
            else None,
        )
        page.on(
            "request",
            lambda req: (
                stream_requests.append(req.url) if "/api/camera/stream" in req.url else None,
                latest_frame_hits.append(req.url) if "/api/camera/latest-frame" in req.url else None,
            ),
        )
        try:
            _login_admin(page, base_url)
            page.goto(f"{base_url}/live-studio", wait_until="domcontentloaded")
            page.wait_for_selector("#unifiedWorkspace")
            page.wait_for_timeout(400)

            # Upload 4 live frames sequentially
            for seq in range(1, 5):
                color = (min(255, seq * 55), 120, 220 - seq * 30)
                resp = client.post(
                    f"/api/camera/frame?cam=1&seq={seq}",
                    data=_make_jpeg(color),
                    content_type="image/jpeg",
                    headers=hdrs,
                )
                assert resp.status_code == 200
                page.wait_for_timeout(120)

            page.wait_for_function(
                """() => {
                    const mv1 = document.getElementById('cam1MultiviewImg');
                    const mon = document.getElementById('monitorStreamImg');
                    return mv1 && mv1.complete && mv1.naturalWidth > 0 && mv1.src.startsWith('blob:')
                        && mon && mon.complete && mon.naturalWidth > 0 && mon.src.startsWith('blob:');
                }""",
                timeout=8000,
            )

            # Verify UI responsiveness: opening and closing #studioControlModal must finish well under 2s
            t0 = time.monotonic()
            page.click("#panelObsStudio .controls-pane .studio-tabs .tab-btn[data-studio-tab='tab-screen']", timeout=2000)
            page.wait_for_selector("#studioControlModal", state="visible", timeout=2000)
            page.click("#btnCloseStudioControlModal", timeout=2000)
            page.wait_for_selector("#studioControlModal", state="hidden", timeout=2000)
            elapsed = time.monotonic() - t0
            assert elapsed < 2.0, f"Studio modal interaction too slow: {elapsed:.2f}s"

            # Verify beauty cache v2 stays OFF and no /api/camera/stream was ever opened
            assert stream_requests == [], f"Unexpected infinite MJPEG requests: {stream_requests}"
            assert len(latest_frame_hits) >= 2
            assert page_errors == [], f"pageerror: {page_errors}"
            assert console_errors == [], f"console.error: {console_errors}"
        finally:
            context.close()
            browser.close()


def test_webrtc_recvonly_sendonly_replace_track_set_streams_delivers_video():
    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            args=["--autoplay-policy=no-user-gesture-required"],
        )
        context = browser.new_context()
        page = context.new_page()
        try:
            page.set_content("<html><body><video id='rx' autoplay muted playsinline></video><canvas id='tx' width='320' height='180'></canvas></body></html>")
            result = page.evaluate(
                """async () => {
                    const canvas = document.getElementById('tx');
                    const ctx = canvas.getContext('2d');
                    let frame = 0;
                    const draw = () => {
                        frame++;
                        ctx.fillStyle = `rgb(${(frame * 7) % 255}, 90, 200)`;
                        ctx.fillRect(0, 0, canvas.width, canvas.height);
                        ctx.fillStyle = '#ffffff';
                        ctx.font = '24px sans-serif';
                        ctx.fillText('F' + frame, 20, 90);
                    };
                    draw();
                    const drawTimer = setInterval(draw, 33);
                    const txStream = canvas.captureStream(30);
                    const txTrack = txStream.getVideoTracks()[0];

                    const rxVideo = document.getElementById('rx');
                    const offerPc = new RTCPeerConnection({ iceServers: [] });
                    const answerPc = new RTCPeerConnection({ iceServers: [] });

                    offerPc.onicecandidate = (e) => { if (e.candidate) answerPc.addIceCandidate(e.candidate).catch(() => {}); };
                    answerPc.onicecandidate = (e) => { if (e.candidate) offerPc.addIceCandidate(e.candidate).catch(() => {}); };

                    let ontrackEventStreamsCount = -1;
                    const videoReady = new Promise((resolve, reject) => {
                        const timer = setTimeout(() => reject(new Error('timeout waiting for rx video frames')), 8000);
                        const checkReady = () => {
                            if (rxVideo.videoWidth > 0 && rxVideo.readyState >= 2) {
                                clearTimeout(timer);
                                resolve({ width: rxVideo.videoWidth, height: rxVideo.videoHeight, readyState: rxVideo.readyState });
                            }
                        };
                        offerPc.ontrack = (event) => {
                            ontrackEventStreamsCount = event.streams ? event.streams.length : 0;
                            const incomingStream = (event.streams && event.streams[0])
                                ? event.streams[0]
                                : (event.track ? new MediaStream([event.track]) : null);
                            if (incomingStream) {
                                rxVideo.muted = true;
                                rxVideo.playsInline = true;
                                rxVideo.srcObject = incomingStream;
                                rxVideo.onloadeddata = checkReady;
                                rxVideo.onplaying = checkReady;
                                rxVideo.play().then(checkReady).catch(() => {});
                            }
                        };
                    });

                    offerPc.addTransceiver('video', { direction: 'recvonly' });
                    const offer = await offerPc.createOffer();
                    await offerPc.setLocalDescription(offer);

                    await answerPc.setRemoteDescription(offer);
                    const transceivers = answerPc.getTransceivers();
                    const vTrans = transceivers.find((t) => t && ((t.receiver && t.receiver.track && t.receiver.track.kind === 'video') || t.mid === '0'));
                    vTrans.direction = 'sendonly';
                    await vTrans.sender.replaceTrack(txTrack);
                    const hasSetStreams = typeof vTrans.sender.setStreams === 'function';
                    if (hasSetStreams) {
                        vTrans.sender.setStreams(txStream);
                    }
                    const answer = await answerPc.createAnswer();
                    await answerPc.setLocalDescription(answer);
                    await offerPc.setRemoteDescription(answer);

                    const info = await videoReady;
                    clearInterval(drawTimer);
                    txStream.getTracks().forEach((t) => t.stop());
                    offerPc.close();
                    answerPc.close();
                    return {
                        ...info,
                        hasSetStreams,
                        ontrackEventStreamsCount,
                    };
                }"""
            )
            assert result["width"] == 320 and result["height"] == 180, result
            assert result["readyState"] >= 2, result
        finally:
            context.close()
            browser.close()
