import json
import os
import shutil
import socket
import struct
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

import live_commerce_server as srv


def _find_free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_default_camera_color_profile_untouched():
    prof = srv.DEFAULT_CAMERA_COLOR_PROFILE
    assert prof.get("enabled") is False
    assert prof.get("preset") == "off"


def test_rtmp_input_mode_helpers():
    assert srv._normalize_rtmp_input_mode("h264_annexb_passthrough") == "h264_annexb_passthrough"
    assert srv._normalize_rtmp_input_mode("h264_passthrough") == "h264_passthrough"
    assert srv._normalize_rtmp_input_mode("unknown") == "server_mjpeg"
    assert srv._is_h264_passthrough_mode("h264_annexb_passthrough") is True
    assert srv._is_h264_passthrough_mode("h264_passthrough") is True
    assert srv._is_h264_passthrough_mode("server_mjpeg") is False


def test_build_ffmpeg_cmd_h264_annexb_passthrough():
    st = srv.YouTubeDirectStreamer()
    st.input_mode = "h264_annexb_passthrough"
    st.fps = 30
    st.width = 1440
    st.height = 2560
    cmd = st._build_ffmpeg_cmd(
        ffmpeg_exe="ffmpeg",
        audio_port=12345,
        rtmp_output_args=["-f", "flv", "rtmp://example/live/key"],
        v_bitrate="11000k",
        v_bufsize="22000k",
        a_bitrate="160k",
        gop_size=60,
    )
    assert "-f" in cmd
    h264_idx = cmd.index("h264")
    assert cmd[h264_idx - 1] == "-f"
    assert "-r" in cmd and cmd[cmd.index("-r") + 1] == "30"
    assert "-c:v" in cmd and cmd[cmd.index("-c:v") + 1] == "copy"
    assert "-avoid_negative_ts" in cmd and cmd[cmd.index("-avoid_negative_ts") + 1] == "make_zero"
    # Ensure no broken wallclock / max_interleave_delta flags on video pipe input
    assert "-use_wallclock_as_timestamps" not in cmd
    assert "-max_interleave_delta" not in cmd
    # Ensure +nobuffer is NOT before the video input (-i pipe:0)
    pipe_idx = cmd.index("pipe:0")
    assert "+nobuffer" not in cmd[:pipe_idx]


def test_build_ffmpeg_cmd_matroska_passthrough_still_intact():
    st = srv.YouTubeDirectStreamer()
    st.input_mode = "h264_passthrough"
    cmd = st._build_ffmpeg_cmd(
        ffmpeg_exe="ffmpeg",
        audio_port=12345,
        rtmp_output_args=["-f", "flv", "rtmp://example/live/key"],
        v_bitrate="6500k",
        v_bufsize="13000k",
        a_bitrate="160k",
        gop_size=60,
    )
    assert "matroska" in cmd
    assert cmd[cmd.index("-c:v") + 1] == "copy"
    pipe_idx = cmd.index("pipe:0")
    assert "+nobuffer" not in cmd[:pipe_idx]


def test_1440p_resolution_clamp_and_default_bitrate(monkeypatch):
    st = srv.YouTubeDirectStreamer()
    captured_popen = {}

    class DummyProc:
        def poll(self):
            return None

        def terminate(self):
            pass

        def wait(self, timeout=None):
            return 0

        @property
        def stdin(self):
            return None

        @property
        def stderr(self):
            return None

    monkeypatch.setattr(st, "_resolve_rtmp_host_ip", lambda url: "127.0.0.1")
    monkeypatch.setattr(srv.subprocess, "Popen", lambda cmd, **kw: captured_popen.setdefault("cmd", cmd) and DummyProc())
    monkeypatch.setattr(srv.database, "get_overlay_state", lambda k, d=None: d)
    monkeypatch.setattr(srv.database, "set_overlay_state", lambda k, v: None)
    monkeypatch.setattr(srv.threading, "Thread", lambda *a, **kw: type("T", (), {"start": lambda self: None, "join": lambda self, timeout=None: None, "is_alive": lambda self: False})())

    res_v = st.start(
        rtmp_url="rtmp://a.rtmp.youtube.com/live2",
        stream_key="test_key_1440v",
        width=1440,
        height=2560,
        fps=30,
        input_mode="h264_annexb_passthrough",
        h264_stream_id="wc_1440v",
    )
    assert res_v["ok"] is True
    assert st.width == 1440
    assert st.height == 2560
    assert st.video_bitrate_kbps == 11000
    assert st.input_mode == "h264_annexb_passthrough"
    assert st.get_state()["passthrough_active"] is True
    st.stop(user_initiated=False)

    res_h = st.start(
        rtmp_url="rtmp://a.rtmp.youtube.com/live2",
        stream_key="test_key_1440h",
        width=2560,
        height=1440,
        fps=30,
        input_mode="server_mjpeg",
    )
    assert res_h["ok"] is True
    assert st.width == 2560
    assert st.height == 1440
    assert st.video_bitrate_kbps == 11000
    st.stop(user_initiated=False)


def test_beauty_denoise_and_independent_lut_persistence(monkeypatch):
    store = {}
    monkeypatch.setattr(srv.database, "get_overlay_state", lambda k, d=None: store.get(k, d))
    monkeypatch.setattr(srv.database, "set_overlay_state", lambda k, v: store.__setitem__(k, v))

    # GPU-first presets default to denoise=0 & aiEnabled=False for true zero-copy 1-pass 30FPS
    for pk in ("off", "beauty", "fashion", "prism"):
        assert srv.STUDIO_BEAUTY_PRESETS[pk]["denoise"] == 0, pk
        assert srv.STUDIO_BEAUTY_PRESETS[pk]["aiEnabled"] is False, pk

    # Default profile starts OFF (zero overhead) with lutPreset='none', lutIntensity=75
    dflt = srv.get_studio_beauty_filter()
    assert dflt["preset"] == "off"
    assert dflt["enabled"] is False
    assert dflt["aiEnabled"] is False
    assert dflt["lutPreset"] == "none"
    assert dflt["lutIntensity"] == 75
    assert dflt["denoise"] == 0

    # Activating 'beauty' enables GPU beauty with oilControl & brightness/contrast/warmth/sharpen
    pb = srv.save_studio_beauty_filter({"preset": "beauty"})
    assert pb["preset"] == "beauty"
    assert pb["enabled"] is True
    assert pb["aiEnabled"] is False
    assert pb["denoise"] == 0
    assert pb["oilControl"] == 30
    assert pb["sharpen"] == 25

    # Manual denoise persists when user opts in for low-light scenes
    pd = srv.save_studio_beauty_filter({"denoise": 25})
    assert pd["denoise"] == 25

    # Updating only LUT keeps beauty preset & enabled intact (including new LUTs)
    for lk in ("clean_white", "dept_beauty", "peach_portrait", "cool_studio"):
        p1 = srv.save_studio_beauty_filter({"lutPreset": lk, "lutIntensity": 82})
        assert p1["lutPreset"] == lk
        assert p1["lutIntensity"] == 82
        assert p1["enabled"] is True

    # Switching beauty preset preserves independent LUT tone
    p2 = srv.save_studio_beauty_filter({"preset": "fashion"})
    assert p2["preset"] == "fashion"
    assert p2["lutPreset"] == "cool_studio"
    assert p2["lutIntensity"] == 82
    assert p2["denoise"] == 0

    # Invalid LUT falls back to 'none'; out-of-range intensity clamps
    p3 = srv.save_studio_beauty_filter({"lutPreset": "invalid_xyz", "lutIntensity": 150, "denoise": -10})
    assert p3["lutPreset"] == "none"
    assert p3["lutIntensity"] == 100
    assert p3["denoise"] == 0


def test_real_ffmpeg_annexb_h264_passthrough_to_flv():
    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        pytest.skip("ffmpeg/ffprobe not installed")

    # 1. Generate 1 second (30 frames) of raw Annex-B H.264 Elementary Stream
    gen = subprocess.run(
        [
            ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "testsrc=size=320x568:rate=30:duration=1",
            "-c:v", "libx264", "-profile:v", "high", "-pix_fmt", "yuv420p",
            "-g", "30", "-bf", "0", "-f", "h264", "pipe:1",
        ],
        capture_output=True,
        check=True,
    )
    annexb_bytes = gen.stdout
    assert len(annexb_bytes) > 1000

    # 2. Spin up local TCP server providing 1s of silent 48kHz s16le mono PCM
    audio_srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    audio_srv.bind(("127.0.0.1", 0))
    audio_srv.listen(1)
    audio_port = audio_srv.getsockname()[1]

    def _feed_audio():
        try:
            conn, _ = audio_srv.accept()
            with conn:
                chunk = b"\x00\x00" * 960  # 20ms @ 48kHz
                for _ in range(55):
                    try:
                        conn.sendall(chunk)
                    except OSError:
                        break
                    time.sleep(0.018)
        finally:
            audio_srv.close()

    t = threading.Thread(target=_feed_audio, daemon=True)
    t.start()

    with tempfile.NamedTemporaryFile(suffix=".flv", delete=False) as tf:
        out_flv = tf.name

    try:
        st = srv.YouTubeDirectStreamer()
        st.input_mode = "h264_annexb_passthrough"
        st.fps = 30
        cmd = st._build_ffmpeg_cmd(
            ffmpeg_exe=ffmpeg,
            audio_port=audio_port,
            rtmp_output_args=["-f", "flv", out_flv],
            v_bitrate="2000k",
            v_bufsize="4000k",
            a_bitrate="160k",
            gop_size=60,
        )
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        _, stderr = proc.communicate(input=annexb_bytes, timeout=20)
        assert proc.returncode == 0, f"FFmpeg failed: {stderr.decode('utf-8', 'ignore')[-800:]}"

        probe = subprocess.run(
            [
                ffprobe, "-v", "error", "-print_format", "json",
                "-show_streams", "-count_frames", out_flv,
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        info = json.loads(probe.stdout)
        streams = info.get("streams", [])
        v_streams = [s for s in streams if s.get("codec_type") == "video"]
        a_streams = [s for s in streams if s.get("codec_type") == "audio"]
        assert len(v_streams) == 1
        assert len(a_streams) == 1
        vs = v_streams[0]
        assert vs.get("codec_name") == "h264"
        assert int(vs.get("width", 0)) == 320
        assert int(vs.get("height", 0)) == 568
        assert int(vs.get("nb_read_frames", 0)) >= 25
        assert a_streams[0].get("codec_name") == "aac"
    finally:
        if os.path.exists(out_flv):
            os.remove(out_flv)


def test_mobile_and_studio_template_markup():
    for fname, btn_id in (
        ("host_mobile.html", "btnMobileHostProCam"),
        ("mobile_cam.html", "btnMobileCamProToggle"),
        ("remote_cam.html", "btnRemoteCamProToggle"),
    ):
        html = (ROOT / "templates" / fname).read_text(encoding="utf-8")
        assert "mobile_cam_pro_controls.js" in html, f"{fname} missing pro controls script"
        assert btn_id in html, f"{fname} missing button {btn_id}"

    studio_html = (ROOT / "templates" / "unified_studio.html").read_text(encoding="utf-8")
    assert 'id="studioLutToneCard"' in studio_html
    assert 'data-lut-preset="dept_beauty"' in studio_html
    assert 'data-lut-preset="daylight_fashion"' in studio_html
    assert 'data-lut-preset="warm_food"' in studio_html
    assert 'id="studioLutIntensitySlider"' in studio_html
    assert 'data-beauty-slider="denoise"' in studio_html
    assert 'value="1440p"' in studio_html
    assert 'id="prismWhiteBalanceCard"' in studio_html
    assert 'id="studioEncoderModeBadge"' in studio_html
    assert 'id="studioQualityProfileSelect"' in studio_html

    beauty_js = (ROOT / "static" / "js" / "studio_beauty_filter.js").read_text(encoding="utf-8")
    assert "progDenoise" in beauty_js
    assert "applyLutPreset" in beauty_js
    assert "getLastOutputCanvas" in beauty_js
    assert "isEffectActive" in beauty_js

    enc_js = (ROOT / "static" / "js" / "studio_adaptive_encoder.js").read_text(encoding="utf-8")
    assert "createWebCodecsH264Publisher" in enc_js
    assert "probeWebCodecsSupport" in enc_js
    assert "avc1.640033" in enc_js
    assert "frame.close()" in enc_js

    obs_js = (ROOT / "static" / "js" / "unified_studio_obs.js").read_text(encoding="utf-8")
    assert "imageSmoothingQuality = 'high'" in obs_js
    assert "lastCompositeBeautyRenderTs" in obs_js
    assert "h264_annexb_passthrough" in obs_js
    assert "selectStudioLutPreset" in obs_js
