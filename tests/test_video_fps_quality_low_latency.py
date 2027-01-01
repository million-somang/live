# -*- coding: utf-8 -*-
"""
720p 30FPS 원본 화질·초저지연 파이프라인 최적화 검증 테스트:
- 화이트 보정 기본값 OFF(원본 색감 + CPU 부하 0%)
- mobile_cam.html / remote_cam.html 병렬 파이프라이닝(MAX_IN_FLIGHT = 3), 30FPS, Q=0.86, WebRTC 4Mbps
- unified_studio_obs.js RTMP 비동기 병렬 송출(MAX_RTMP_IN_FLIGHT = 2, seq 전달, Q=0.88)
- YouTubeDirectStreamer.update_frame 역순 seq 드롭 가드
- build_server_composite_frame Zero-Reencode Fast-Path & 오버레이 합성 Q=88, subsampling=0
- _compositor_loop Condition 즉시 깨우기 (고정 sleep 폴링 제거)
"""

import inspect
import io
import os
import shutil
import subprocess
import sys

from PIL import Image

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

import live_commerce_server


def _make_jpeg(size=(720, 1280), color=(30, 110, 220), quality=86) -> bytes:
    im = Image.new("RGB", size, color)
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=quality)
    return buf.getvalue()


def test_white_balance_defaults_to_off_for_original_color_and_zero_cpu():
    assert live_commerce_server.DEFAULT_CAMERA_COLOR_PROFILE["enabled"] is False
    assert live_commerce_server.DEFAULT_CAMERA_COLOR_PROFILE["preset"] == "off"

    with open(os.path.join(ROOT_DIR, "static", "js", "prism_white_balance.js"), "r", encoding="utf-8") as fp:
        wb_js = fp.read()
    assert "enabled: false" in wb_js
    assert "preset: 'off'" in wb_js

    node_bin = shutil.which("node")
    if node_bin:
        for rel in ("static/js/prism_white_balance.js", "static/js/unified_studio_obs.js"):
            p = os.path.join(ROOT_DIR, *rel.split("/"))
            proc = subprocess.run([node_bin, "--check", p], capture_output=True, text=True)
            assert proc.returncode == 0, f"JS syntax error ({rel}): {proc.stderr or proc.stdout}"


def test_mobile_and_remote_cam_pipelining_quality_and_webrtc_bitrate():
    with open(os.path.join(ROOT_DIR, "static", "js", "webrtc_motion_helper.js"), "r", encoding="utf-8") as fp:
        helper_js = fp.read()
    assert "enabled ? 3500000 : 2800000" in helper_js
    assert "enabled ? 4500000 : 3800000" in helper_js
    assert "minBitrate =" not in helper_js
    assert "maxFramerate: 30" in helper_js
    assert "params.encodings[0].maxFramerate = cfg.maxFramerate;" in helper_js
    assert "degradationPreference: 'maintain-resolution'" in helper_js
    assert "degradationPreference: 'maintain-framerate'" in helper_js
    assert "params.degradationPreference = cfg.degradationPreference;" in helper_js

    with open(os.path.join(ROOT_DIR, "templates", "remote_cam.html"), "r", encoding="utf-8") as fp:
        rc = fp.read()
    assert "const MAX_IN_FLIGHT = 3;" in rc
    assert "const minIntervalMs = 33;" in rc
    assert "const maxDim = isHighQuality ? 1280 : 854;" in rc
    assert "const quality = isHighQuality ? 0.86 : 0.80;" in rc
    assert "webrtc_motion_helper.js?v=12" in rc
    assert "applyVideoProfileCaptureConstraints" in rc
    assert "isSameRoleReplace" in rc
    assert "LiveBridgeWebRtcHelper.applyAntiBlurSenderParams" in rc
    assert "frameRate: { min: 24, ideal: 30, max: 30 }" in rc
    assert "prism_white_balance.js?v=2" in rc
    assert "camColorProcessor" not in rc and "remoteColorProcessor.isActive()" in rc

    with open(os.path.join(ROOT_DIR, "templates", "mobile_cam.html"), "r", encoding="utf-8") as fp:
        mc = fp.read()
    assert "const MAX_IN_FLIGHT = 3;" in mc
    assert "IS_TUNNEL_HOST ? 0.74 : 0.86" in mc
    assert "webrtc_motion_helper.js?v=12" in mc
    assert "applyVideoProfileCaptureConstraints" in mc
    assert "isSingleRolePrefix" in mc
    assert "LiveBridgeWebRtcHelper.applyAntiBlurSenderParams" in mc
    assert "prism_white_balance.js?v=2" in mc
    assert "camColorProcessor.isActive()" in mc


def test_studio_obs_rtmp_nonblocking_pipelining_and_high_quality():
    with open(os.path.join(ROOT_DIR, "static", "js", "unified_studio_obs.js"), "r", encoding="utf-8") as fp:
        obs_js = fp.read()
    assert "const MAX_RTMP_IN_FLIGHT = 2;" in obs_js
    assert "ytCompositeCanvas.toBlob(resolve, 'image/jpeg', 0.88)" in obs_js
    assert "/api/youtube/rtmp/frame?seq=${seq}" in obs_js
    assert "ytRtmpInFlight < MAX_RTMP_IN_FLIGHT" in obs_js


def test_update_frame_drops_stale_out_of_order_seq():
    streamer = live_commerce_server.YouTubeDirectStreamer(tenant_slug="seq-test")
    assert streamer.video_bitrate_kbps == 5000
    f1 = _make_jpeg((320, 240), (10, 20, 30))
    f2 = _make_jpeg((320, 240), (200, 10, 10))
    f3 = _make_jpeg((320, 240), (10, 200, 10))

    assert streamer.update_frame(f1, seq=30) is True
    assert streamer.latest_composite_frame == f1
    # 역순으로 뒤늦게 도착한 seq=28 드롭
    assert streamer.update_frame(f2, seq=28) is False
    assert streamer.latest_composite_frame == f1
    # 최신 seq=31 정상 수락
    assert streamer.update_frame(f3, seq=31) is True
    assert streamer.latest_composite_frame == f3


def test_compositor_zero_reencode_fast_path_and_event_wakeup():
    streamer = live_commerce_server.YouTubeDirectStreamer(tenant_slug="fastpath-test")
    streamer.width = 720
    streamer.height = 1280
    streamer.latest_overlay_rgba = None
    streamer.burnin_timecode = False

    exact_jpeg = _make_jpeg((720, 1280), (45, 95, 185), quality=86)
    with live_commerce_server._bind_tenant_runtime_context("fastpath-test", None):
        with live_commerce_server.latest_camera_lock:
            live_commerce_server.camera_channels[1]["frame"] = exact_jpeg
            live_commerce_server.camera_channels[1]["timestamp"] = 9999999999.0
        out = streamer.build_server_composite_frame()
        # 무손실 원본 바이트 직통 전달 확인
        assert out is exact_jpeg

        # 오버레이가 있으면 quality=88, subsampling=0 고화질 재합성
        streamer.latest_overlay_rgba = Image.new("RGBA", (720, 1280), (0, 0, 0, 0))
        out_ov = streamer.build_server_composite_frame()
        assert out_ov is not None and out_ov is not exact_jpeg
        assert out_ov.startswith(b"\xff\xd8\xff")
        assert len(out_ov) > 0

    src_comp = inspect.getsource(live_commerce_server.YouTubeDirectStreamer.build_server_composite_frame)
    assert "quality=88, subsampling=0" in src_comp

    src_loop = inspect.getsource(live_commerce_server.YouTubeDirectStreamer._compositor_loop)
    assert "latest_camera_cond.wait(" in src_loop
