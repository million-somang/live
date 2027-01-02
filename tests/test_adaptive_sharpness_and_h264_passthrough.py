# -*- coding: utf-8 -*-
"""
SaaS 적응형 초고선명 라이브 송출 파이프라인 (1단계 + 2단계 통합) 검증 테스트:
1. 1단계 서버 FFmpeg 인자 검증: keyint=60(2초), bufsize=2x, lanczos, unsharp(0.35) 포함 및 sharpen=False 시 제외
2. 2단계 실제 FFmpeg 패스스루(-f matroska -i pipe:0 + 48kHz s16le -> -c:v copy -c:a aac -f flv) 무오류 Muxing & ffprobe 검증
3. POST /api/rtmp/h264-chunk 3사 동시송출(YouTube/TikTok/Instagram) 팬아웃 & 종료 시 fallback_required 반환 검증
4. POST /api/rtmp/fallback-to-server 무중단 server_mjpeg 전환(is_auto_restart=True) 검증
5. 클라이언트 자산 구문 검사(node --check), boostH264BitrateInSdp 동작 테스트, 모바일 1080p/720p 체인 & 스튜디오 UI 바인딩 검증
"""

import json
import os
import re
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


def _read(rel_path: str) -> str:
    with open(os.path.join(ROOT_DIR, *rel_path.split("/")), "r", encoding="utf-8") as fp:
        return fp.read()


@pytest.fixture
def isolated_env(monkeypatch):
    tmp_dir = tempfile.mkdtemp(prefix="adaptive_h264_")
    obs_db = os.path.join(tmp_dir, "live_commerce.db")
    mall_db = os.path.join(tmp_dir, "shopping_mall.db")
    monkeypatch.setattr(database, "DB_PATH", obs_db)
    database.init_db(reset=True, db_path=obs_db)
    database.ensure_default_studio_admin()
    admin_res = database.create_studio_user_by_admin(
        username="h264_admin",
        email="h264_admin@example.com",
        password="AdminPassword123!",
        display_name="패스스루관리자",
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
    live_commerce_server.app.config["TESTING"] = True
    try:
        yield live_commerce_server.app, admin_user, tmp_dir
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _make_admin_client(app, admin_user):
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["studio_user_id"] = admin_user["id"]
        sess["studio_role"] = admin_user["role"]
        sess["studio_username"] = admin_user["username"]
        sess["studio_tenant_slug"] = ""
        sess["_csrf_token"] = "csrf-h264-ok"
    return client


def test_server_ffmpeg_phase1_and_passthrough_cmd_args():
    s = live_commerce_server.YouTubeDirectStreamer(tenant_slug="cmd-args-test")
    assert s.keyframe_interval_sec == 2
    assert s.video_bitrate_kbps == 5000

    # Phase 1: server_mjpeg + sharpen=True
    s.input_mode = "server_mjpeg"
    s.width = 1080
    s.height = 1920
    s.sharpen = True
    cmd_sharp = s._build_ffmpeg_cmd(
        ffmpeg_exe="ffmpeg",
        audio_port=12345,
        rtmp_output_args=["-f", "flv", "rtmp://127.0.0.1/live/test"],
        v_bitrate="6500k",
        v_bufsize="13000k",
        a_bitrate="128k",
        gop_size="60",
        video_codec_args=["-c:v", "libx264", "-bufsize", "13000k", "-g", "60"],
    )
    vf_idx = cmd_sharp.index("-vf") + 1
    assert "scale=1080:1920:flags=lanczos" in cmd_sharp[vf_idx]
    assert "unsharp=5:5:0.35:5:5:0.0" in cmd_sharp[vf_idx]
    assert "format=yuv420p" in cmd_sharp[vf_idx]
    assert "13000k" in cmd_sharp
    assert "60" in cmd_sharp

    # Phase 1: sharpen=False removes unsharp
    s.sharpen = False
    cmd_nosharp = s._build_ffmpeg_cmd(
        ffmpeg_exe="ffmpeg",
        audio_port=12345,
        rtmp_output_args=["-f", "flv", "rtmp://127.0.0.1/live/test"],
        v_bitrate="5000k",
        v_bufsize="10000k",
        a_bitrate="128k",
        gop_size="60",
        video_codec_args=["-c:v", "libx264"],
    )
    vf_ns = cmd_nosharp[cmd_nosharp.index("-vf") + 1]
    assert "scale=1080:1920:flags=lanczos" in vf_ns
    assert "unsharp" not in vf_ns

    # Phase 2: h264_passthrough uses -f matroska + -c:v copy + -c:a aac
    s.input_mode = "h264_passthrough"
    cmd_pt = s._build_ffmpeg_cmd(
        ffmpeg_exe="ffmpeg",
        audio_port=12345,
        rtmp_output_args=["-f", "flv", "out.flv"],
        v_bitrate="6500k",
        v_bufsize="13000k",
        a_bitrate="160k",
        gop_size="60",
    )
    assert "-f" in cmd_pt and "matroska" in cmd_pt
    assert cmd_pt[cmd_pt.index("-c:v") + 1] == "copy"
    assert cmd_pt[cmd_pt.index("-c:a") + 1] == "aac"
    assert "-map" in cmd_pt
    assert "0:v:0" in cmd_pt and "1:a:0" in cmd_pt


def test_real_ffmpeg_matroska_h264_passthrough_mux_to_flv():
    ffmpeg_bin = shutil.which("ffmpeg")
    ffprobe_bin = shutil.which("ffprobe")
    if not ffmpeg_bin or not ffprobe_bin:
        pytest.skip("ffmpeg/ffprobe not installed in this environment")

    with tempfile.TemporaryDirectory(prefix="ffmpeg_pt_") as td:
        # Generate a 1-second Matroska H.264 video-only byte stream (mimics browser MediaRecorder)
        gen_mkv = subprocess.run(
            [
                ffmpeg_bin, "-y",
                "-f", "lavfi", "-i", "testsrc=size=320x568:rate=30:duration=1",
                "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-g", "30",
                "-f", "matroska", "pipe:1",
            ],
            capture_output=True,
            check=True,
        )
        mkv_bytes = gen_mkv.stdout
        assert len(mkv_bytes) > 500

        pcm_path = os.path.join(td, "silence.pcm")
        with open(pcm_path, "wb") as pf:
            pf.write(b"\x00\x00" * 48000)  # 1s 48kHz mono s16le

        out_flv = os.path.join(td, "out.flv")
        s = live_commerce_server.YouTubeDirectStreamer(tenant_slug="mux-test")
        s.input_mode = "h264_passthrough"
        cmd = s._build_ffmpeg_cmd(
            ffmpeg_exe=ffmpeg_bin,
            audio_port=0,
            rtmp_output_args=["-f", "flv", out_flv],
            v_bitrate="2000k",
            v_bufsize="4000k",
            a_bitrate="128k",
            gop_size="60",
        )
        # Swap audio TCP socket input to raw PCM file for deterministic offline muxing
        audio_in_idx = cmd.index("tcp://127.0.0.1:0")
        cmd[audio_in_idx] = pcm_path

        mux_proc = subprocess.run(cmd, input=mkv_bytes, capture_output=True)
        assert mux_proc.returncode == 0, mux_proc.stderr.decode("utf-8", errors="replace")[-1200:]
        assert os.path.isfile(out_flv) and os.path.getsize(out_flv) > 1000

        probe = subprocess.run(
            [ffprobe_bin, "-v", "error", "-show_entries", "stream=codec_type,codec_name,width,height", "-of", "json", out_flv],
            capture_output=True,
            text=True,
            check=True,
        )
        streams = json.loads(probe.stdout)["streams"]
        by_type = {st["codec_type"]: st for st in streams}
        assert by_type["video"]["codec_name"] == "h264"
        assert by_type["video"]["width"] == 320
        assert by_type["video"]["height"] == 568
        assert by_type["audio"]["codec_name"] == "aac"


def test_h264_chunk_three_platform_fanout_and_fallback_api(isolated_env, monkeypatch):
    app, admin_user, _td = isolated_env
    client = _make_admin_client(app, admin_user)
    headers = {"X-CSRF-Token": "csrf-h264-ok"}

    yt = live_commerce_server.youtube_direct_streamer._target()
    tt = live_commerce_server.tiktok_direct_streamer._target()
    ig = live_commerce_server.instagram_direct_streamer._target()

    received = {"youtube": [], "tiktok": [], "instagram": []}
    for name, obj in (("youtube", yt), ("tiktok", tt), ("instagram", ig)):
        monkeypatch.setattr(obj, "active", True)
        monkeypatch.setattr(obj, "input_mode", "h264_passthrough")
        monkeypatch.setattr(obj, "h264_stream_id", "h264_simul_1")
        monkeypatch.setattr(
            obj,
            "push_h264_chunk",
            lambda b, stream_id="", seq=0, _n=name: (received[_n].append((stream_id, seq, b)) or (True, "ok")),
        )

    r_fan = client.post(
        "/api/rtmp/h264-chunk?stream_id=h264_simul_1&seq=0",
        data=b"\x1a\x45\xdf\xa3TEST_CHUNK",
        headers={**headers, "Content-Type": "application/octet-stream"},
    )
    assert r_fan.status_code == 200
    d_fan = r_fan.get_json()
    assert d_fan["status"] == "ok"
    assert d_fan["delivered"] == 3
    assert set(d_fan["targets"]) == {"youtube", "tiktok", "instagram"}
    for name in ("youtube", "tiktok", "instagram"):
        assert len(received[name]) == 1
        assert received[name][0][0] == "h264_simul_1"
        assert received[name][0][1] == 0

    # fallback_required when no active passthrough targets accept chunk
    for obj in (yt, tt, ig):
        monkeypatch.setattr(obj, "push_h264_chunk", lambda *a, **kw: (False, "ffmpeg_exited"))
    r_err = client.post(
        "/api/rtmp/h264-chunk?stream_id=h264_simul_1&seq=1",
        data=b"DEAD",
        headers={**headers, "Content-Type": "application/octet-stream"},
    )
    assert r_err.status_code == 200
    d_err = r_err.get_json()
    assert d_err["status"] == "error"
    assert d_err["fallback_required"] is True

    # POST /api/rtmp/fallback-to-server restarts active passthrough streamers in server_mjpeg with is_auto_restart=True
    restart_calls = []
    for name, obj in (("youtube", yt), ("tiktok", tt), ("instagram", ig)):
        monkeypatch.setattr(
            obj,
            "_last_start_params",
            {
                "rtmp_url": f"rtmp://example/{name}",
                "stream_key": f"k-{name}",
                "width": 1080,
                "height": 1920,
                "fps": 30,
                "video_bitrate_kbps": 6500,
                "audio_bitrate_kbps": 128,
                "keyframe_interval_sec": 2,
                "sharpen": True,
            },
        )
        monkeypatch.setattr(
            obj,
            "start",
            lambda _n=name, **kw: (restart_calls.append((_n, kw)) or {"ok": True}),
        )

    r_fb = client.post(
        "/api/rtmp/fallback-to-server",
        json={"width": 720, "height": 1280, "reason": "downgrade_720p"},
        headers=headers,
    )
    assert r_fb.status_code == 200
    d_fb = r_fb.get_json()
    assert set(d_fb["switched"]) == {"youtube", "tiktok", "instagram"}
    assert len(restart_calls) == 3
    for _n, kw in restart_calls:
        assert kw["input_mode"] == "server_mjpeg"
        assert kw["is_auto_restart"] is True
        assert kw["width"] == 720
        assert kw["height"] == 1280
        assert kw["keyframe_interval_sec"] == 2


def test_client_js_syntax_sdp_boost_and_studio_ui_wiring():
    node_bin = shutil.which("node")
    assert node_bin, "node is required for JS syntax verification"

    for rel in (
        "static/js/webrtc_motion_helper.js",
        "static/js/studio_adaptive_encoder.js",
        "static/js/unified_studio_obs.js",
    ):
        p = os.path.join(ROOT_DIR, *rel.split("/"))
        proc = subprocess.run([node_bin, "--check", p], capture_output=True, text=True)
        assert proc.returncode == 0, f"JS syntax error ({rel}): {proc.stderr}"

    # Verify boostH264BitrateInSdp injects clean x-google-*-bitrate without duplicates
    sdp_probe = r"""
const fs = require('fs');
const vm = require('vm');
const code = fs.readFileSync(process.argv[1], 'utf8');
const ctx = { window: {}, globalThis: {} };
vm.runInNewContext(code, ctx);
const h = ctx.window.LiveBridgeWebRtcHelper;
const raw = [
  'v=0',
  'm=video 9 UDP/TLS/RTP/SAVPF 96',
  'a=rtpmap:96 H264/90000',
  'a=fmtp:96 level-asymmetry-allowed=1;packetization-mode=1;x-google-min-bitrate=300',
  'a=rtpmap:97 H264/90000',
  'a=rtpmap:98 VP8/90000',
  'a=rtpmap:99 VP9/90000'
].join('\r\n');
const out = h.boostH264BitrateInSdp(raw, { highRes: true });
if (!out.includes('x-google-min-bitrate=400;x-google-start-bitrate=1800;x-google-max-bitrate=4500')) process.exit(2);
if (out.includes('x-google-min-bitrate=300')) process.exit(3);
if (!out.includes('a=fmtp:97 x-google-min-bitrate=400;x-google-start-bitrate=1800;x-google-max-bitrate=4500')) process.exit(4);
const outHd = h.boostH264BitrateInSdp(raw, { highRes: false });
if (!outHd.includes('x-google-min-bitrate=300;x-google-start-bitrate=1200;x-google-max-bitrate=3500')) process.exit(5);
if (!outHd.includes('a=fmtp:98 x-google-min-bitrate=300;x-google-start-bitrate=1200;x-google-max-bitrate=3500')) process.exit(6);
if (!outHd.includes('a=fmtp:99 x-google-min-bitrate=300;x-google-start-bitrate=1200;x-google-max-bitrate=3500')) process.exit(7);
"""
    p_sdp = subprocess.run(
        [node_bin, "-e", sdp_probe, os.path.join(ROOT_DIR, "static", "js", "webrtc_motion_helper.js")],
        capture_output=True,
        text=True,
    )
    assert p_sdp.returncode == 0, f"SDP boost check failed (rc={p_sdp.returncode}): {p_sdp.stderr}"

    # Verify inline JS syntax on all 3 mobile camera templates
    for rel in ("templates/host_mobile.html", "templates/mobile_cam.html", "templates/remote_cam.html"):
        html = _read(rel)
        assert "webrtc_motion_helper.js?v=12" in html, rel
        assert "boostH264BitrateInSdp" in html, rel
        assert "1080" in html and "720" in html, rel
        scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, flags=re.DOTALL | re.IGNORECASE)
        for idx, sc in enumerate(scripts):
            sanitized = re.sub(r"\{\{.*?\}\}", '""', sc, flags=re.DOTALL)
            sanitized = re.sub(r"\{%.*?%\}", "", sanitized, flags=re.DOTALL)
            with tempfile.NamedTemporaryFile("w", suffix=f"_{idx}.js", encoding="utf-8", delete=False) as tf:
                tf.write(sanitized)
                tpath = tf.name
            try:
                pr = subprocess.run([node_bin, "--check", tpath], capture_output=True, text=True)
                assert pr.returncode == 0, f"Inline JS syntax error ({rel} #{idx}): {pr.stderr}"
            finally:
                try:
                    os.remove(tpath)
                except OSError:
                    pass

    # Verify Studio HTML controls and cache busters
    studio_html = _read("templates/unified_studio.html")
    for tok in (
        "studio_adaptive_encoder.js?v=20270102b",
        "unified_studio_obs.js?v=20270102c",
        "webrtc_motion_helper.js?v=12",
        'id="studioEncoderModeBadge"',
        'id="studioQualityProfileSelect"',
        'id="chkStudioSharpenEnable"',
    ):
        assert tok in studio_html, f"Missing {tok} in unified_studio.html"
