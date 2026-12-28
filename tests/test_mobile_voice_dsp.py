# -*- coding: utf-8 -*-
"""
핸드폰 마이크 소프트웨어 음성 최적화 (하이브리드 2단 프로 오디오 파이프라인) 통합 테스트
- GET/POST /api/audio/voice-profile (기본값, 프리셋 검증, 범위 클램핑, rev 증가, bypass 동기화)
- 인증 및 멀티테넌트 격리 (미인증 차단, 유효 cam_token GET 허용, cam_token POST 차단)
- 이중 증폭 방지 (_apply_gain_to_array client_dsp_active=True vs False, noise_reduction 익스팬더)
- FFmpeg 저지연 마스터링 필터 빌더 (_build_ffmpeg_audio_filter)
- 모바일 3종(/cam, /host/mobile, /remote-cam) 및 /live-studio 렌더링 검증
"""

import array
import os
import shutil
import sys
import tempfile

import pytest

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

import database
import live_commerce_server
import security_core
import tenant_runtime


@pytest.fixture
def isolated_voice_env(monkeypatch):
    tmp_dir = tempfile.mkdtemp(prefix="mobile_voice_dsp_")
    db_path = os.path.join(tmp_dir, "live_commerce.db")
    monkeypatch.setattr(database, "DB_PATH", db_path)
    database.init_db(reset=True, db_path=db_path)
    database.ensure_default_studio_admin()
    live_commerce_server._cached_cam_token = {"tok": "", "ts": 0.0}
    live_commerce_server._cached_tenant_cam_tokens.clear()
    live_commerce_server._cached_tenant_ov_tokens.clear()
    tenant_runtime._tenant_token_epochs.clear()
    tenant_runtime._tenant_stream_stopped.clear()
    tenant_runtime._tenant_runtime_states.clear()
    security_core.rate_limiter._hits.clear()
    live_commerce_server.app.config["TESTING"] = True
    try:
        yield tmp_dir
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _auth_client():
    client = live_commerce_server.app.test_client()
    csrf_tok = "test-csrf-voice"
    with client.session_transaction() as sess:
        users = database.list_studio_users() if hasattr(database, "list_studio_users") else []
        admin = next((u for u in users if u.get("role") == "ADMIN"), None)
        admin_id = int(admin["id"]) if admin else 1
        sess["studio_user_id"] = admin_id
        sess["studio_role"] = "ADMIN"
        sess["studio_username"] = admin["username"] if admin else "admin"
        sess["_csrf_token"] = csrf_tok
    client.environ_base["HTTP_X_CSRF_TOKEN"] = csrf_tok
    return client


def test_voice_profile_api_defaults_validation_clamping_and_bypass(isolated_voice_env):
    client = _auth_client()

    rv = client.get("/api/audio/voice-profile")
    assert rv.status_code == 200
    d = rv.get_json()
    assert d["status"] == "ok"
    assert d["profile"]["preset"] == "far_clear"
    assert d["profile"]["rev"] == 1
    assert set(d["presets"].keys()) == {"far_clear", "near_broadcast", "noise_suppress", "raw"}

    # 잘못된 프리셋은 400
    rv_bad = client.post("/api/audio/voice-profile", json={"preset": "invalid_mode"})
    assert rv_bad.status_code == 400

    # 클램핑 & rev 단조 증가 & bypass 동기화
    rv_upd = client.post("/api/audio/voice-profile", json={
        "preset": "noise_suppress",
        "clarity_db": 99.0,
        "noise_reduction": 150,
        "preamp_gain_pct": 999,
        "aec_enabled": True,
        "bypass": True,
    })
    assert rv_upd.status_code == 200
    prof = rv_upd.get_json()["profile"]
    assert prof["preset"] == "noise_suppress"
    assert prof["clarity_db"] == 6.0
    assert prof["noise_reduction"] == 100
    assert prof["preamp_gain_pct"] == 300
    assert prof["aec_enabled"] is True
    assert prof["bypass"] is True
    assert prof["rev"] == 2
    assert live_commerce_server.youtube_direct_streamer._dsp_bypass is True

    # bypass 해제
    rv_on = client.post("/api/audio/voice-profile", json={"bypass": False, "preset": "far_clear"})
    assert rv_on.status_code == 200
    assert rv_on.get_json()["profile"]["rev"] == 3
    assert live_commerce_server.youtube_direct_streamer._dsp_bypass is False


def test_voice_profile_auth_cam_token_and_tenant_isolation(isolated_voice_env):
    anon = live_commerce_server.app.test_client()
    assert anon.get("/api/audio/voice-profile").status_code == 401
    assert anon.post("/api/audio/voice-profile", json={"preset": "raw"}).status_code in (401, 403)

    cam_tok = live_commerce_server.get_studio_cam_token(force_new=True)
    # 유효한 cam_token으로 GET은 허용
    rv_cam_get = anon.get(f"/api/audio/voice-profile?cam_token={cam_tok}")
    assert rv_cam_get.status_code == 200
    # cam_token만으로 POST 변경은 차단
    rv_cam_post = anon.post(f"/api/audio/voice-profile?cam_token={cam_tok}", json={"preset": "raw"})
    assert rv_cam_post.status_code in (401, 403)

    # 멀티테넌트 DB 격리 검증
    db_a = os.path.join(isolated_voice_env, "tenant_a.db")
    db_b = os.path.join(isolated_voice_env, "tenant_b.db")
    database.init_db(reset=True, db_path=db_a)
    database.init_db(reset=True, db_path=db_b)

    with database.tenant_obs_db_context(db_a, "tenant_a"):
        saved_a = live_commerce_server.save_mobile_voice_profile({"preset": "noise_suppress", "noise_reduction": 80})
        assert saved_a["preset"] == "noise_suppress"

    with database.tenant_obs_db_context(db_b, "tenant_b"):
        prof_b = live_commerce_server.get_mobile_voice_profile()
        assert prof_b["preset"] == "far_clear"
        assert prof_b["noise_reduction"] == 35


def test_double_boost_prevention_and_noise_expander(isolated_voice_env):
    streamer = live_commerce_server.YouTubeDirectStreamer()
    streamer.audio_gain_pct = 400  # 4.0x
    streamer.audio_agc_enabled = True
    streamer._dsp_bypass = False

    # 1) 활성 음성 신호(RMS ~500): client_dsp_active=True 시 2.2x 캡(4.0*0.55), False 시 4.6x(4.0*1.15)
    sample_val = 500
    arr_raw = array.array("h", [sample_val if i % 2 == 0 else -sample_val for i in range(960)])
    arr_dsp = array.array("h", arr_raw)

    streamer._mob_dsp_state[0] = 0.0
    streamer._mob_dsp_state[1] = 0.0
    streamer._mob_dsp_state[9] = 1.0
    streamer._apply_gain_to_array(arr_raw, source="mobile", client_dsp_active=False)
    gain_no_dsp = streamer._last_effective_gain_x

    streamer._mob_dsp_state[0] = 0.0
    streamer._mob_dsp_state[1] = 0.0
    streamer._mob_dsp_state[9] = 1.0
    streamer._apply_gain_to_array(arr_dsp, source="mobile", client_dsp_active=True)
    gain_with_dsp = streamer._last_effective_gain_x

    assert gain_with_dsp < gain_no_dsp
    assert gain_with_dsp <= 2.5

    # 2) 정적 대기 구간: noise_reduction이 높을수록 소프트 익스팬더 게인이 더 낮아짐 (절대 0.0 하드게이트 아님)
    quiet = array.array("h", [5 if i % 2 == 0 else -5 for i in range(960)])
    streamer._agc_hold_chunks = 0
    streamer._raw_noise_floor_rms = 25.0
    streamer.apply_voice_profile({"noise_reduction": 0, "bypass": False})
    streamer._apply_gain_to_array(array.array("h", quiet), source="mobile", client_dsp_active=True)
    idle_gain_low_nr = streamer._last_effective_gain_x

    streamer._agc_hold_chunks = 0
    streamer._raw_noise_floor_rms = 25.0
    streamer.apply_voice_profile({"noise_reduction": 100, "bypass": False})
    streamer._apply_gain_to_array(array.array("h", quiet), source="mobile", client_dsp_active=True)
    idle_gain_high_nr = streamer._last_effective_gain_x

    assert idle_gain_high_nr < idle_gain_low_nr
    assert idle_gain_high_nr >= 0.30


def test_ffmpeg_audio_filter_builder(isolated_voice_env):
    f_raw = live_commerce_server._build_ffmpeg_audio_filter({"preset": "raw"})
    assert "afftdn" not in f_raw
    assert "acompressor" not in f_raw
    assert "alimiter" in f_raw

    f_bypass = live_commerce_server._build_ffmpeg_audio_filter({"preset": "noise_suppress", "bypass": True})
    assert "afftdn" not in f_bypass
    assert "alimiter" in f_bypass

    f_far = live_commerce_server._build_ffmpeg_audio_filter({"preset": "far_clear", "noise_reduction": 35})
    assert "acompressor" in f_far
    assert "alimiter" in f_far
    assert "afftdn" not in f_far

    f_near = live_commerce_server._build_ffmpeg_audio_filter({"preset": "near_broadcast", "noise_reduction": 20})
    assert "acompressor" in f_near
    assert "afftdn" not in f_near

    f_ns = live_commerce_server._build_ffmpeg_audio_filter({"preset": "noise_suppress", "noise_reduction": 70})
    assert "afftdn" in f_ns
    assert "acompressor" in f_ns
    assert "alimiter" in f_ns


def test_mobile_pages_and_studio_render_voice_dsp(isolated_voice_env):
    client = _auth_client()
    cam_tok = live_commerce_server.get_studio_cam_token(force_new=True)

    rv_studio = client.get("/live-studio")
    assert rv_studio.status_code == 200
    studio_html = rv_studio.get_data(as_text=True)
    for tok in ("mobileVoiceProfileCard", "vpClaritySlider", "vpNoiseSlider", "vpPreampSlider", "vpAecToggle", "vpBypassToggle"):
        assert tok in studio_html

    rv_cam = client.get(f"/cam?cam_token={cam_tok}")
    assert rv_cam.status_code == 200
    cam_html = rv_cam.get_data(as_text=True)
    assert "mobile_voice_dsp.js" in cam_html
    assert "mobileVoiceMeterHud" in cam_html
    assert "micModeChipsGroup" not in cam_html

    rv_host = client.get("/host/mobile")
    assert rv_host.status_code == 200
    host_html = rv_host.get_data(as_text=True)
    assert "mobile_voice_dsp.js" in host_html
    assert "hostMobileVoiceMeterHud" in host_html

    rv_remote = client.get(f"/remote-cam?cam_token={cam_tok}")
    assert rv_remote.status_code == 200
    remote_html = rv_remote.get_data(as_text=True)
    assert "mobile_voice_dsp.js" in remote_html
    assert "remoteVoiceMeterHud" in remote_html
