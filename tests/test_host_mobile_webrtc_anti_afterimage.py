# -*- coding: utf-8 -*-
"""
모바일 호스트(host_mobile.html) 잔상 방지 · 720p 30FPS · WebRTC + TURN(coturn) 송출 및
스튜디오(unified_studio_obs.js) 자동 WebRTC 업그레이드 재시도 검증 테스트
"""

import os
import re
import subprocess
import tempfile

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
HOST_MOBILE_PATH = os.path.join(ROOT_DIR, "templates", "host_mobile.html")
STUDIO_JS_PATH = os.path.join(ROOT_DIR, "static", "js", "unified_studio_obs.js")
STUDIO_HTML_PATH = os.path.join(ROOT_DIR, "templates", "unified_studio.html")


def _read(path: str) -> str:
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def test_host_mobile_has_webrtc_turn_anti_blur_and_hd_30fps_pipeline():
    html = _read(HOST_MOBILE_PATH)

    required_tokens = (
        "/static/js/webrtc_motion_helper.js",
        'id="btnMobileHostAntiBlur"',
        "applyMotionHint",
        "preferH264OnPeer",
        "applyAntiBlurSenderParams",
        "applyAntiBlurCameraConstraints",
        "obsUrl('/api/camera/webrtc/ice-config')",
        "obsUrl('/api/camera/webrtc/offers?cam=1')",
        "obsUrl('/api/camera/webrtc/answer?cam=1')",
        "maxDim = 640",
        "'image/jpeg', 0.65",
        "HOST_MAX_FRAME_IN_FLIGHT = 1",
        "HOST_FALLBACK_FRAME_INTERVAL_MS = 45",
        "HOST_WEBRTC_KEEPALIVE_INTERVAL_MS = 5000",
        "hostWebRtcNegotiatingUntil",
        "vTrans.direction = 'sendonly'",
        "ensureHostWebRtcPortraitOrientation",
        "frameRate: { ideal: 30, max: 30 }",
        "credentials: 'same-origin'",
        "X-CSRF-Token",
    )
    for tok in required_tokens:
        assert tok in html, f"Missing expected token in host_mobile.html: {tok}"

    # 기존 구버전 저화질·저프레임 잔재 제거 확인
    assert "maxDim = 540" not in html
    assert "'image/jpeg', 0.58" not in html
    # AudioWorklet 마이크 캡처 유지 확인
    assert "audioWorklet.addModule" in html
    assert "mic-worklet.js" in html


def test_host_mobile_inline_scripts_pass_node_syntax_check():
    html = _read(HOST_MOBILE_PATH)
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, flags=re.DOTALL | re.IGNORECASE)
    assert scripts, "No inline <script> blocks found in host_mobile.html"

    for idx, script in enumerate(scripts):
        sanitized = re.sub(r"\{\{.*?\}\}", '""', script, flags=re.DOTALL)
        sanitized = re.sub(r"\{%.*?%\}", "", sanitized, flags=re.DOTALL)
        with tempfile.NamedTemporaryFile("w", suffix=f"_mh_{idx}.js", encoding="utf-8", delete=False) as tf:
            tf.write(sanitized)
            tmp_path = tf.name
        try:
            proc = subprocess.run(["node", "--check", tmp_path], capture_output=True, text=True)
            assert proc.returncode == 0, f"JS syntax error in inline script #{idx}: {proc.stderr}"
        finally:
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def test_studio_auto_webrtc_retry_and_cache_buster():
    studio_js = _read(STUDIO_JS_PATH)
    assert "lastStudioWebRtcAutoRetryTs" in studio_js
    assert "connectStudioMobileWebRtc();" in studio_js
    assert "12000" in studio_js

    proc = subprocess.run(["node", "--check", STUDIO_JS_PATH], capture_output=True, text=True)
    assert proc.returncode == 0, f"JS syntax error in unified_studio_obs.js: {proc.stderr}"

    studio_html = _read(STUDIO_HTML_PATH)
    assert "unified_studio_obs.js?v=20261230t" in studio_html
    assert "studioWebRtcPrevJbDelaySec" in studio_js
    assert "studioWebRtcPrevJbEmitted" in studio_js
    assert "_flushStudioWebRtcVideoBuffer" in studio_js
    assert 'id="rxStripLatencyVal"' in studio_html
    assert 'value="ultra_low_latency"' in studio_html
    assert 'id="diagTxPeers"' in studio_html
    assert 'id="diagRxLowLatency"' in studio_html
    assert "applyLowLatencyReceiverHints" in studio_js
    assert "studioWebRtcHighJbStreak" in studio_js
    host_html = _read(os.path.join(ROOT_DIR, "templates", "host_mobile.html"))
    assert "isSameRoleReplace" in host_html
    assert "webrtc_motion_helper.js?v=10" in host_html
    assert "if (hostWebRtcConnectedCount > 0)" in host_html
    assert "if (isLocalCameraActive && hostViewMode !== 'MONITOR')" in host_html
    assert "applyVideoProfileCaptureConstraints" in host_html
    prompter_html = _read(os.path.join(ROOT_DIR, "templates", "host_prompter.html"))
    assert "webrtc_motion_helper.js?v=1" in prompter_html


def test_nonblocking_ssl_server_avoids_accept_thread_blocking():
    srv_src = _read(os.path.join(ROOT_DIR, "live_commerce_server.py"))
    assert "def _create_nonblocking_ssl_wsgi_server(" in srv_src
    assert "do_handshake_on_connect=False" in srv_src
    assert "request.do_handshake()" in srv_src
    assert "request_queue_size = 128" in srv_src


def test_zero_fps_freeze_guards_present():
    beauty_js = _read(os.path.join(ROOT_DIR, "static", "js", "studio_beauty_filter.js"))
    assert "aiCanvas" in beauty_js
    assert "imgSrcKey" in beauty_js
    assert "isMjpegStreamImg" in beauty_js
    assert "slowInferStreak" in beauty_js

    obs_js = _read(STUDIO_JS_PATH)
    assert "let settled = false;" in obs_js
    assert "after_seq=" in obs_js
    assert "scheduleNext(nextDelayMs)" in obs_js
    assert "/api/camera/stream" not in obs_js
    assert "requestImmediateStudioFramePump" in obs_js
    assert "new MediaStream([event.track])" in obs_js

    hm_html = _read(HOST_MOBILE_PATH)
    assert "isNegotiating ? 250" in hm_html
    assert "vTrans.direction = 'sendonly'" in hm_html
    assert "vTrans.sender.setStreams(outboundStream)" in hm_html
    assert "intervalMs: 8000" in hm_html
    assert hm_html.index("pc.setRemoteDescription(new RTCSessionDescription(offerSdp))") < hm_html.index("vTrans.sender.replaceTrack(mainVTrack)")
