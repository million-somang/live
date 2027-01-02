"""
Verification suite for the 6-item Video Quality, Sharpness, Color & Latency Pack:
1. FFmpeg BT.709 color normalization, Full->TV range, libx264 aq-mode=2 & VUI tags, h264_annexb_passthrough nobuffer/low_delay.
2. Mobile Audio 24kHz IMA-ADPCM JS<->Python round-trip (compression <= 14%, correlation > 0.95, < 5ms decode), API backward compat.
3. Mobile Camera ISP mini toolbar (hidden on 0 caps, zoom/EV/AF-AE lock/torch constraints, reset on bindTrack/unbind).
4. WebGL 5-tap CAS sharpening & AWB temporal smoothing (saturation exclusion, deadband, EMA 0.10, slew clamp).
5. WebCodecs 1st priority & low-latency flush (49152 B / 60 ms) + Annex-B mismatch guard + probe wait.
6. Hard invariants: host_prompter.html webrtc_motion_helper.js?v=1, DEFAULT_CAMERA_COLOR_PROFILE untouched.
"""

import array
import json
import math
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import live_commerce_server as srv


def _read(rel):
    return (ROOT / rel).read_text(encoding="utf-8")


def _pearson(xs, ys):
    n = min(len(xs), len(ys))
    assert n > 0
    mx = sum(xs[:n]) / n
    my = sum(ys[:n]) / n
    num = sum((xs[i] - mx) * (ys[i] - my) for i in range(n))
    dx = math.sqrt(sum((xs[i] - mx) ** 2 for i in range(n)))
    dy = math.sqrt(sum((ys[i] - my) ** 2 for i in range(n)))
    if dx == 0 or dy == 0:
        return 0.0
    return num / (dx * dy)


# ---------------------------------------------------------------------------
# 1. FFmpeg BT.709 / libx264 / h264_annexb_passthrough
# ---------------------------------------------------------------------------
def test_ffmpeg_bt709_and_low_delay_flags():
    streamer = srv.YouTubeDirectStreamer()
    streamer.width = 720
    streamer.height = 1280
    streamer.fps = 30
    streamer.sharpen = True
    streamer.keyframe_interval_sec = 2

    # h264_annexb_passthrough
    streamer.input_mode = "h264_annexb_passthrough"
    cmd_annexb = streamer._build_ffmpeg_cmd(
        ffmpeg_exe="ffmpeg",
        audio_port=12345,
        rtmp_output_args=["-f", "flv", "rtmp://example/live"],
        v_bitrate="2000k",
        v_bufsize="4000k",
        a_bitrate="160k",
        gop_size=60,
        video_codec_args=[],
    )
    assert "+genpts" in cmd_annexb
    idx_flags = cmd_annexb.index("-flags")
    assert cmd_annexb[idx_flags + 1] == "low_delay"
    assert cmd_annexb[cmd_annexb.index("-c:v") + 1] == "copy"

    # server_mjpeg BT.709 + Full->TV
    streamer.input_mode = "server_mjpeg"
    cmd_mjpeg = streamer._build_ffmpeg_cmd(
        ffmpeg_exe="ffmpeg",
        audio_port=12345,
        rtmp_output_args=["-f", "flv", "rtmp://example/live"],
        v_bitrate="2000k",
        v_bufsize="4000k",
        a_bitrate="160k",
        gop_size=60,
        video_codec_args=["-c:v", "libx264"],
    )
    vf_val = cmd_mjpeg[cmd_mjpeg.index("-vf") + 1]
    assert "scale=720:1280:flags=lanczos:in_range=full:out_range=tv:out_color_matrix=bt709" in vf_val
    assert "unsharp=5:5:0.35:5:5:0.0" in vf_val
    assert "format=yuv420p" in vf_val
    assert cmd_mjpeg[cmd_mjpeg.index("-colorspace") + 1] == "bt709"
    assert cmd_mjpeg[cmd_mjpeg.index("-color_primaries") + 1] == "bt709"
    assert cmd_mjpeg[cmd_mjpeg.index("-color_trc") + 1] == "bt709"
    assert cmd_mjpeg[cmd_mjpeg.index("-color_range") + 1] == "tv"

    # libx264 params include aq-mode=2 and bt709 VUI
    src = _read("live_commerce_server.py")
    assert "aq-mode=2:colorprim=bt709:transfer=bt709:colormatrix=bt709" in src


# ---------------------------------------------------------------------------
# 2. 24kHz IMA-ADPCM JS <-> Python Round-Trip & API Compatibility
# ---------------------------------------------------------------------------
def test_ima_adpcm_24k_js_to_python_round_trip():
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("Node.js not available")

    sample_rate = 48000
    n_samples = 7680  # 160ms @ 48kHz
    samples = []
    for i in range(n_samples):
        t = i / sample_rate
        # Dual tone: 440Hz + 1000Hz voice-band mix
        v = 0.45 * math.sin(2 * math.pi * 440.0 * t) + 0.35 * math.sin(2 * math.pi * 1000.0 * t)
        samples.append(max(-32768, min(32767, int(v * 20000))))

    # Test both even chunk (7680) and odd-n24 chunk (7682 -> 3841 24kHz samples)
    for label, s_list in [("even", samples), ("odd_n24", samples + [samples[-1], samples[-1]])]:
        pcm_bytes = array.array("h", s_list).tobytes()
        js_script = (
            "const fs = require('fs');"
            "const codec = require(" + json.dumps(str(ROOT / "static" / "js" / "mobile_audio_codec.js")) + ");"
            "const enc = codec.createImaAdpcm24kEncoder();"
            "const buf = fs.readFileSync(0);"
            "const pcm = new Int16Array(buf.buffer, buf.byteOffset, buf.byteLength / 2);"
            "const c1 = enc.encodePcm48k(pcm);"
            "const c2 = enc.encodePcm48k(pcm);"
            "process.stdout.write(JSON.stringify({"
            "c1: Buffer.from(c1).toString('base64'),"
            "c2: Buffer.from(c2).toString('base64'),"
            "ratio: c1.byteLength / buf.byteLength"
            "}));"
        )
        proc = subprocess.run(
            [node_bin, "-e", js_script],
            input=pcm_bytes,
            capture_output=True,
            timeout=10,
            check=True,
        )
        res = json.loads(proc.stdout.decode("utf-8"))
        import base64

        c1 = base64.b64decode(res["c1"])
        c2 = base64.b64decode(res["c2"])
        assert c1[:2] == b"IA", f"{label}: missing IA header"
        assert res["ratio"] <= 0.14, f"{label}: ratio too high {res['ratio']:.4f}"

        t0 = time.perf_counter()
        dec1 = srv.decode_ima_adpcm_24k_to_pcm48k(c1)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        assert elapsed_ms < 5.0, f"{label}: decode took {elapsed_ms:.2f}ms (>= 5ms)"
        assert len(dec1) == len(pcm_bytes), f"{label}: len mismatch {len(dec1)} != {len(pcm_bytes)}"

        # Second chunk (self-decoding even if first chunk dropped)
        dec2 = srv.decode_ima_adpcm_24k_to_pcm48k(c2)
        assert len(dec2) == len(pcm_bytes)

        orig_arr = array.array("h")
        orig_arr.frombytes(pcm_bytes)
        dec1_arr = array.array("h")
        dec1_arr.frombytes(dec1)
        dec2_arr = array.array("h")
        dec2_arr.frombytes(dec2)

        corr1 = _pearson(orig_arr, dec1_arr)
        corr2 = _pearson(orig_arr, dec2_arr)
        assert corr1 > 0.95, f"{label}: chunk1 correlation {corr1:.4f}"
        assert corr2 > 0.95, f"{label}: chunk2 correlation {corr2:.4f}"


def test_audio_upload_api_adpcm_and_raw_compat():
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("Node.js not available")

    sample_rate = 48000
    samples = [int(math.sin(2 * math.pi * 440 * i / sample_rate) * 12000) for i in range(3840)]
    pcm_bytes = array.array("h", samples).tobytes()
    js_script = (
        "const fs = require('fs');"
        "const codec = require(" + json.dumps(str(ROOT / "static" / "js" / "mobile_audio_codec.js")) + ");"
        "const buf = fs.readFileSync(0);"
        "const pcm = new Int16Array(buf.buffer, buf.byteOffset, buf.byteLength / 2);"
        "const out = codec.createImaAdpcm24kEncoder().encodePcm48k(pcm);"
        "process.stdout.write(Buffer.from(out));"
    )
    adpcm_bytes = subprocess.run(
        [node_bin, "-e", js_script], input=pcm_bytes, capture_output=True, timeout=10, check=True
    ).stdout

    captured = []
    cam_tok = srv.get_studio_cam_token()
    with srv.app.test_client() as client:
        with patch.object(srv.YouTubeDirectStreamer, "push_audio_pcm", side_effect=lambda data, **kw: captured.append((data, kw))):
            # ADPCM path
            r1 = client.post(
                f"/api/camera/audio?sr=48000&src=mobile_host&cam=1&seq=1&enc=ima_adpcm_24k&cam_token={cam_tok}",
                data=adpcm_bytes,
                content_type="application/octet-stream",
            )
            assert r1.status_code == 200
            assert len(captured) == 1
            assert len(captured[0][0]) == len(pcm_bytes)

            # Corrupt ADPCM -> 400
            r_bad = client.post(
                f"/api/camera/audio?sr=48000&src=mobile_host&cam=1&seq=2&enc=ima_adpcm_24k&cam_token={cam_tok}",
                data=b"BAD!",
                content_type="application/octet-stream",
            )
            assert r_bad.status_code == 400

            # Legacy raw PCM path untouched
            r_raw = client.post(
                f"/api/camera/audio?sr=48000&src=pc&seq=3&cam_token={cam_tok}",
                data=pcm_bytes,
                content_type="application/octet-stream",
            )
            assert r_raw.status_code == 200
            assert len(captured) == 2
            assert captured[1][0] == pcm_bytes


def test_audio_worker_scripts_embed_adpcm_and_parse():
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("Node.js not available")

    cam_worker_src = _read("static/js/cam_audio_worker.js")
    assert "encodeImaAdpcm24k" in cam_worker_src
    assert "ima_adpcm_24k" in cam_worker_src

    cam_tok = srv.get_studio_cam_token()
    with srv.app.test_client() as client:
        resp = client.get(f"/api/camera/audio-worker.js?cam_token={cam_tok}")
        assert resp.status_code == 200
        body = resp.data.decode("utf-8")
        assert "encodeImaAdpcm24k" in body
        assert "ima_adpcm_24k" in body

    # Syntax check both JS files + built worker code
    check_js = (
        "const vm = require('vm');"
        "const fs = require('fs');"
        "const win = {};"
        "const ctx = { window: win, globalThis: win, console: console };"
        "vm.runInNewContext(fs.readFileSync(" + json.dumps(str(ROOT / "static" / "js" / "cam_audio_worker.js")) + ", 'utf8'), ctx);"
        "const src = win.CamAudioWorker.buildWorkerSource({ maxInFlight: 2, packetSamples: 3840, maxBufferSamples: 48000 });"
        "new vm.Script(src);"
    )
    subprocess.run([node_bin, "-e", check_js], check=True, capture_output=True, timeout=10)
    subprocess.run([node_bin, "--check", str(ROOT / "static" / "js" / "mobile_audio_codec.js")], check=True)
    subprocess.run([node_bin, "--check", str(ROOT / "static" / "js" / "mobile_camera_isp.js")], check=True)


# ---------------------------------------------------------------------------
# 3. Mobile Camera ISP Unit Test (Node)
# ---------------------------------------------------------------------------
def test_mobile_camera_isp_unit_logic():
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("Node.js not available")

    js = f"""
    const assert = require('assert');
    const isp = require({json.dumps(str(ROOT / "static" / "js" / "mobile_camera_isp.js"))});

    (async () => {{
      const ctrl = isp.createController({{ position: 'top-right' }});

      // 0 capabilities -> hidden
      const emptyTrack = {{ getCapabilities: () => ({{}}) }};
      ctrl.bindTrack(emptyTrack);
      assert.strictEqual(ctrl.getState().visible, false);
      assert.strictEqual(ctrl.getState().caps.count, 0);

      // Full capabilities
      const applied = [];
      const fullTrack = {{
        getCapabilities: () => ({{
          zoom: {{ min: 1, max: 3, step: 0.1 }},
          exposureCompensation: {{ min: -2, max: 2, step: 0.1 }},
          focusMode: ['continuous', 'manual'],
          exposureMode: ['continuous', 'manual'],
          torch: true
        }}),
        getSettings: () => ({{ zoom: 1, exposureCompensation: 0 }}),
        applyConstraints: (c) => {{ applied.push(c); return Promise.resolve(); }}
      }};
      ctrl.bindTrack(fullTrack);
      const st = ctrl.getState();
      assert.strictEqual(st.visible, true);
      assert.strictEqual(st.caps.count, 4);

      await ctrl.setZoom(2, true);
      await ctrl.setExposure(0.5, true);
      await ctrl.setLocked(true);
      await ctrl.setTorch(true);

      assert.strictEqual(applied.length, 4);
      assert.deepStrictEqual(applied[0], {{ advanced: [{{ zoom: 2 }}] }});
      assert.deepStrictEqual(applied[1], {{ advanced: [{{ exposureCompensation: 0.5 }}] }});
      assert.deepStrictEqual(applied[2], {{ advanced: [{{ focusMode: 'manual', exposureMode: 'manual' }}] }});
      assert.deepStrictEqual(applied[3], {{ advanced: [{{ torch: true }}] }});

      await ctrl.resetAll();
      assert.strictEqual(ctrl.getState().state.zoom, 1);
      assert.strictEqual(ctrl.getState().state.ev, 0);
      assert.strictEqual(ctrl.getState().state.locked, false);
      assert.strictEqual(ctrl.getState().state.torch, false);

      // Switching track resets torch/locked
      await ctrl.setTorch(true);
      await ctrl.setLocked(true);
      ctrl.bindTrack(fullTrack);
      assert.strictEqual(ctrl.getState().state.torch, false);
      assert.strictEqual(ctrl.getState().state.locked, false);

      // Unbind hides UI
      ctrl.unbind();
      assert.strictEqual(ctrl.getState().visible, false);
    }})().catch((e) => {{ console.error(e); process.exit(1); }});
    """
    subprocess.run([node_bin, "-e", js], check=True, capture_output=True, timeout=10)


# ---------------------------------------------------------------------------
# 4. 5-Tap CAS, AWB Smoothing, WebCodecs 1st Priority, Flush Thresholds
# ---------------------------------------------------------------------------
def test_cas_awb_and_webcodecs_priority():
    beauty_js = _read("static/js/studio_beauty_filter.js")
    assert "5-tap Contrast Adaptive Sharpening" in beauty_js
    assert "casDelta" in beauty_js
    assert "skinGuard" in beauty_js
    assert "(maxC - minC) > 115" in beauty_js
    assert "Math.abs(diff) < 0.012" in beauty_js
    assert "Math.max(-0.025, Math.min(0.025, diff * 0.10))" in beauty_js

    enc_js = _read("static/js/studio_adaptive_encoder.js")
    assert "5-tap Contrast Adaptive Sharpening" in enc_js
    assert "casDelta" in enc_js
    assert "49152" in enc_js
    assert "131072" not in enc_js
    assert "}, 60);" in enc_js

    obs_js = _read("static/js/unified_studio_obs.js")
    assert "studioWebCodecsProbePromise" in obs_js
    assert "ensureWebCodecsProbeReady(400)" in obs_js
    assert obs_js.count("await ensureWebCodecsProbeReady(400);") == 4
    assert "do NOT send Matroska chunks into -f h264" in obs_js

    # Verify detectHardwareProfile prioritizes h264_annexb_passthrough over h264_passthrough
    node_bin = shutil.which("node")
    if node_bin:
        js = f"""
        const assert = require('assert');
        const vm = require('vm');
        const fs = require('fs');
        const win = {{
            navigator: {{ hardwareConcurrency: 8, deviceMemory: 16 }},
            MediaRecorder: {{ isTypeSupported: () => true }},
            VideoEncoder: Object.assign(function(){{}}, {{ isConfigSupported: async () => ({{ supported: true }}) }}),
            VideoFrame: function(){{}},
            document: {{
                createElement: () => ({{
                    width: 0, height: 0,
                    getContext: () => ({{
                        getExtension: (n) => n === 'WEBGL_debug_renderer_info' ? {{ UNMASKED_RENDERER_WEBGL: 1 }} : null,
                        getParameter: () => 'ANGLE (NVIDIA GeForce RTX 3060)'
                    }})
                }})
            }}
        }};
        vm.runInNewContext(fs.readFileSync({json.dumps(str(ROOT / "static" / "js" / "studio_adaptive_encoder.js"))}, 'utf8'), {{
            window: win, navigator: win.navigator, MediaRecorder: win.MediaRecorder,
            VideoEncoder: win.VideoEncoder, VideoFrame: win.VideoFrame, document: win.document,
            console
        }});
        const p = win.StudioAdaptiveEncoder.detectHardwareProfile();
        assert.strictEqual(p.tier, 'high');
        assert.strictEqual(p.recommendedInputMode, 'h264_annexb_passthrough');
        """
        subprocess.run([node_bin, "-e", js], check=True, capture_output=True, timeout=10)


# ---------------------------------------------------------------------------
# 5. Template Wiring & Hard Invariants
# ---------------------------------------------------------------------------
def test_mobile_templates_wiring_and_hard_invariants():
    for tpl in ("templates/host_mobile.html", "templates/mobile_cam.html", "templates/remote_cam.html"):
        html = _read(tpl)
        assert "mobile_audio_codec.js?v=1" in html, f"{tpl} missing mobile_audio_codec.js"
        assert "mobile_camera_isp.js?v=1" in html, f"{tpl} missing mobile_camera_isp.js"
        assert "MobileCameraIsp.createController" in html, f"{tpl} not mounting MobileCameraIsp"
        assert "enc=ima_adpcm_24k" in html, f"{tpl} fallback audio upload missing ADPCM"

    # Hard invariant #1: host_prompter.html keeps ?v=1
    prompter = _read("templates/host_prompter.html")
    assert '<script src="/static/js/webrtc_motion_helper.js?v=1"></script>' in prompter

    # Hard invariant #2: DEFAULT_CAMERA_COLOR_PROFILE unchanged
    assert srv.DEFAULT_CAMERA_COLOR_PROFILE["enabled"] is False
    assert srv.DEFAULT_CAMERA_COLOR_PROFILE["preset"] == "off"

    # Cache busters in unified_studio.html
    studio_html = _read("templates/unified_studio.html")
    assert "studio_beauty_filter.js?v=20270102b" in studio_html
    assert "studio_adaptive_encoder.js?v=20270102b" in studio_html
    assert "unified_studio_obs.js?v=20270102c" in studio_html


def test_beauty_raf_render_fps_and_helper_version_check():
    obs_js = _read("static/js/unified_studio_obs.js")
    # Beauty preview loop must drive visible canvas via rAF (not occluded <video> rVFC)
    assert "studioBeautyRenderedFps" in obs_js
    assert "_getEffectiveRenderedFps()" in obs_js
    loop_slice = obs_js.split("function ensureStudioBeautyPreviewLoop()")[1].split("function bindBeautyBeforeAfterButton")[0]
    assert "attachBeautyVideoFrameHook(" not in loop_slice
    assert "(진단창 가림 절전)" in obs_js
    assert "_isRenderedFpsModalOccluded(rxStats)" in obs_js

    # Must NOT have stale hardcoded !== 'v10' warning
    assert "tx.helper_version !== 'v10'" not in obs_js
    assert "global.LiveBridgeWebRtcHelper.version" in obs_js

    node_bin = shutil.which("node")
    if node_bin:
        subprocess.run([node_bin, "--check", str(ROOT / "static" / "js" / "unified_studio_obs.js")], check=True)
