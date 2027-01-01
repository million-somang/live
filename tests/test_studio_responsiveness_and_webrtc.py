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

            # Verify UI responsiveness across multiple Studio controls/tabs/buttons/modals under live streaming
            t0 = time.monotonic()
            for tab_id in ("tab-screen", "tab-widgets", "tab-ticker", "tab-monitoring"):
                page.click(f"#panelObsStudio .controls-pane .studio-tabs .tab-btn[data-studio-tab='{tab_id}']", timeout=2000)
                page.wait_for_selector("#studioControlModal", state="visible", timeout=2000)
                page.click("#btnCloseStudioControlModal", timeout=2000)
                page.wait_for_selector("#studioControlModal", state="hidden", timeout=2000)

            page.click("#btnScenePresetPopover", timeout=2000)
            page.wait_for_selector("#scenePresetBar", state="visible", timeout=2000)
            page.click("#btnCloseScenePresetPopover", timeout=2000)

            page.click("#btnQuickProductPicker", timeout=2000)
            page.wait_for_selector("#quickProductPickerModal", state="visible", timeout=2000)
            page.keyboard.press("Escape")
            page.wait_for_selector("#quickProductPickerModal", state="hidden", timeout=2000)

            for layout in ("pip", "split_v", "single"):
                page.click(f"#btnCamLayout_{layout}", timeout=2000)

            page.click("#btnToggleDualCamCollapse", timeout=2000)
            page.click("#btnToggleDualCamCollapse", timeout=2000)
            elapsed = time.monotonic() - t0
            assert elapsed < 5.0, f"Studio multi-control interaction too slow: {elapsed:.2f}s"

            # Open sibling /host + /overlay/obs tabs on SAME origin and verify Studio stays fast (no 6-socket freeze)
            overlay_stream_requests = []
            host_page = context.new_page()
            overlay_page = context.new_page()
            overlay_page.on(
                "request",
                lambda req: overlay_stream_requests.append(req.url) if "/api/camera/stream" in req.url else None,
            )
            host_page.goto(f"{base_url}/host", wait_until="domcontentloaded")
            overlay_page.goto(f"{base_url}/overlay/obs", wait_until="domcontentloaded")
            page.wait_for_timeout(1200)

            # Verify Studio API fetch + button click remain responsive with sibling tabs active
            fetch_probe = page.evaluate(
                """async () => {
                    const t0 = performance.now();
                    const ctrl = new AbortController();
                    const id = setTimeout(() => ctrl.abort(), 2500);
                    try {
                        const r = await fetch('/api/camera/host-info', { signal: ctrl.signal });
                        clearTimeout(id);
                        return { ok: r.ok, status: r.status, ms: Math.round(performance.now() - t0) };
                    } catch (e) {
                        clearTimeout(id);
                        return { ok: false, err: String(e), ms: Math.round(performance.now() - t0) };
                    }
                }"""
            )
            assert fetch_probe["ok"] and fetch_probe["ms"] < 1500, fetch_probe
            page.click("#btnCamLayout_pip", timeout=2000)
            page.click("#btnCamLayout_single", timeout=2000)

            # Verify object-fit: cover unified on left & right elements
            fit_info = page.evaluate(
                """() => {
                    const ids = ['monitorVideo', 'monitorStreamImg', 'cam1MultiviewVideo', 'cam1MultiviewImg', 'cam2MultiviewVideo', 'cam2MultiviewImg'];
                    const out = {};
                    for (const id of ids) {
                        const el = document.getElementById(id);
                        out[id] = el ? getComputedStyle(el).objectFit : null;
                    }
                    return out;
                }"""
            )
            for k, v in fit_info.items():
                assert v == "cover", f"Expected object-fit: cover on #{k}, got {v}"

            # Verify bounded latest-frame request count (no 28 req/sec 204 storm)
            hits_before = len(latest_frame_hits)
            page.wait_for_timeout(1500)
            hits_delta = len(latest_frame_hits) - hits_before
            assert hits_delta <= 18, f"latest-frame polling storm detected: {hits_delta} reqs in 1.5s"

            # Verify no /api/camera/stream was ever opened by Studio or /overlay/obs
            assert stream_requests == [], f"Unexpected infinite MJPEG requests in Studio: {stream_requests}"
            assert overlay_stream_requests == [], f"Unexpected infinite MJPEG requests in Overlay: {overlay_stream_requests}"
            assert len(latest_frame_hits) >= 2
            assert page_errors == [], f"pageerror: {page_errors}"
            assert console_errors == [], f"console.error: {console_errors}"
            host_page.close()
            overlay_page.close()
        finally:
            context.close()
            browser.close()


def test_mjpeg_stream_per_client_replacement_and_cap(isolated_server):
    """Same client opening repeated /api/camera/stream slots terminates superseded generators & caps at 2."""
    _, app = isolated_server
    client = app.test_client()
    csrf = _login_admin(client)
    hdrs = {"X-CSRF-Token": csrf} if csrf else {}
    client.post("/api/camera/frame?cam=1&seq=1", data=_make_jpeg((10, 200, 50)), content_type="image/jpeg", headers=hdrs)
    client.post("/api/camera/frame?cam=2&seq=1", data=_make_jpeg((200, 20, 50)), content_type="image/jpeg", headers=hdrs)

    r1 = client.get("/api/camera/stream?cam=1")
    it1 = iter(r1.response)
    chunk1 = next(it1)
    assert b"--frame" in chunk1

    # Opening cam=1 again from the same client must set stop_event on r1's generator
    r1_new = client.get("/api/camera/stream?cam=1")
    it1_new = iter(r1_new.response)
    assert b"--frame" in next(it1_new)

    # r1's generator must terminate promptly instead of looping forever
    with pytest.raises(StopIteration):
        for _ in range(5):
            next(it1)

    # Opening cam=2 (2nd slot) and default main (3rd distinct slot) must evict the oldest (r1_new)
    r2 = client.get("/api/camera/stream?cam=2")
    it2 = iter(r2.response)
    assert b"--frame" in next(it2)

    r3 = client.get("/api/camera/stream")
    it3 = iter(r3.response)
    assert b"--frame" in next(it3)

    with pytest.raises(StopIteration):
        for _ in range(5):
            next(it1_new)

    r1.close()
    r1_new.close()
    r2.close()
    r3.close()


def test_webrtc_recvonly_sendonly_replace_track_set_streams_delivers_video():
    helper_js_path = os.path.join(ROOT_DIR, "static", "js", "webrtc_motion_helper.js")
    with open(helper_js_path, "r", encoding="utf-8") as fp:
        helper_src = fp.read()

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            args=["--autoplay-policy=no-user-gesture-required"],
        )
        context = browser.new_context()
        page = context.new_page()
        try:
            page.set_content(
                "<html><body>"
                "<video id='rxPortrait' autoplay muted playsinline></video>"
                "<video id='rxFallback' autoplay muted playsinline></video>"
                "<canvas id='txPortrait' width='360' height='640'></canvas>"
                "<canvas id='txLandscapeSrc' width='640' height='360'></canvas>"
                "<canvas id='txPortraitFallback' width='360' height='640'></canvas>"
                "</body></html>"
            )
            page.add_script_tag(content=helper_src)
            result = page.evaluate(
                """async () => {
                    // 1. Verify helper balanced, crisp 1.5~5.5Mbps / 2.0~7.0Mbps, non-destructive AE anti-blur, and UDP-only relay helper
                    const helper = window.LiveBridgeWebRtcHelper;
                    let capturedParamsHd = null;
                    let capturedParamsHigh = null;
                    const fakeSender = {
                        getParameters: () => ({ encodings: [{}] }),
                        setParameters: (p) => { capturedParamsHd = JSON.parse(JSON.stringify(p)); return Promise.resolve(); }
                    };
                    await helper.applyAntiBlurSenderParams(fakeSender, true, { highRes: false });
                    const fakeSenderHigh = {
                        getParameters: () => ({ encodings: [{}] }),
                        setParameters: (p) => { capturedParamsHigh = JSON.parse(JSON.stringify(p)); return Promise.resolve(); }
                    };
                    await helper.applyAntiBlurSenderParams(fakeSenderHigh, true, { highRes: true });

                    const appliedContinuousList = [];
                    const fakeContinuousTrack = {
                        contentHint: '',
                        getCapabilities: () => ({
                            frameRate: { min: 15, max: 60 },
                            exposureMode: ['manual', 'continuous'],
                            exposureTime: { min: 1, max: 1000 }
                        }),
                        getSettings: () => ({ width: 1280, height: 720, exposureMode: 'continuous' }),
                        applyConstraints: (c) => { appliedContinuousList.push(c); return Promise.resolve(); }
                    };
                    const resContinuous = await helper.applyAntiBlurCameraConstraints(fakeContinuousTrack, true, { portrait: true, aspectRatio: 9 / 16 });

                    const appliedManualList = [];
                    const fakeManualTrack = {
                        contentHint: '',
                        getCapabilities: () => ({
                            exposureMode: ['manual', 'continuous']
                        }),
                        getSettings: () => ({ width: 720, height: 1280, exposureMode: 'manual' }),
                        applyConstraints: (c) => { appliedManualList.push(c); return Promise.resolve(); }
                    };
                    const resManual = await helper.applyAntiBlurCameraConstraints(fakeManualTrack, true, {});

                    const relayChecks = {
                        udpRelay: helper.isUdpRelayCandidate({
                            type: 'relay',
                            relayProtocol: 'udp',
                            candidate: 'candidate:1 1 udp 16777295 49.50.132.140 49188 typ relay raddr 0.0.0.0 rport 0'
                        }),
                        tcpRelayTrickySdp: helper.isUdpRelayCandidate({
                            type: 'relay',
                            relayProtocol: 'tcp',
                            candidate: 'candidate:1 1 udp 16777295 49.50.132.140 49188 typ relay raddr 0.0.0.0 rport 0'
                        }),
                        srflx: helper.isUdpRelayCandidate({
                            type: 'srflx',
                            protocol: 'udp',
                            candidate: 'candidate:2 1 udp 1686052607 1.2.3.4 5555 typ srflx'
                        }),
                        udpRelayFallbackNoProto: helper.isUdpRelayCandidate({
                            candidate: 'candidate:3 1 udp 16777295 49.50.132.140 49200 typ relay raddr 0.0.0.0 rport 0'
                        })
                    };

                    async function runPeerTest(srcCanvas, rxVideoEl) {
                        const ctx = srcCanvas.getContext('2d');
                        let frame = 0;
                        const draw = () => {
                            frame++;
                            ctx.fillStyle = `rgb(${(frame * 7) % 255}, 90, 200)`;
                            ctx.fillRect(0, 0, srcCanvas.width, srcCanvas.height);
                            ctx.fillStyle = '#ffffff';
                            ctx.font = '24px sans-serif';
                            ctx.fillText('F' + frame, 20, 90);
                        };
                        draw();
                        const drawTimer = setInterval(draw, 33);
                        const txStream = srcCanvas.captureStream(30);
                        const txTrack = txStream.getVideoTracks()[0];

                        const offerPc = new RTCPeerConnection({ iceServers: [] });
                        const answerPc = new RTCPeerConnection({ iceServers: [] });
                        offerPc.onicecandidate = (e) => { if (e.candidate) answerPc.addIceCandidate(e.candidate).catch(() => {}); };
                        answerPc.onicecandidate = (e) => { if (e.candidate) offerPc.addIceCandidate(e.candidate).catch(() => {}); };

                        const videoReady = new Promise((resolve, reject) => {
                            const timer = setTimeout(() => reject(new Error('timeout waiting for rx video frames')), 8000);
                            const checkReady = () => {
                                if (rxVideoEl.videoWidth > 0 && rxVideoEl.readyState >= 2) {
                                    clearTimeout(timer);
                                    resolve({ width: rxVideoEl.videoWidth, height: rxVideoEl.videoHeight, readyState: rxVideoEl.readyState });
                                }
                            };
                            offerPc.ontrack = (event) => {
                                const incomingStream = (event.streams && event.streams[0])
                                    ? event.streams[0]
                                    : (event.track ? new MediaStream([event.track]) : null);
                                if (incomingStream) {
                                    rxVideoEl.muted = true;
                                    rxVideoEl.playsInline = true;
                                    rxVideoEl.srcObject = incomingStream;
                                    rxVideoEl.onloadeddata = checkReady;
                                    rxVideoEl.onplaying = checkReady;
                                    rxVideoEl.play().then(checkReady).catch(() => {});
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
                        if (typeof vTrans.sender.setStreams === 'function') {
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
                        return info;
                    }

                    const portraitNative = await runPeerTest(
                        document.getElementById('txPortrait'),
                        document.getElementById('rxPortrait')
                    );
                    const landscapeZeroCopy = await runPeerTest(
                        document.getElementById('txLandscapeSrc'),
                        document.getElementById('rxFallback')
                    );
                    let vp8Chosen = null;
                    let vp9Chosen = null;
                    const makeCodecPc = (onSet) => ({
                        getTransceivers: () => [{
                            sender: { track: { kind: 'video' } },
                            receiver: { track: { kind: 'video' } },
                            setCodecPreferences: (list) => { onSet(list.map((c) => c.mimeType.toLowerCase())); }
                        }]
                    });
                    const vp8Applied = helper.preferVideoCodecOnPeer(makeCodecPc((l) => { vp8Chosen = l; }), 'vp8');
                    const vp9Applied = helper.preferVideoCodecOnPeer(makeCodecPc((l) => { vp9Chosen = l; }), 'vp9');
                    const ansGuardNoH264 = helper.preferH264OnPeer({
                        remoteDescription: { type: 'offer', sdp: 'v=0\\r\\nm=video 9 UDP/TLS/RTP/SAVPF 96\\r\\na=rtpmap:96 VP9/90000\\r\\n' },
                        getTransceivers: () => [{ sender: { track: { kind: 'video' } }, receiver: { track: { kind: 'video' } }, setCodecPreferences: () => {} }]
                    });
                    let scale540 = null;
                    let scale480 = null;
                    await helper.applyAntiBlurSenderParams({
                        getParameters: () => ({ encodings: [{}] }),
                        setParameters: (p) => { scale540 = p.encodings[0].scaleResolutionDownBy; return Promise.resolve(); }
                    }, true, { highRes: false, videoProfile: 'fps30_540p' });
                    await helper.applyAntiBlurSenderParams({
                        getParameters: () => ({ encodings: [{}] }),
                        setParameters: (p) => { scale480 = p.encodings[0].scaleResolutionDownBy; return Promise.resolve(); }
                    }, true, { highRes: false, videoProfile: 'fps30_480p' });
                    return {
                        capturedParamsHd,
                        capturedParamsHigh,
                        appliedContinuousList,
                        continuousHint: fakeContinuousTrack.contentHint,
                        resContinuous,
                        appliedManualList,
                        resManual,
                        relayChecks,
                        vp8Applied,
                        vp8Chosen,
                        vp9Applied,
                        vp9Chosen,
                        ansGuardNoH264,
                        scale540,
                        scale480,
                        portraitNative,
                        landscapeZeroCopy
                    };
                }"""
            )
            assert result["capturedParamsHd"]["degradationPreference"] == "maintain-resolution"
            assert "minBitrate" not in result["capturedParamsHd"]["encodings"][0]
            assert result["capturedParamsHd"]["encodings"][0]["maxBitrate"] == 3500000
            assert result["capturedParamsHd"]["encodings"][0]["maxFramerate"] == 30
            assert result["capturedParamsHigh"]["encodings"][0]["maxBitrate"] == 4500000
            assert result["vp8Applied"] is True
            assert result["vp8Chosen"] and result["vp8Chosen"][0] == "video/vp8"
            assert "video/h264" not in result["vp8Chosen"], result["vp8Chosen"]
            assert result["vp9Applied"] is True
            assert result["vp9Chosen"] and result["vp9Chosen"][0] == "video/vp9"
            assert "video/h264" not in result["vp9Chosen"], result["vp9Chosen"]
            assert result["ansGuardNoH264"] is False
            assert result["scale540"] == 1.333
            assert result["scale480"] == 1.5

            assert result["appliedContinuousList"] == [], f"Must not reset Camera2 AE/resolution: {result['appliedContinuousList']}"
            assert result["continuousHint"] == "motion"
            assert result["resContinuous"]["mode"] == "motion_bitrate"
            assert result["appliedManualList"] == [{"advanced": [{"exposureMode": "continuous"}]}], result["appliedManualList"]
            assert result["resManual"]["mode"] == "motion_bitrate"

            assert result["relayChecks"] == {
                "udpRelay": True,
                "tcpRelayTrickySdp": False,
                "srflx": False,
                "udpRelayFallbackNoProto": True,
            }, result["relayChecks"]

            assert result["portraitNative"]["width"] == 360 and result["portraitNative"]["height"] == 640
            assert result["landscapeZeroCopy"]["width"] == 640 and result["landscapeZeroCopy"]["height"] == 360

            for rel in ("templates/host_mobile.html", "templates/mobile_cam.html", "templates/remote_cam.html"):
                with open(os.path.join(ROOT_DIR, *rel.split("/")), "r", encoding="utf-8") as fp:
                    tpl_src = fp.read()
                assert "PortraitCanvas.captureStream(30)" not in tpl_src, f"CPU canvas captureStream hijack still in {rel}"
        finally:
            context.close()
            browser.close()


def test_studio_left_right_multiview_webrtc_sync_cover_stats_and_disconnect_fallback(isolated_server):
    """Real Playwright Chromium E2E on /live-studio with live WebRTC sender peer answering Studio's offer:
    - Left #cam1MultiviewVideo and right #monitorVideo bind the IDENTICAL MediaStream
    - #cam1MultiviewImg is hidden while WebRTC is live; both sides use object-fit: cover & portrait 9:16
    - Left card #cam1ConnStatusText displays real pc.getStats() WebRTC FPS & resolution badge
    - toggleMirror() syncs .mirrored on both #monitorVideo and #cam1MultiviewVideo
    - Disconnecting sender peer restores #cam1MultiviewImg cleanly
    """
    base_url, app = isolated_server
    client = app.test_client()
    csrf = _login_admin(client)
    hdrs = {"X-CSRF-Token": csrf} if csrf else {}

    # Seed cam 1 active frame so Studio triggers connectStudioMobileWebRtc()
    r_up = client.post("/api/camera/frame?cam=1&seq=1", data=_make_jpeg((40, 120, 220), size=(360, 640)), content_type="image/jpeg", headers=hdrs)
    assert r_up.status_code == 200

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            args=["--autoplay-policy=no-user-gesture-required"],
        )
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        studio_page = context.new_page()
        sender_page = context.new_page()
        page_errors = []
        studio_page.on("pageerror", lambda err: page_errors.append(str(err)))
        try:
            _login_admin(studio_page, base_url)
            studio_page.goto(f"{base_url}/live-studio", wait_until="domcontentloaded")
            studio_page.wait_for_selector("#unifiedWorkspace")

            # Open sender page on same origin and run a real WebRTC answerer loop against /api/camera/webrtc/offers?cam=1
            sender_page.goto(f"{base_url}/portal", wait_until="domcontentloaded")
            sender_page.evaluate(
                """() => {
                    const canvas = document.createElement('canvas');
                    canvas.width = 360;
                    canvas.height = 640;
                    document.body.appendChild(canvas);
                    const ctx = canvas.getContext('2d');
                    let f = 0;
                    const draw = () => {
                        f++;
                        ctx.fillStyle = `rgb(${(f * 13) % 255}, 110, 210)`;
                        ctx.fillRect(0, 0, canvas.width, canvas.height);
                        ctx.fillStyle = '#fff';
                        ctx.font = '32px sans-serif';
                        ctx.fillText('PORTRAIT ' + f, 30, 320);
                    };
                    draw();
                    window.__txTimer = setInterval(draw, 33);
                    const txStream = canvas.captureStream(30);
                    window.__txStream = txStream;
                    window.__txPeers = [];
                    const answered = new Set();

                    const getCsrf = () => {
                        const m = document.querySelector('meta[name="csrf-token"]');
                        return (m && m.getAttribute('content')) || window.__CSRF_TOKEN__ || '';
                    };

                    window.__txPoll = setInterval(async () => {
                        try {
                            const r = await fetch('/api/camera/webrtc/offers?cam=1', { credentials: 'same-origin' });
                            if (!r.ok) return;
                            const data = await r.json();
                            const offers = (data && data.offers) || [];
                            for (const item of offers) {
                                if (!item || !item.peer_id || !item.offer || answered.has(item.peer_id)) continue;
                                answered.add(item.peer_id);
                                const pc = new RTCPeerConnection({ iceServers: [] });
                                window.__txPeers.push(pc);
                                await pc.setRemoteDescription(new RTCSessionDescription(item.offer));
                                const vt = txStream.getVideoTracks()[0];
                                const vTrans = (pc.getTransceivers() || []).find(t => t && ((t.receiver && t.receiver.track && t.receiver.track.kind === 'video') || t.mid === '0'));
                                if (vTrans && vTrans.sender) {
                                    vTrans.direction = 'sendonly';
                                    await vTrans.sender.replaceTrack(vt);
                                    if (typeof vTrans.sender.setStreams === 'function') vTrans.sender.setStreams(txStream);
                                } else {
                                    pc.addTrack(vt, txStream);
                                }
                                const ans = await pc.createAnswer();
                                await pc.setLocalDescription(ans);
                                await new Promise((resolve) => {
                                    if (pc.iceGatheringState === 'complete') return resolve();
                                    const t = setTimeout(resolve, 1500);
                                    pc.onicegatheringstatechange = () => {
                                        if (pc.iceGatheringState === 'complete') { clearTimeout(t); resolve(); }
                                    };
                                });
                                const h = { 'Content-Type': 'application/json' };
                                const tok = getCsrf();
                                if (tok) h['X-CSRF-Token'] = tok;
                                await fetch('/api/camera/webrtc/answer?cam=1', {
                                    method: 'POST',
                                    credentials: 'same-origin',
                                    headers: h,
                                    body: JSON.stringify({ peer_id: item.peer_id, cam: 1, answer: pc.localDescription })
                                });
                            }
                        } catch (e) {}
                    }, 250);
                }"""
            )

            # Wait until Studio establishes real WebRTC video on BOTH right #monitorVideo and left #cam1MultiviewVideo
            studio_page.wait_for_function(
                """() => {
                    const mv = document.getElementById('monitorVideo');
                    const lv = document.getElementById('cam1MultiviewVideo');
                    const li = document.getElementById('cam1MultiviewImg');
                    return mv && lv && li
                        && mv.srcObject && lv.srcObject
                        && mv.srcObject === lv.srcObject
                        && mv.style.display === 'block'
                        && lv.style.display === 'block'
                        && li.style.display === 'none'
                        && mv.videoWidth > 0 && mv.videoHeight > mv.videoWidth
                        && lv.videoWidth > 0 && lv.videoHeight > lv.videoWidth;
                }""",
                timeout=15000,
            )

            # Wait briefly for real pc.getStats() badge update on left card #cam1ConnStatusText
            studio_page.wait_for_function(
                """() => {
                    const el = document.getElementById('cam1ConnStatusText');
                    return el && el.innerText.includes('⚡') && el.innerText.includes('360×640');
                }""",
                timeout=6000,
            )

            live_state = studio_page.evaluate(
                """() => {
                    const mv = document.getElementById('monitorVideo');
                    const lv = document.getElementById('cam1MultiviewVideo');
                    const li = document.getElementById('cam1MultiviewImg');
                    const badge = document.getElementById('cam1ConnStatusText');
                    return {
                        sameStream: mv.srcObject === lv.srcObject,
                        rightDims: [mv.videoWidth, mv.videoHeight],
                        leftDims: [lv.videoWidth, lv.videoHeight],
                        rightFit: getComputedStyle(mv).objectFit,
                        leftFit: getComputedStyle(lv).objectFit,
                        leftImgHidden: li.style.display === 'none',
                        badgeText: badge ? badge.innerText : '',
                        rtcState: window.__getStudioWebRtcState ? window.__getStudioWebRtcState() : null,
                    };
                }"""
            )
            assert live_state["sameStream"] is True, live_state
            assert live_state["rightDims"] == [360, 640], live_state
            assert live_state["leftDims"] == [360, 640], live_state
            assert live_state["rightFit"] == "cover" and live_state["leftFit"] == "cover", live_state
            assert live_state["leftImgHidden"] is True, live_state
            assert "⚡" in live_state["badgeText"] and "360×640" in live_state["badgeText"], live_state
            assert live_state["rtcState"] and live_state["rtcState"]["liveStats"], live_state
            assert "transport" in live_state["rtcState"]["liveStats"], live_state
            assert "kbps" in live_state["rtcState"]["liveStats"], live_state

            # Verify mirror toggle syncs BOTH right #monitorVideo and left #cam1MultiviewVideo
            mirror_synced = studio_page.evaluate(
                """() => {
                    window.toggleMirror();
                    const mv = document.getElementById('monitorVideo');
                    const lv = document.getElementById('cam1MultiviewVideo');
                    const bothOn = mv.classList.contains('mirrored') && lv.classList.contains('mirrored');
                    window.toggleMirror();
                    const bothOff = !mv.classList.contains('mirrored') && !lv.classList.contains('mirrored');
                    return { bothOn, bothOff };
                }"""
            )
            assert mirror_synced == {"bothOn": True, "bothOff": True}, mirror_synced

            # Disconnect sender peer and verify clean fallback on left multiview card
            sender_page.evaluate(
                """() => {
                    clearInterval(window.__txPoll);
                    clearInterval(window.__txTimer);
                    (window.__txPeers || []).forEach(pc => { try { pc.close(); } catch (e) {} });
                    if (window.__txStream) window.__txStream.getTracks().forEach(t => t.stop());
                }"""
            )
            studio_page.wait_for_function(
                """() => {
                    const lv = document.getElementById('cam1MultiviewVideo');
                    const li = document.getElementById('cam1MultiviewImg');
                    return lv && li && !lv.srcObject && lv.style.display === 'none' && li.style.display === 'block';
                }""",
                timeout=10000,
            )
            assert page_errors == [], f"pageerror: {page_errors}"
        finally:
            context.close()
            browser.close()


def _fake_landscape_hal_init_script() -> str:
    return """
        (() => {
            window.__appliedConstraints = [];
            const makeFakeStream = (w, h) => {
                const c = document.createElement('canvas');
                c.width = w;
                c.height = h;
                const cx = c.getContext('2d');
                let n = 0;
                const draw = () => {
                    n++;
                    cx.fillStyle = 'rgb(20, 120, ' + ((n * 11) % 255) + ')';
                    cx.fillRect(0, 0, w, h);
                    cx.fillStyle = '#fff';
                    cx.font = 'bold 48px sans-serif';
                    cx.fillText('HAL ' + w + 'x' + h + ' #' + n, 40, h / 2);
                };
                draw();
                setInterval(draw, 33);
                const s = c.captureStream(30);
                const vt = s.getVideoTracks()[0];
                if (vt) {
                    vt.getSettings = () => ({ width: w, height: h, frameRate: 30, facingMode: 'user' });
                    vt.getCapabilities = () => ({ frameRate: { min: 15, max: 30 } });
                    vt.applyConstraints = async (cc) => { window.__appliedConstraints.push(cc); };
                }
                return s;
            };
            if (!navigator.mediaDevices) navigator.mediaDevices = {};
            navigator.mediaDevices.getUserMedia = async () => makeFakeStream(1280, 720);
            navigator.mediaDevices.enumerateDevices = async () => [];
        })();
    """


def test_tenant_guest1_studio_and_real_host_mobile_portrait_fallback_switch_and_flip(isolated_server):
    """Full tenant /guest1/obs/live-studio + real /guest1/obs/host/mobile E2E with landscape 1280x720 Android HAL:
    - Zero-copy native hardware 1280x720 track delivers identically to both left & right Studio video elements with object-fit: cover (no CPU 404x720 canvas crop!)
    - Never flashes bogus '⚡ 0f' on connect and reports real positive FPS + transport tag
    - Anti-blur toggle makes zero destructive applyConstraints resets on continuous-AE track
    - Switching PIP + CAM 2 immediately clears stale CAM 1 video from #monitorVideo (never stuck on dead frame)
    - Switching back to CAM 1 reconnects WebRTC cleanly (old PC close never kills new PC)
    - Seamless front/back flip keeps WebRTC alive with zero console/page/HTTP errors
    - Monitor broadcast-frame.jpg polling stays bounded (no 6.6 req/s storm)
    """
    base_url, _ = isolated_server
    user_res = database.create_studio_user(
        username="guest1_e2e_owner",
        email="guest1_e2e@example.com",
        password="SellerPassword123!",
        display_name="게스트1 E2E",
        phone="010-2222-3333",
        tenant_slug="guest1",
        require_slug=True,
    )
    assert user_res.get("ok"), user_res
    uid = user_res.get("user_id") or (user_res.get("user") or {}).get("id")
    prov = tenant_provisioning.provision_tenant_for_user(uid, base_dir=tenant_provisioning.PROJECT_ROOT)
    assert prov.get("ok"), prov

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=["--autoplay-policy=no-user-gesture-required"])
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        studio_page = context.new_page()
        mobile_page = context.new_page()
        studio_errors, mobile_errors, bad_http, bcast_frame_hits = [], [], [], []
        studio_page.on("pageerror", lambda e: studio_errors.append(str(e)))
        mobile_page.on("pageerror", lambda e: mobile_errors.append(str(e)))
        studio_page.on("response", lambda r: bad_http.append(f"studio {r.status} {r.url}") if r.status >= 400 and "favicon" not in r.url else None)
        mobile_page.on("response", lambda r: bad_http.append(f"mobile {r.status} {r.url}") if r.status >= 400 and "favicon" not in r.url else None)
        mobile_page.on("request", lambda req: bcast_frame_hits.append(time.monotonic()) if "broadcast-frame.jpg" in req.url else None)
        try:
            studio_page.goto(f"{base_url}/auth/login", wait_until="domcontentloaded")
            studio_page.fill('input[name="login_id"], #login_id', "guest1_e2e_owner")
            studio_page.fill('input[name="password"], #password', "SellerPassword123!")
            with studio_page.expect_navigation(wait_until="domcontentloaded"):
                studio_page.click('button[type="submit"]')

            studio_page.goto(f"{base_url}/guest1/obs/live-studio", wait_until="domcontentloaded")
            studio_page.wait_for_selector("#unifiedWorkspace", timeout=10000)

            mobile_page.add_init_script(_fake_landscape_hal_init_script())
            mobile_page.goto(f"{base_url}/guest1/obs/host/mobile", wait_until="domcontentloaded")
            mobile_page.wait_for_selector("#btnMobileHostCamToggle", timeout=10000)

            # Before camera starts, broadcast-frame.jpg must be backed off (not hammering at 6.6 req/s)
            hits_t0 = len(bcast_frame_hits)
            mobile_page.wait_for_timeout(1600)
            assert (len(bcast_frame_hits) - hits_t0) <= 3, f"broadcast-frame.jpg storm before cam start: {len(bcast_frame_hits) - hits_t0} hits in 1.6s"

            # Start real host_mobile camera (mocked landscape 1280x720 Android HAL)
            mobile_page.click("#btnMobileHostCamToggle")

            # Wait for real zero-copy WebRTC 1280x720 connection with object-fit: cover on /guest1/obs/live-studio
            studio_page.wait_for_function(
                """() => {
                    const mv = document.getElementById('monitorVideo');
                    const lv = document.getElementById('cam1MultiviewVideo');
                    const li = document.getElementById('cam1MultiviewImg');
                    return mv && lv && li
                        && mv.srcObject && mv.srcObject === lv.srcObject
                        && mv.style.display === 'block' && lv.style.display === 'block'
                        && li.style.display === 'none'
                        && mv.videoWidth === 1280 && mv.videoHeight === 720
                        && lv.videoWidth === mv.videoWidth && lv.videoHeight === mv.videoHeight
                        && getComputedStyle(mv).objectFit === 'cover'
                        && getComputedStyle(lv).objectFit === 'cover';
                }""",
                timeout=15000,
            )

            # Initial badge must NOT flash '⚡ 0f' and must soon show positive real FPS with native dims
            initial_badge = studio_page.evaluate("() => document.getElementById('cam1ConnStatusText')?.innerText || ''")
            assert "⚡ 0f" not in initial_badge, f"Unexpected bogus 0f badge on connect: {initial_badge}"

            studio_page.wait_for_function(
                """() => {
                    const el = document.getElementById('cam1ConnStatusText');
                    if (!el) return false;
                    const m = el.innerText.match(/⚡\\s+(\\d+)f\\s+\\((\\d+)×(\\d+)\\)(?:\\s+(P2P|UDP|TCP))?/);
                    return Boolean(m && Number(m[1]) >= 10 && Number(m[2]) === 1280 && Number(m[3]) === 720);
                }""",
                timeout=6000,
            )

            # Anti-blur toggle must NOT run destructive applyConstraints resets on continuous-AE camera track
            mobile_page.click("#btnMobileHostAntiBlur")
            mobile_page.wait_for_timeout(300)
            mobile_page.click("#btnMobileHostAntiBlur")
            mobile_page.wait_for_timeout(300)
            applied_list = mobile_page.evaluate("() => window.__appliedConstraints || []")
            assert applied_list == [], f"Anti-blur must not reset Camera2 AE/resolution: {applied_list}"

            # Switching to PIP + CAM 2 must immediately clear stale CAM 1 video from #monitorVideo
            studio_page.click("#btnCamLayout_pip")
            studio_page.wait_for_timeout(250)
            studio_page.click("#multiviewCardCam2")
            studio_page.wait_for_function(
                """() => {
                    const mv = document.getElementById('monitorVideo');
                    const mi = document.getElementById('monitorStreamImg');
                    const lv1 = document.getElementById('cam1MultiviewVideo');
                    const li1 = document.getElementById('cam1MultiviewImg');
                    return mv && !mv.srcObject && mv.style.display === 'none'
                        && mi && mi.style.display === 'block'
                        && lv1 && !lv1.srcObject && lv1.style.display === 'none'
                        && li1 && li1.style.display === 'block';
                }""",
                timeout=5000,
            )

            # Switching back to single + CAM 1 must reconnect WebRTC cleanly (old PC close must not kill new PC)
            studio_page.click("#btnCamLayout_single")
            studio_page.wait_for_timeout(200)
            studio_page.click("#multiviewCardCam1")
            studio_page.wait_for_function(
                """() => {
                    const mv = document.getElementById('monitorVideo');
                    const lv = document.getElementById('cam1MultiviewVideo');
                    return mv && lv && mv.srcObject && mv.srcObject === lv.srcObject
                        && mv.style.display === 'block' && lv.style.display === 'block'
                        && mv.videoWidth === 1280 && mv.videoHeight === 720;
                }""",
                timeout=12000,
            )

            # Seamless front/back flip on host_mobile keeps WebRTC connected & full-res without tearing down peer
            mobile_page.click("#btnMobileHostCamFlip")
            studio_page.wait_for_timeout(1200)
            post_flip = studio_page.evaluate(
                """() => {
                    const mv = document.getElementById('monitorVideo');
                    const lv = document.getElementById('cam1MultiviewVideo');
                    const st = window.__getStudioWebRtcState ? window.__getStudioWebRtcState() : null;
                    return {
                        sameStream: !!(mv && lv && mv.srcObject && mv.srcObject === lv.srcObject),
                        dims: mv ? [mv.videoWidth, mv.videoHeight] : [0, 0],
                        connected: !!(st && st.connected),
                        fps: st && st.liveStats ? st.liveStats.fps : null
                    };
                }"""
            )
            assert post_flip["sameStream"] is True and post_flip["connected"] is True, post_flip
            assert post_flip["dims"] == [1280, 720], post_flip

            assert studio_errors == [], f"studio pageerrors: {studio_errors}"
            assert mobile_errors == [], f"mobile pageerrors: {mobile_errors}"
            assert bad_http == [], f"HTTP >=400 errors: {bad_http}"
        finally:
            context.close()
            browser.close()


@pytest.mark.parametrize("cam_route", ["/cam?cam=1", "/remote-cam?cam=1"])
def test_mobile_cam_and_remote_cam_unified_plan_portrait_webrtc_e2e(isolated_server, cam_route):
    """Real Playwright E2E verifying BOTH /cam (mobile_cam.html) and /remote-cam (remote_cam.html)
    deliver zero-copy native 1280x720 WebRTC video (rendered full-bleed via object-fit: cover) to Studio's recvonly offer."""
    base_url, app = isolated_server
    client = app.test_client()
    _login_admin(client)
    host_info = client.get("/api/camera/host-info").get_json()
    cam_token = host_info.get("cam_token") or ""

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=["--autoplay-policy=no-user-gesture-required"])
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        studio_page = context.new_page()
        cam_page = context.new_page()
        cam_errors = []
        cam_page.on("pageerror", lambda e: cam_errors.append(str(e)))
        try:
            _login_admin(studio_page, base_url)
            studio_page.goto(f"{base_url}/live-studio", wait_until="domcontentloaded")
            studio_page.wait_for_selector("#unifiedWorkspace", timeout=10000)

            cam_page.add_init_script(_fake_landscape_hal_init_script())
            sep = "&" if "?" in cam_route else "?"
            tok_q = f"{sep}cam_token={cam_token}" if cam_token else ""
            cam_page.goto(f"{base_url}{cam_route}{tok_q}", wait_until="domcontentloaded")
            if "/remote-cam" in cam_route:
                cam_page.wait_for_selector("#btnStartRemoteCam", timeout=10000)
                cam_page.click("#btnStartRemoteCam")
            else:
                cam_page.wait_for_selector("#cameraVideo", timeout=10000)
                cam_page.wait_for_timeout(400)
                btn = cam_page.locator("#btnStartCam")
                if btn.is_visible() and btn.is_enabled():
                    btn.click()

            studio_page.wait_for_function(
                """() => {
                    const mv = document.getElementById('monitorVideo');
                    const lv = document.getElementById('cam1MultiviewVideo');
                    const li = document.getElementById('cam1MultiviewImg');
                    return mv && lv && li
                        && mv.srcObject && mv.srcObject === lv.srcObject
                        && mv.style.display === 'block' && lv.style.display === 'block'
                        && li.style.display === 'none'
                        && mv.videoWidth === 1280 && mv.videoHeight === 720
                        && getComputedStyle(mv).objectFit === 'cover'
                        && getComputedStyle(lv).objectFit === 'cover';
                }""",
                timeout=18000,
            )
            assert cam_errors == [], f"{cam_route} pageerrors: {cam_errors}"
        finally:
            context.close()
            browser.close()


def test_studio_viewport_fit_across_tablet_and_125pct_dpi_widths(isolated_server):
    """Verify 100dvh, mid-width compact header (1421px-1680px), non-1920px .monitor-iframe,
    and 0px horizontal/vertical clipping across tablet & 125% DPI desktop viewports."""
    css_path = os.path.join(ROOT_DIR, "static", "css", "unified_studio.css")
    with open(css_path, "r", encoding="utf-8") as fp:
        css_text = fp.read()
    assert "height: 100dvh;" in css_text
    assert "@media (min-width: 1421px) and (max-width: 1680px)" in css_text
    iframe_block = re.search(r"\.monitor-iframe\s*\{[^}]+\}", css_text)
    assert iframe_block and "1920px" not in iframe_block.group(0), iframe_block.group(0) if iframe_block else None

    base_url, _ = isolated_server
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            for vw, vh in [(1280, 653), (1440, 740), (1536, 740)]:
                context = browser.new_context(
                    viewport={"width": vw, "height": vh},
                    device_scale_factor=1.25,
                    is_mobile=True,
                    has_touch=True,
                )
                page = context.new_page()
                try:
                    _login_admin(page, base_url)
                    page.goto(f"{base_url}/live-studio", wait_until="domcontentloaded")
                    page.wait_for_selector("#unifiedWorkspace", timeout=10000)
                    page.wait_for_timeout(300)
                    page.evaluate(
                        """() => {
                            const la = document.getElementById('btnLocalAgentZeroTrafficBadge');
                            if (la) {
                                la.style.display = 'inline-flex';
                                la.innerHTML = '<span class="agent-badge-short">🚀 로컬 에이전트</span><span class="header-badge-text-full"> 실행 (트래픽 0원)</span>';
                            }
                            const hc = document.getElementById('historyCountBadge');
                            if (hc) hc.innerText = '16';
                            const pl = document.getElementById('quickSelectedProductLabel');
                            if (pl) pl.innerText = '#2 히말라야 핑크 솔트';
                            const sc = document.getElementById('activeSceneBadge');
                            if (sc) sc.innerText = '상품 소개';
                            const bg = document.getElementById('currentBgModeLabel');
                            if (bg) bg.innerText = '배경: 카메라/화면';
                        }"""
                    )
                    page.wait_for_timeout(150)
                    geom = page.evaluate(
                        """() => {
                            const iw = window.innerWidth;
                            const ih = window.innerHeight;
                            const docSw = document.documentElement.scrollWidth;
                            const moreBtn = document.getElementById('btnHeaderMoreMenu');
                            const reloadBtn = document.querySelector('#panelObsStudio .monitor-top-bar button');
                            const sceneBtn = document.getElementById('btnScenePresetPopover');
                            const chatInput = document.getElementById('liveChatMessageInput');
                            const tabs = document.querySelector('#panelObsStudio .controls-pane .studio-tabs');
                            const badgeFull = document.querySelector('#btnLocalAgentZeroTrafficBadge .header-badge-text-full');
                            const rxStrip = document.getElementById('monitorLiveRxStrip');
                            return {
                                iw,
                                ih,
                                docSw,
                                moreRight: moreBtn ? moreBtn.getBoundingClientRect().right : -1,
                                reloadRight: reloadBtn ? reloadBtn.getBoundingClientRect().right : -1,
                                sceneRight: sceneBtn ? sceneBtn.getBoundingClientRect().right : -1,
                                chatBottom: chatInput ? chatInput.getBoundingClientRect().bottom : -1,
                                tabsBottom: tabs ? tabs.getBoundingClientRect().bottom : -1,
                                rxStripBottom: rxStrip ? rxStrip.getBoundingClientRect().bottom : -1,
                                badgeFullDisplay: badgeFull ? getComputedStyle(badgeFull).display : 'missing',
                            };
                        }"""
                    )
                    assert geom["docSw"] <= geom["iw"], f"{vw}x{vh}: {geom}"
                    assert geom["moreRight"] <= geom["iw"] + 1, f"{vw}x{vh}: {geom}"
                    assert geom["reloadRight"] <= geom["iw"] + 1, f"{vw}x{vh}: {geom}"
                    assert geom["sceneRight"] <= geom["iw"] + 1, f"{vw}x{vh}: {geom}"
                    assert geom["chatBottom"] <= geom["ih"] + 1, f"{vw}x{vh}: {geom}"
                    assert geom["tabsBottom"] <= geom["ih"] + 1, f"{vw}x{vh}: {geom}"
                    assert geom["rxStripBottom"] > 0 and geom["rxStripBottom"] <= geom["ih"] + 1, f"{vw}x{vh}: {geom}"
                    if vw == 1536:
                        assert geom["badgeFullDisplay"] == "none", geom
                finally:
                    context.close()
        finally:
            browser.close()


def test_sender_telemetry_auth_tenant_isolation_and_platform_metrics(isolated_server):
    """Verify /api/camera/sender-telemetry auth, tenant isolation, host-info inclusion, and 3-platform get_state() metrics."""
    _base_url, app = isolated_server
    ext = {"REMOTE_ADDR": "203.0.113.55"}

    anon = app.test_client()
    assert anon.get("/api/camera/sender-telemetry?cam=1", environ_base=ext).status_code in (401, 403)
    assert anon.post("/api/camera/sender-telemetry?cam=1", json={"helper_version": "v6"}, environ_base=ext).status_code in (401, 403)

    cam_tok = live_commerce_server.get_studio_cam_token()
    r_post = anon.post(
        f"/api/camera/sender-telemetry?cam=1&cam_token={cam_tok}",
        json={
            "client_page": "mobile_cam",
            "helper_version": "v6",
            "capture_width": 1280,
            "capture_height": 720,
            "send_width": 1280,
            "send_height": 720,
            "send_fps": 29.5,
            "send_kbps": 2450.2,
            "codec": "H264",
            "quality_limitation_reason": "none",
            "transport": "TURN-UDP",
            "rtt_ms": 28.4,
            "anti_blur_enabled": True,
        },
        environ_base=ext,
    )
    assert r_post.status_code == 200, r_post.get_data(as_text=True)

    r_get = anon.get(f"/api/camera/sender-telemetry?cam=1&cam_token={cam_tok}", environ_base=ext)
    assert r_get.status_code == 200
    d_root = r_get.get_json()
    assert d_root["fresh"] is True
    assert d_root["telemetry"]["helper_version"] == "v6"
    assert d_root["telemetry"]["send_fps"] == 29.5
    assert d_root["telemetry"]["transport"] == "TURN-UDP"

    adm = app.test_client()
    _login_admin(adm)
    r_hi = adm.get("/api/camera/host-info")
    assert r_hi.status_code == 200
    hi_st = r_hi.get_json()["cameras"]["1"]["sender_telemetry"]
    assert hi_st and hi_st["fresh"] is True and hi_st["helper_version"] == "v6"

    t_res = database.create_studio_user(
        username="tel_iso_guest",
        email="tel_iso@example.com",
        password="SellerPassword123!",
        display_name="격리테스트",
        phone="010-4444-5555",
        tenant_slug="teliso",
        require_slug=True,
    )
    assert t_res.get("ok"), t_res
    t_uid = t_res.get("user_id") or (t_res.get("user") or {}).get("id")
    assert tenant_provisioning.provision_tenant_for_user(t_uid, base_dir=tenant_provisioning.PROJECT_ROOT).get("ok")

    t_client = app.test_client()
    with t_client.session_transaction() as sess:
        sess["studio_user_id"] = t_uid
        sess["studio_role"] = "SELLER"
        sess["studio_username"] = "tel_iso_guest"
        sess["studio_tenant_slug"] = "teliso"
        sess["_csrf_token"] = "csrf-tel-ok"

    r_tget = t_client.get("/teliso/obs/api/camera/sender-telemetry?cam=1")
    assert r_tget.status_code == 200
    assert r_tget.get_json()["fresh"] is False
    assert r_tget.get_json()["telemetry"] is None

    # /api/camera/video-profile auth, tenant isolation, and inclusion in host-info & sender-telemetry
    anon2 = app.test_client()
    assert anon2.get("/api/camera/video-profile?cam=1", environ_base=ext).status_code in (401, 403)
    assert anon2.post("/api/camera/video-profile?cam=1", json={"video_profile": "fps30_540p"}, environ_base=ext).status_code in (401, 403)
    r_vp = adm.post("/api/camera/video-profile", json={"cam": 1, "video_profile": "fps30_540p"})
    assert r_vp.status_code == 200 and r_vp.get_json()["video_profile"] == "fps30_540p"
    assert adm.get("/api/camera/host-info").get_json()["cameras"]["1"]["video_profile"] == "fps30_540p"
    r_st_vp = anon.get(f"/api/camera/sender-telemetry?cam=1&cam_token={cam_tok}", environ_base=ext)
    assert r_st_vp.status_code == 200 and r_st_vp.get_json()["video_profile"] == "fps30_540p"
    assert t_client.get("/teliso/obs/api/camera/video-profile?cam=1").get_json()["video_profile"] == "hd720"
    # Restore root to hd720
    adm.post("/api/camera/video-profile", json={"cam": 1, "video_profile": "hd720"})

    for streamer in (
        live_commerce_server.youtube_direct_streamer,
        live_commerce_server.tiktok_direct_streamer,
        live_commerce_server.instagram_direct_streamer,
    ):
        st = streamer.get_state()
        assert "rtmp_bytes_sent_total_mb" in st
        assert "rtmp_send_block_max_ms" in st
        assert "ffmpeg_telemetry" in st
        assert "rtmp_uplink_kbps" in st


def test_studio_live_rx_strip_and_2zone_telemetry_e2e(isolated_server):
    """Real Playwright E2E verifying:
    - #monitorLiveRxStrip below #viewportBox shows real 1280x720, positive FPS, speed, and transport
    - Clicking #monitorLiveRxStrip opens 방송진단 -> 영상지연진단
    - Section 1 displays BOTH phone sender telemetry (host_mobile, v6, 1280x720) and Studio receiver metrics + 60s rollup
    - Section 2 renders YouTube, TikTok, Instagram cards and copyVideoTelemetryReport() emits structured Korean text
    """
    base_url, _ = isolated_server
    user_res = database.create_studio_user(
        username="tel_e2e_owner",
        email="tel_e2e@example.com",
        password="SellerPassword123!",
        display_name="계측 E2E",
        phone="010-7777-8888",
        tenant_slug="guest1",
        require_slug=True,
    )
    assert user_res.get("ok"), user_res
    uid = user_res.get("user_id") or (user_res.get("user") or {}).get("id")
    assert tenant_provisioning.provision_tenant_for_user(uid, base_dir=tenant_provisioning.PROJECT_ROOT).get("ok")

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=["--autoplay-policy=no-user-gesture-required"])
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        studio_page = context.new_page()
        mobile_page = context.new_page()
        studio_errors, mobile_errors = [], []
        studio_page.on("pageerror", lambda e: studio_errors.append(str(e)))
        mobile_page.on("pageerror", lambda e: mobile_errors.append(str(e)))
        try:
            studio_page.goto(f"{base_url}/auth/login", wait_until="domcontentloaded")
            studio_page.fill('input[name="login_id"], #login_id', "tel_e2e_owner")
            studio_page.fill('input[name="password"], #password', "SellerPassword123!")
            with studio_page.expect_navigation(wait_until="domcontentloaded"):
                studio_page.click('button[type="submit"]')

            studio_page.goto(f"{base_url}/guest1/obs/live-studio", wait_until="domcontentloaded")
            studio_page.wait_for_selector("#monitorLiveRxStrip", timeout=10000)

            mobile_page.add_init_script(_fake_landscape_hal_init_script())
            mobile_page.goto(f"{base_url}/guest1/obs/host/mobile", wait_until="domcontentloaded")
            mobile_page.wait_for_selector("#btnMobileHostCamToggle", timeout=10000)
            mobile_page.click("#btnMobileHostCamToggle")

            studio_page.wait_for_function(
                """() => {
                    const resEl = document.getElementById('rxStripResVal');
                    const fpsEl = document.getElementById('rxStripFpsVal');
                    const spdEl = document.getElementById('rxStripSpeedVal');
                    const tel = window.__getStudioVideoTelemetry ? window.__getStudioVideoTelemetry() : null;
                    const fpsM = fpsEl ? fpsEl.innerText.match(/([\\d.]+)\\s*FPS/) : null;
                    return resEl && resEl.innerText === '1280×720'
                        && fpsM && Number(fpsM[1]) > 5
                        && spdEl && /Mbps|KB\\/s/.test(spdEl.innerText)
                        && tel && tel.tx && tel.tx.fresh && tel.tx.helper_version === 'v12';
                }""",
                timeout=18000,
            )

            studio_page.click("#monitorLiveRxStrip")
            studio_page.wait_for_selector("#diagSecMobileToStudio", state="visible", timeout=5000)
            studio_page.wait_for_selector("#diagSecStudioToPlatforms", state="visible", timeout=5000)

            diag_check = studio_page.evaluate(
                """async () => {
                    const txVer = document.getElementById('diagTxVersion')?.innerText || '';
                    const txCap = document.getElementById('diagTxCaptureRes')?.innerText || '';
                    const rxRes = document.getElementById('diagRxRes')?.innerText || '';
                    const rxFps = document.getElementById('diagRxFps')?.innerText || '';
                    const diagTxPeers = document.getElementById('diagTxPeers')?.innerText || '';
                    const diagRxLowLatency = document.getElementById('diagRxLowLatency')?.innerText || '';
                    const rollFps = document.getElementById('diagRoll60Fps')?.innerText || '';
                    const ytCard = !!document.getElementById('diagPlatCardYt');
                    const ttCard = !!document.getElementById('diagPlatCardTt');
                    const igCard = !!document.getElementById('diagPlatCardIg');
                    const codecVal = document.getElementById('studioWebRtcCodecSelect')?.value || '';
                    const tel = window.__getStudioVideoTelemetry ? window.__getStudioVideoTelemetry() : null;
                    const report = await window.copyVideoTelemetryReport();
                    return { txVer, txCap, rxRes, rxFps, diagTxPeers, diagRxLowLatency, rollFps, ytCard, ttCard, igCard, codecVal, rollMaxFps: tel && tel.roll60 && tel.roll60.fps ? tel.roll60.fps.max : null, report };
                }"""
            )
            assert "host_mobile" in diag_check["txVer"] and "v12" in diag_check["txVer"], diag_check
            assert "개" in diag_check["diagTxPeers"], diag_check
            assert "0ms" in diag_check["diagRxLowLatency"] or "기본 버퍼" in diag_check["diagRxLowLatency"], diag_check
            assert diag_check["codecVal"] == "vp8", diag_check
            assert diag_check["rollMaxFps"] is None or diag_check["rollMaxFps"] <= 120, diag_check
            assert "1280×720" in diag_check["txCap"], diag_check
            assert diag_check["rxRes"] == "1280×720", diag_check
            assert "FPS" in diag_check["rxFps"], diag_check
            assert "최저" in diag_check["rollFps"], diag_check
            assert diag_check["ytCard"] and diag_check["ttCard"] and diag_check["igCard"], diag_check
            assert "① 모바일 폰 → OBS 스튜디오" in diag_check["report"], diag_check
            assert "② OBS 스튜디오 → 플랫폼" in diag_check["report"], diag_check

            # Verify 1-click codec switch VP8 -> VP9 -> H.264 -> VP8 reconnects cleanly
            studio_page.evaluate("() => window.setStudioWebRtcCodecPref('vp9')")
            studio_page.wait_for_function(
                "() => { const s = window.__getStudioVideoTelemetry && window.__getStudioVideoTelemetry(); return s && s.codecPref === 'vp9' && s.rx && s.rx.width === 1280; }",
                timeout=15000,
            )
            studio_page.evaluate("() => window.setStudioWebRtcCodecPref('h264')")
            studio_page.wait_for_function(
                "() => { const s = window.__getStudioVideoTelemetry && window.__getStudioVideoTelemetry(); return s && s.codecPref === 'h264' && s.rx && s.rx.width === 1280; }",
                timeout=15000,
            )
            studio_page.evaluate("() => window.setStudioWebRtcCodecPref('vp8')")
            studio_page.wait_for_function(
                "() => { const s = window.__getStudioVideoTelemetry && window.__getStudioVideoTelemetry(); return s && s.codecPref === 'vp8' && s.rx && s.rx.width === 1280; }",
                timeout=15000,
            )

            # Verify seamless 30FPS resolution preset scaling (hd720 -> fps30_540p -> hd720)
            studio_page.evaluate("() => window.setStudioWebRtcVideoProfile('fps30_540p')")
            studio_page.wait_for_function(
                "() => { const s = window.__getStudioVideoTelemetry && window.__getStudioVideoTelemetry(); return s && s.videoProfile === 'fps30_540p' && s.rx && s.rx.width > 0 && s.rx.width < 1280; }",
                timeout=15000,
            )
            studio_page.evaluate("() => window.setStudioWebRtcVideoProfile('hd720')")
            studio_page.wait_for_function(
                "() => { const s = window.__getStudioVideoTelemetry && window.__getStudioVideoTelemetry(); return s && s.videoProfile === 'hd720' && s.rx && s.rx.width === 1280; }",
                timeout=15000,
            )
            assert studio_errors == [], f"studio pageerrors: {studio_errors}"
            assert mobile_errors == [], f"mobile pageerrors: {mobile_errors}"
        finally:
            context.close()
            browser.close()
