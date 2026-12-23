# -*- coding: utf-8 -*-
"""
라이브 커머스 호스트 보조 기능(R1~R6) 백엔드/코어/보안/격리 통합 인수 테스트 (Milestone 5):
- R1: 방송 전 1분 자동 점검(Pre-flight 4항목), 입금 계좌 설정 및 검증, /api/payment-template 비파괴 동작
- R2: 4종 장면(Scene) 원클릭 프리셋 원자적 전환, /api/overlay/data(?ov_token=...) 연동, agent_bridge 우회 차단
- R3: 내장 SFX(5)/BGM(2) WAV 스트리밍, 커스텀 음원 업로드/교체/삭제, 매직바이트/용량(3MB/10MB) 검증, AutoDuckingEngine
- R4: 9:16 하이라이트 클립 업로드, FFmpeg 16:9->9:16(720x1280) 정규화 및 트림, 목록/다운로드/삭제, 100MB 413 JSON, 지연 스키마 가드
- R5: 오프라인 채팅 분위기 분석기(chat_mood_analyzer) 외부 네트워크 0회 검증, 봇/관리자 필터링, /api/host/data & /api/host/chat-tip
- R6: 멀티테넌트 교차 격리(403/404), CSRF(403 CSRF_INVALID), 미인증 차단(401), 경로 순회 방어, static/ 외부 저장
"""

import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import urllib.request

import pytest

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)
MALL_DIR = os.path.join(ROOT_DIR, "shopping_mall")
if MALL_DIR not in sys.path:
    sys.path.insert(0, MALL_DIR)

import chat_mood_analyzer
import database
import live_commerce_server
import mall_database
import security_core
import studio_assist_core
import tenant_provisioning
import tenant_runtime


@pytest.fixture
def isolated_env(monkeypatch):
    tmp_dir = tempfile.mkdtemp(prefix="host_assist_feat_")
    obs_db_path = os.path.join(tmp_dir, "live_commerce.db")
    mall_db_path = os.path.join(tmp_dir, "shopping_mall.db")

    monkeypatch.setattr(database, "DB_PATH", obs_db_path)
    database.init_db(reset=True, db_path=obs_db_path)
    database.ensure_default_studio_admin()

    monkeypatch.setattr(mall_database, "MALL_DB_PATH", mall_db_path)
    mall_database.init_mall_db(db_path=mall_db_path, create_default_admin=True)
    monkeypatch.setattr(tenant_provisioning, "PROJECT_ROOT", tmp_dir)

    tenant_runtime._tenant_token_epochs.clear()
    tenant_runtime._tenant_stream_stopped.clear()
    tenant_runtime._tenant_runtime_states.clear()
    live_commerce_server._cached_tenant_cam_tokens.clear()
    live_commerce_server._cached_tenant_ov_tokens.clear()
    security_core.rate_limiter._hits.clear()
    with database._assist_tables_lock:
        database._assist_tables_ready.clear()

    live_commerce_server.app.config["TESTING"] = True
    try:
        yield tmp_dir
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _create_approved_tenant(slug: str, username: str, base_dir: str) -> tuple[dict, dict]:
    res = database.create_studio_user(
        username=username,
        email=f"{username}@example.com",
        password="SellerPassword123!",
        display_name=f"스토어 {slug}",
        phone="010-1234-5678",
        tenant_slug=slug,
        require_slug=True,
    )
    assert res.get("ok"), res
    uid = res.get("user_id") or (res.get("user") or {}).get("id")
    prov = tenant_provisioning.provision_tenant_for_user(uid, base_dir=base_dir)
    assert prov.get("ok"), prov
    return database.get_studio_user_by_id(uid), database.get_tenant_by_slug(slug)


def _set_studio_session(client, user: dict) -> str:
    csrf_tok = "test-csrf-" + str(user.get("username") or "u")
    with client.session_transaction() as sess:
        sess["studio_user_id"] = user["id"]
        sess["studio_role"] = user["role"]
        sess["studio_username"] = user["username"]
        sess["studio_tenant_slug"] = user.get("tenant_slug") or ""
        sess["_csrf_token"] = csrf_tok
    return csrf_tok


# =====================================================================
# R1. 방송 전 1분 자동 점검 (Pre-flight Check) & 입금 계좌 설정
# =====================================================================

def test_r1_preflight_checks_payment_account_and_non_destructive_template(isolated_env):
    user_a, tenant_a = _create_approved_tenant("pf-shop", "pf_owner", isolated_env)
    client = live_commerce_server.app.test_client()
    csrf = _set_studio_session(client, user_a)

    # 1) 신규 테넌트 초기 점검: 4개 항목 반환, payment_account 및 기타 미충족 항목에 한국어 안내 포함
    r1 = client.get("/pf-shop/obs/api/studio/preflight")
    assert r1.status_code == 200
    d1 = r1.get_json()
    assert d1["status"] == "ok"
    assert d1["all_ready"] is False
    assert d1["total_count"] == 4
    checks = {c["id"]: c for c in d1["checks"]}
    assert set(checks.keys()) == {"camera", "mic", "pinned_product", "payment_account"}
    assert checks["payment_account"]["ok"] is False
    assert "계좌" in checks["payment_account"]["cause"]
    assert "입금 계좌 설정" in checks["payment_account"]["resolution"]
    assert checks["pinned_product"]["ok"] is False
    assert checks["camera"]["ok"] is False
    assert checks["mic"]["ok"] is False

    # 2) 계좌 설정 유효성 검증 (은행명 1자, 계좌번호 숫자 6자리 미만, 예금주 공백 -> 400)
    for bad_payload in [
        {"bank_name": "K", "account_number": "123456-7890", "account_holder": "홍길동"},
        {"bank_name": "국민은행", "account_number": "123", "account_holder": "홍길동"},
        {"bank_name": "국민은행", "account_number": "123456-01-123456", "account_holder": ""},
    ]:
        bad_r = client.post(
            "/pf-shop/obs/api/studio/preflight/payment-account",
            headers={"X-CSRF-Token": csrf},
            json=bad_payload,
        )
        assert bad_r.status_code == 400
        assert (bad_r.get_json() or {}).get("status") == "error"

    # 3) 정상 계좌 저장 시 payment_account 체크 즉시 OK 전환
    ok_r = client.post(
        "/pf-shop/obs/api/studio/preflight/payment-account",
        headers={"X-CSRF-Token": csrf},
        json={
            "bank_name": "국민은행",
            "account_number": "123456-01-789012",
            "account_holder": "홍길동",
            "guide_text": "입금 확인 후 당일 발송됩니다.",
        },
    )
    assert ok_r.status_code == 200
    ok_d = ok_r.get_json()
    assert ok_d["payment_account"]["bank_name"] == "국민은행"
    pf_after = {c["id"]: c for c in ok_d["preflight"]["checks"]}
    assert pf_after["payment_account"]["ok"] is True

    # 4) GET /api/payment-template 및 copyPaymentGuide POST(template 키 미포함) 비파괴 검증
    tmpl_get = client.get("/pf-shop/obs/api/payment-template")
    assert tmpl_get.status_code == 200
    tmpl_text = (tmpl_get.get_json() or {}).get("template") or ""
    assert "국민은행" in tmpl_text
    assert "123456-01-789012" in tmpl_text

    copy_post = client.post(
        "/pf-shop/obs/api/payment-template",
        headers={"X-CSRF-Token": csrf},
        json={
            "buyer_name": "김구매",
            "item_name": "코튼 니트",
            "color": "아이보리",
            "size": "M",
            "quantity": 2,
            "total_price": 58000,
        },
    )
    assert copy_post.status_code == 200
    rendered = (copy_post.get_json() or {}).get("template") or ""
    assert "김구매" in rendered
    assert "코튼 니트" in rendered
    assert "58,000" in rendered
    assert "123456-01-789012" in rendered

    # copyPaymentGuide 호출 이후에도 기존 계좌/템플릿이 지워지지 않아야 함
    tmpl_after = client.get("/pf-shop/obs/api/payment-template")
    assert "{buyer_name}" in (tmpl_after.get_json() or {}).get("template", "")

    # 5) 재고 0인 핀 상품 경고 + client_cam=1 & client_mic=1 로 4/4 모두 ready 전환 확인
    with database.tenant_obs_db_context(tenant_a["obs_db_path"], tenant_slug="pf-shop"):
        database.add_product({
            "num": 10,
            "name": "품절 임박 니트",
            "price": 39000,
            "options": [{"color": "블랙", "size": "F", "stock": 0}],
        })
        database.set_overlay_state("pinned_product_num", 10)

    r_ready = client.get("/pf-shop/obs/api/studio/preflight?client_cam=1&client_mic=1&client_mic_db=-18.5")
    assert r_ready.status_code == 200
    d_ready = r_ready.get_json()
    assert d_ready["all_ready"] is True
    assert d_ready["ready_count"] == 4
    ready_map = {c["id"]: c for c in d_ready["checks"]}
    assert "재고가 0개" in (ready_map["pinned_product"].get("warning") or "")


# =====================================================================
# R2. 장면(Scene) 원클릭 프리셋 & 오버레이 연동 & agent_bridge 우회 차단
# =====================================================================

def test_r2_scene_presets_atomic_update_overlay_sync_and_no_agent_bypass(isolated_env):
    user_a, tenant_a = _create_approved_tenant("scene-shop", "scene_owner", isolated_env)
    client = live_commerce_server.app.test_client()
    csrf = _set_studio_session(client, user_a)

    # 1) 프리셋 목록 4종 조회
    r_list = client.get("/scene-shop/obs/api/studio/scenes")
    assert r_list.status_code == 200
    presets = (r_list.get_json() or {}).get("presets") or []
    assert [p["scene_id"] for p in presets] == ["waiting", "opening", "showcase", "closing"]

    # 알 수 없는 프리셋 -> 400
    r_bad = client.post(
        "/scene-shop/obs/api/studio/scene",
        headers={"X-CSRF-Token": csrf},
        json={"scene_id": "unknown_scene"},
    )
    assert r_bad.status_code == 400

    ov_tok = live_commerce_server.get_studio_overlay_token(force_new=True, tenant_slug="scene-shop")
    anon_client = live_commerce_server.app.test_client()

    # 2) 4종 프리셋 순차 전환 및 DB + GET /api/overlay/data(?ov_token=...) 일관성 검증
    expected_specs = [
        ("waiting", "대기", "neon-dark", False, False, True),
        ("opening", "오프닝", "modern-white", True, True, True),
        ("showcase", "상품 소개", "neon-dark", True, False, True),
        ("closing", "마감 임박", "vivid-pink", True, True, True),
    ]
    for sid, label, theme, show_pinned, show_timer, show_ticker in expected_specs:
        res = client.post(
            "/scene-shop/obs/api/studio/scene",
            headers={"X-CSRF-Token": csrf},
            json={"scene_id": sid},
        )
        assert res.status_code == 200
        body = res.get_json()
        assert body["active_scene"]["scene_id"] == sid
        assert body["active_scene"]["label"] == label
        assert body["settings"]["theme"] == theme
        assert body["settings"]["show_pinned"] is show_pinned
        assert body["settings"]["show_timer"] is show_timer
        assert body["settings"]["show_ticker"] is show_ticker
        assert body["timer"]["active"] is show_timer

        # DB 상태 직접 검증
        with database.tenant_obs_db_context(tenant_a["obs_db_path"], tenant_slug="scene-shop"):
            assert database.get_overlay_state("active_scene_preset")["scene_id"] == sid
            assert database.get_overlay_state("obs_ticker_custom") == body["ticker_message"]
            assert database.get_overlay_state("flash_timer")["active"] is show_timer

        # 비로그인 OBS Browser Source (?ov_token=...) 응답 검증
        ov_resp = anon_client.get(f"/scene-shop/obs/api/overlay/data?ov_token={ov_tok}")
        assert ov_resp.status_code == 200
        ov_data = ov_resp.get_json()
        assert ov_data["active_scene"]["scene_id"] == sid
        assert ov_data["settings"]["theme"] == theme
        assert ov_data["settings"]["show_pinned"] is show_pinned
        assert ov_data["timer"]["active"] is show_timer
        assert ov_data["latest_reply"] == body["ticker_message"]

    # 3) agent_bridge=1 / X-Local-Agent-Bridge=1 로 /api/studio/scene 인증 우회 불가 검증
    bypass_resp = anon_client.post(
        "/scene-shop/obs/api/studio/scene?agent_bridge=1",
        headers={"X-Local-Agent-Bridge": "1"},
        json={"scene_id": "waiting"},
    )
    assert bypass_resp.status_code == 401
    bypass_root = anon_client.post(
        "/api/studio/scene?agent_bridge=1",
        headers={"X-Local-Agent-Bridge": "1"},
        json={"scene_id": "waiting"},
    )
    assert bypass_root.status_code == 401


# =====================================================================
# R3. 효과음 패드, BGM, 음원 업로드/교체/삭제, 보안 검증 & AutoDuckingEngine
# =====================================================================

def test_r3_audio_builtins_upload_replace_delete_and_validation(isolated_env):
    user_a, _ = _create_approved_tenant("audio-shop", "audio_owner", isolated_env)
    client = live_commerce_server.app.test_client()
    csrf = _set_studio_session(client, user_a)

    # 1) 초기 목록 (내장 SFX 5 + BGM 2) & 내장 WAV 스트리밍
    r_init = client.get("/audio-shop/obs/api/studio/audio")
    assert r_init.status_code == 200
    d_init = r_init.get_json()
    assert len(d_init["sfx"]) == 5
    assert len(d_init["bgm"]) == 2

    wav_resp = client.get("/audio-shop/obs/api/studio/audio/builtin/sfx_clap")
    assert wav_resp.status_code == 200
    assert wav_resp.mimetype == "audio/wav"
    assert wav_resp.headers.get("X-Content-Type-Options") == "nosniff"
    assert wav_resp.data[:4] == b"RIFF" and wav_resp.data[8:12] == b"WAVE"

    assert client.get("/audio-shop/obs/api/studio/audio/builtin/nonexistent").status_code == 404

    # 2) 커스텀 음원 업로드 (.wav, .mp3, .ogg, .m4a) 및 스트리밍 검증
    valid_samples = [
        ("SFX", "커스텀박수", "clap.wav", studio_assist_core.generate_builtin_wav_bytes("sfx_clap")),
        ("SFX", "커스텀MP3", "chime.mp3", b"ID3\x03\x00\x00\x00\x00\x00\x10" + b"\xff\xfb\x90\x00" * 16),
        ("BGM", "커스텀OGG", "lounge.ogg", b"OggS\x00\x02" + b"\x00" * 64),
        ("BGM", "커스텀M4A", "pop.m4a", b"\x00\x00\x00\x20ftypM4A \x00\x00\x00\x00" + b"\x00" * 32),
    ]
    created_ids = []
    for kind, label, fname, payload in valid_samples:
        up = client.post(
            "/audio-shop/obs/api/studio/audio/upload",
            headers={"X-CSRF-Token": csrf},
            data={"file": (io.BytesIO(payload), fname), "kind": kind, "label": label},
            content_type="multipart/form-data",
        )
        assert up.status_code == 201, up.get_data(as_text=True)
        snd = (up.get_json() or {})["sound"]
        created_ids.append(snd["id"])

        stream = client.get(f"/audio-shop/obs/api/studio/audio/{snd['id']}/file")
        assert stream.status_code == 200
        assert stream.data == payload
        assert stream.headers.get("X-Content-Type-Options") == "nosniff"
        assert stream.headers.get("Accept-Ranges") == "bytes"

    # 3) 교체 (replace_id -> 200) 및 내장 슬롯 오버라이드 후 삭제(200 -> 내장 복원), 미커스텀 내장 삭제 시도(400)
    new_mp3 = b"ID3\x04\x00\x00\x00\x00\x00\x10" + b"\xff\xfb\x90\x00" * 8
    rep = client.post(
        "/audio-shop/obs/api/studio/audio/upload",
        headers={"X-CSRF-Token": csrf},
        data={
            "file": (io.BytesIO(new_mp3), "replaced.mp3"),
            "kind": "SFX",
            "label": "교체된효과음",
            "replace_id": str(created_ids[0]),
        },
        content_type="multipart/form-data",
    )
    assert rep.status_code == 200
    assert (rep.get_json() or {})["sound"]["label"] == "교체된효과음"

    slot_ov = client.post(
        "/audio-shop/obs/api/studio/audio/upload",
        headers={"X-CSRF-Token": csrf},
        data={
            "file": (io.BytesIO(new_mp3), "custom_clap.mp3"),
            "kind": "SFX",
            "slot_key": "sfx_clap",
            "label": "내장교체박수",
        },
        content_type="multipart/form-data",
    )
    assert slot_ov.status_code == 201
    ov_id = (slot_ov.get_json() or {})["sound"]["id"]

    del_ov = client.delete(f"/audio-shop/obs/api/studio/audio/{ov_id}", headers={"X-CSRF-Token": csrf})
    assert del_ov.status_code == 200
    assert (del_ov.get_json() or {}).get("restored_builtin") is True

    # 커스텀 row 삭제 후 내장 슬롯만 남았을 때 보호 검증 (DB에 file_name='' 인 builtin row 가 있는 경우 400)
    with database.tenant_obs_db_context(
        database.get_tenant_by_slug("audio-shop")["obs_db_path"],
        tenant_slug="audio-shop",
    ):
        b_row = database.upsert_studio_sound(
            slot_key="sfx_fanfare",
            kind="SFX",
            label="당첨 팡파레",
            emoji="🎉",
            is_builtin=True,
            file_name="",
        )
    del_builtin = client.delete(
        f"/audio-shop/obs/api/studio/audio/{b_row['id']}",
        headers={"X-CSRF-Token": csrf},
    )
    assert del_builtin.status_code == 400
    assert (del_builtin.get_json() or {}).get("code") == "BUILTIN_PROTECTED"

    # 4) 매직바이트 스푸핑(.exe 위장 .mp3) & 비허용 확장자 -> 400
    spoof = client.post(
        "/audio-shop/obs/api/studio/audio/upload",
        headers={"X-CSRF-Token": csrf},
        data={"file": (io.BytesIO(b"MZ\x90\x00NOT_AN_MP3_FILE"), "malware.mp3"), "kind": "SFX"},
        content_type="multipart/form-data",
    )
    assert spoof.status_code == 400
    assert (spoof.get_json() or {}).get("code") == "INVALID_AUDIO_MAGIC"

    bad_ext = client.post(
        "/audio-shop/obs/api/studio/audio/upload",
        headers={"X-CSRF-Token": csrf},
        data={"file": (io.BytesIO(b"MZ\x90\x00"), "bad.exe"), "kind": "SFX"},
        content_type="multipart/form-data",
    )
    assert bad_ext.status_code == 400
    assert (bad_ext.get_json() or {}).get("code") == "INVALID_AUDIO_FORMAT"

    # 5) 용량 초과 (SFX > 3MB -> 413, BGM > 10MB -> 413)
    big_sfx = b"RIFF\x00\x00\x00\x00WAVE" + (b"\x00" * (3 * 1024 * 1024 + 128))
    r_big_sfx = client.post(
        "/audio-shop/obs/api/studio/audio/upload",
        headers={"X-CSRF-Token": csrf},
        data={"file": (io.BytesIO(big_sfx), "huge_sfx.wav"), "kind": "SFX"},
        content_type="multipart/form-data",
    )
    assert r_big_sfx.status_code == 413
    assert (r_big_sfx.get_json() or {}).get("code") == "PAYLOAD_TOO_LARGE"

    big_bgm = b"ID3\x03\x00\x00\x00\x00\x00\x10" + (b"\x00" * (10 * 1024 * 1024 + 128))
    r_big_bgm = client.post(
        "/audio-shop/obs/api/studio/audio/upload",
        headers={"X-CSRF-Token": csrf},
        data={"file": (io.BytesIO(big_bgm), "huge_bgm.mp3"), "kind": "BGM"},
        content_type="multipart/form-data",
    )
    assert r_big_bgm.status_code == 413
    assert (r_big_bgm.get_json() or {}).get("code") == "PAYLOAD_TOO_LARGE"

    # 6) 믹서/덕킹 설정 영속성 검증
    set_resp = client.post(
        "/audio-shop/obs/api/studio/audio/settings",
        headers={"X-CSRF-Token": csrf},
        json={
            "bgm_volume": 0.45,
            "sfx_volume": 0.9,
            "ducking_enabled": True,
            "duck_ratio": 0.2,
            "speech_threshold_db": -32.0,
        },
    )
    assert set_resp.status_code == 200
    r_after = client.get("/audio-shop/obs/api/studio/audio").get_json()
    assert r_after["settings"]["bgm_volume"] == 0.45
    assert r_after["settings"]["duck_ratio"] == 0.2
    assert r_after["settings"]["speech_threshold_db"] == -32.0


def test_r3_auto_ducking_engine_state_transitions_via_node():
    js_path = os.path.join(ROOT_DIR, "static", "js", "studio_audio_mixer.js")
    assert os.path.isfile(js_path)

    script = r"""
    const fs = require('fs');
    global.window = global;
    global.document = {
        querySelector: () => null,
        querySelectorAll: () => [],
        getElementById: () => null,
        addEventListener: () => {},
        createElement: () => ({ textContent: '', innerHTML: '' })
    };
    eval(fs.readFileSync(process.argv[1], 'utf8'));

    const Engine = global.AutoDuckingEngine;
    const eng = new Engine({
        baseVolume: 0.4,
        duckRatio: 0.25,
        speechThresholdDb: -34,
        attackMs: 120,
        holdMs: 650,
        releaseMs: 600,
        enabled: true
    });

    const s0 = eng.updateSpeechLevelDb(-55, 1000);
    const s1 = eng.updateSpeechLevelDb(-18, 1100); // 발화 시작 -> DUCKED
    const s2 = eng.updateSpeechLevelDb(-18, 1250); // attackMs(120ms) 경과 -> 0.4 * 0.25 = 0.1 도달
    const s3 = eng.updateSpeechLevelDb(-55, 1600); // 무음이지만 holdMs(650ms) 미만 -> DUCKED 유지
    const s4 = eng.updateSpeechLevelDb(-55, 1950); // holdMs(650ms) 경과 -> IDLE 복귀 램프 시작
    const s5 = eng.updateSpeechLevelDb(-55, 2600); // releaseMs(600ms) 완료 -> baseVolume(0.4) 복원

    console.log(JSON.stringify({ s0, s1, s2, s3, s4, s5 }));
    """
    proc = subprocess.run(
        ["node", "-e", script, js_path],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=15,
    )
    assert proc.returncode == 0, proc.stderr
    res = json.loads(proc.stdout.strip())
    assert res["s0"]["state"] == "IDLE" and res["s0"]["gain"] == pytest.approx(0.4, abs=1e-4)
    assert res["s1"]["state"] == "DUCKED" and res["s1"]["isDucked"] is True
    assert res["s2"]["state"] == "DUCKED" and res["s2"]["gain"] == pytest.approx(0.1, abs=1e-4)
    assert res["s3"]["state"] == "DUCKED" and res["s3"]["gain"] == pytest.approx(0.1, abs=1e-4)
    assert res["s4"]["state"] == "IDLE" and res["s4"]["isDucked"] is False
    assert res["s5"]["state"] == "IDLE" and res["s5"]["gain"] == pytest.approx(0.4, abs=1e-4)


# =====================================================================
# R4. 9:16 하이라이트 클립 FFmpeg 정규화/트림, CRUD, 100MB 413 & 지연 스키마 가드
# =====================================================================

def test_r4_clips_ffmpeg_vertical_normalization_trim_and_crud(isolated_env):
    user_a, _ = _create_approved_tenant("clip-shop", "clip_owner", isolated_env)
    client = live_commerce_server.app.test_client()
    csrf = _set_studio_session(client, user_a)

    ffmpeg_exe = studio_assist_core.resolve_ffmpeg_exe()
    assert ffmpeg_exe, "테스트 환경에 ffmpeg 가 필요합니다."

    # 1) 실제 16:9 (640x360) 7초 MP4 생성 후 clip_window_sec=4 로 업로드 -> 720x1280 (9:16) & ~4초 트림 검증
    sample_mp4 = os.path.join(isolated_env, "sample_16_9.mp4")
    gen = subprocess.run(
        [
            ffmpeg_exe, "-y",
            "-f", "lavfi", "-i", "color=c=indigo:s=640x360:d=7:r=15",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-movflags", "+faststart",
            sample_mp4,
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert gen.returncode == 0, gen.stderr
    with open(sample_mp4, "rb") as f:
        mp4_bytes = f.read()

    up = client.post(
        "/clip-shop/obs/api/studio/clips",
        headers={"X-CSRF-Token": csrf},
        data={
            "file": (io.BytesIO(mp4_bytes), "highlight_16_9.mp4"),
            "title": "니트 핏 하이라이트",
            "product_name": "코튼 니트",
            "clip_window_sec": "5",
            "normalize": "1",
        },
        content_type="multipart/form-data",
    )
    assert up.status_code == 201, up.get_data(as_text=True)
    up_json = up.get_json()
    assert up_json["ffmpeg_applied"] is True
    clip = up_json["clip"]
    assert clip["width"] == 720
    assert clip["height"] == 1280
    assert clip["aspect_ratio"] == "9:16"
    assert clip["duration_sec"] <= 5.8

    # 2) 목록 조회, attachment & inline 다운로드, 삭제
    lst = client.get("/clip-shop/obs/api/studio/clips")
    assert lst.status_code == 200
    clips = (lst.get_json() or {}).get("clips") or []
    assert len(clips) == 1
    assert clips[0]["id"] == clip["id"]

    dl_attach = client.get(f"/clip-shop/obs/api/studio/clips/{clip['id']}/download")
    assert dl_attach.status_code == 200
    assert "attachment" in (dl_attach.headers.get("Content-Disposition") or "").lower()
    assert dl_attach.headers.get("X-Content-Type-Options") == "nosniff"
    assert dl_attach.data[4:8] == b"ftyp"

    dl_inline = client.get(f"/clip-shop/obs/api/studio/clips/{clip['id']}/download?inline=1")
    assert dl_inline.status_code == 200
    assert "attachment" not in (dl_inline.headers.get("Content-Disposition") or "").lower()

    del_resp = client.delete(
        f"/clip-shop/obs/api/studio/clips/{clip['id']}",
        headers={"X-CSRF-Token": csrf},
    )
    assert del_resp.status_code == 200
    assert (client.get("/clip-shop/obs/api/studio/clips").get_json() or {})["total_count"] == 0


def test_r4_clips_validation_100mb_413_and_lazy_schema_guard(isolated_env):
    user_a, tenant_a = _create_approved_tenant("legacy-shop", "legacy_owner", isolated_env)
    client = live_commerce_server.app.test_client()
    csrf = _set_studio_session(client, user_a)

    # 1) 잘못된 확장자 / 매직바이트 스푸핑 -> 400
    r_bad_ext = client.post(
        "/legacy-shop/obs/api/studio/clips",
        headers={"X-CSRF-Token": csrf},
        data={"file": (io.BytesIO(b"\x1a\x45\xdf\xa3TEST"), "clip.avi")},
        content_type="multipart/form-data",
    )
    assert r_bad_ext.status_code == 400
    assert (r_bad_ext.get_json() or {}).get("code") == "INVALID_CLIP_FORMAT"

    r_bad_magic = client.post(
        "/legacy-shop/obs/api/studio/clips",
        headers={"X-CSRF-Token": csrf},
        data={"file": (io.BytesIO(b"NOT_WEBM_HEADER_1234"), "fake.webm")},
        content_type="multipart/form-data",
    )
    assert r_bad_magic.status_code == 400
    assert (r_bad_magic.get_json() or {}).get("code") == "INVALID_CLIP_MAGIC"

    # 2) >100MB 업로드 -> Flask 413 JSON 핸들러 (PAYLOAD_TOO_LARGE)
    over_100mb = b"\x1a\x45\xdf\xa3" + (b"\x00" * (100 * 1024 * 1024 + 512))
    r_413 = client.post(
        "/legacy-shop/obs/api/studio/clips",
        headers={"X-CSRF-Token": csrf},
        data={"file": (io.BytesIO(over_100mb), "huge.webm")},
        content_type="multipart/form-data",
    )
    assert r_413.status_code == 413
    j_413 = r_413.get_json() or {}
    assert j_413.get("status") == "error"
    assert j_413.get("code") == "PAYLOAD_TOO_LARGE"

    # 3) 기존 구버전 테넌트 obs.db(studio_sounds / highlight_clips 미존재) 지연 스키마 가드 검증
    conn = sqlite3.connect(tenant_a["obs_db_path"])
    try:
        conn.execute("DROP TABLE IF EXISTS studio_sounds")
        conn.execute("DROP TABLE IF EXISTS highlight_clips")
        conn.commit()
    finally:
        conn.close()
    with database._assist_tables_lock:
        database._assist_tables_ready.clear()

    assert client.get("/legacy-shop/obs/api/studio/audio").status_code == 200
    assert client.get("/legacy-shop/obs/api/studio/clips").status_code == 200


# =====================================================================
# R5. 오프라인 실시간 채팅 분위기 분석 → 모바일 호스트 1줄 팁
# =====================================================================

def test_r5_offline_chat_mood_analyzer_and_host_apis(isolated_env, monkeypatch):
    # 외부 네트워크/HTTP 호출 원천 차단 (외부 AI/LLM API 호출 0회 증명)
    def _forbid_network(*args, **kwargs):
        raise AssertionError("오프라인 채팅 분석 중 외부 네트워크 호출이 감지되었습니다!")

    monkeypatch.setattr(urllib.request, "urlopen", _forbid_network)

    # 1) 봇/관리자/OFFICIAL 메시지 필터링 검증
    bot_only = [
        {"sender": "방송관리자", "message": "사이즈 M L 무료배송 안내", "category": "CHAT", "chat_time": "2026-12-16 14:50:00"},
        {"sender": "SYSTEM", "message": "배송비 무료 이벤트", "category": "CHAT", "chat_time": "2026-12-16 14:50:01"},
        {"sender": "📢 공지봇", "message": "사이즈 XL 추가", "category": "CHAT", "chat_time": "2026-12-16 14:50:02"},
        {"sender": "🎤 호스트", "message": "배송비 4천원입니다", "category": "CHAT", "chat_time": "2026-12-16 14:50:03"},
        {"sender": "매니저", "message": "사이즈 M L 재고", "category": "OFFICIAL", "chat_time": "2026-12-16 14:50:04"},
    ]
    res_bot = chat_mood_analyzer.analyze_recent_chats(bot_only)
    assert res_bot["has_tip"] is False
    assert res_bot["sample_count"] == 0

    # 2) 사이즈(M/L) 급증 -> 1줄 팁
    size_chats = [
        {"sender": "시청자1", "message": "1번 상품 M 사이즈 어깨 품 어떤가요?", "category": "CHAT", "chat_time": "2026-12-16 14:52:00"},
        {"sender": "시청자2", "message": "키 168인데 L 사이즈랑 M 중에 추천해주세요", "category": "CHAT", "chat_time": "2026-12-16 14:52:10"},
        {"sender": "시청자3", "message": "정사이즈인가요? M 기장 궁금해요", "category": "CHAT", "chat_time": "2026-12-16 14:52:20"},
    ]
    res_size = chat_mood_analyzer.analyze_recent_chats(size_chats)
    assert res_size["has_tip"] is True
    assert res_size["category"] == "SIZE_FIT"
    assert "사이즈(M/L)" in res_size["badge_text"]

    # 3) 배송비 급증 -> 1줄 팁 & /api/host/data, /api/host/chat-tip 연동 검증
    user_a, tenant_a = _create_approved_tenant("tip-shop", "tip_owner", isolated_env)
    with database.tenant_obs_db_context(tenant_a["obs_db_path"], tenant_slug="tip-shop"):
        database.save_chat("YOUTUBE", "손님1", "배송비 얼마인가요?", category="CHAT", dedup_window_sec=0)
        database.save_chat("YOUTUBE", "손님2", "오늘 주문하면 무료배송 되나요? 배송비 궁금", category="CHAT", dedup_window_sec=0)
        database.save_chat("TIKTOK", "손님3", "제주도 배송비 추가되나요?", category="CHAT", dedup_window_sec=0)

    client = live_commerce_server.app.test_client()
    _set_studio_session(client, user_a)

    r_host = client.get("/tip-shop/obs/api/host/data")
    assert r_host.status_code == 200
    host_tip = (r_host.get_json() or {}).get("host_tip") or {}
    assert host_tip.get("has_tip") is True
    assert host_tip.get("category") == "SHIPPING"
    assert "배송비" in host_tip.get("badge_text", "")

    r_tip = client.get("/tip-shop/obs/api/host/chat-tip")
    assert r_tip.status_code == 200
    tip_only = (r_tip.get_json() or {}).get("tip") or {}
    assert tip_only.get("tip_id") == host_tip.get("tip_id")
    assert "배송비" in tip_only.get("badge_text", "")


# =====================================================================
# R6. 테넌트 교차 격리, CSRF, 미인증 차단, 경로 순회 방어, 비공개 저장 위치
# =====================================================================

def test_r6_tenant_isolation_csrf_auth_traversal_and_private_storage(isolated_env):
    user_a, tenant_a = _create_approved_tenant("iso-a", "owner_a", isolated_env)
    user_b, tenant_b = _create_approved_tenant("iso-b", "owner_b", isolated_env)

    anon = live_commerce_server.app.test_client()
    c_a = live_commerce_server.app.test_client()
    c_b = live_commerce_server.app.test_client()
    csrf_a = _set_studio_session(c_a, user_a)
    csrf_b = _set_studio_session(c_b, user_b)

    # 1) 미인증 요청 차단 (401)
    for method, url in [
        ("GET", "/iso-a/obs/api/studio/preflight"),
        ("GET", "/iso-a/obs/api/studio/scenes"),
        ("POST", "/iso-a/obs/api/studio/scene"),
        ("GET", "/iso-a/obs/api/studio/audio"),
        ("GET", "/iso-a/obs/api/studio/clips"),
        ("GET", "/iso-a/obs/api/host/chat-tip"),
    ]:
        resp = anon.open(url, method=method)
        assert resp.status_code == 401, f"{method} {url} -> {resp.status_code}"

    # 2) CSRF 누락/불일치 차단 (403 CSRF_INVALID)
    for url, payload in [
        ("/iso-a/obs/api/studio/preflight/payment-account", {"bank_name": "국민", "account_number": "123456", "account_holder": "홍"}),
        ("/iso-a/obs/api/studio/scene", {"scene_id": "waiting"}),
        ("/iso-a/obs/api/studio/audio/settings", {"bgm_volume": 0.5}),
    ]:
        no_csrf = c_a.post(url, json=payload)
        assert no_csrf.status_code == 403
        assert (no_csrf.get_json() or {}).get("code") == "CSRF_INVALID"

    # 3) 테넌트 A 음원 및 클립 업로드 -> static/ 외 비공개 경로에 저장 검증
    wav_bytes = studio_assist_core.generate_builtin_wav_bytes("sfx_order_thanks")
    up_aud = c_a.post(
        "/iso-a/obs/api/studio/audio/upload",
        headers={"X-CSRF-Token": csrf_a},
        data={"file": (io.BytesIO(wav_bytes), "a_sound.wav"), "kind": "SFX", "label": "A전용음원"},
        content_type="multipart/form-data",
    )
    assert up_aud.status_code == 201
    aud_a = up_aud.get_json()["sound"]

    webm_bytes = b"\x1a\x45\xdf\xa3" + b"\x00" * 128
    up_clip = c_a.post(
        "/iso-a/obs/api/studio/clips",
        headers={"X-CSRF-Token": csrf_a},
        data={"file": (io.BytesIO(webm_bytes), "a_clip.webm"), "title": "A전용클립"},
        content_type="multipart/form-data",
    )
    assert up_clip.status_code == 201
    clip_a = up_clip.get_json()["clip"]

    expected_aud_path = os.path.join(isolated_env, "data", "tenants", "iso-a", "audio", aud_a["file_name"])
    expected_clip_path = os.path.join(isolated_env, "data", "tenants", "iso-a", "clips", clip_a["file_name"])
    assert os.path.isfile(expected_aud_path)
    assert os.path.isfile(expected_clip_path)
    assert not os.path.exists(os.path.join(ROOT_DIR, "static", aud_a["file_name"]))
    assert not os.path.exists(os.path.join(ROOT_DIR, "static", clip_a["file_name"]))

    # 4) 테넌트 B 세션으로 테넌트 A URL 접근(403) 및 B URL에서 A 리소스 ID 접근/삭제(404) 차단
    assert c_b.get("/iso-a/obs/api/studio/audio").status_code == 403
    assert c_b.get("/iso-a/obs/api/studio/clips").status_code == 403
    assert c_b.post("/iso-a/obs/api/studio/scene", headers={"X-CSRF-Token": csrf_b}, json={"scene_id": "closing"}).status_code == 403

    assert c_b.get(f"/iso-b/obs/api/studio/audio/{aud_a['id']}/file").status_code == 404
    assert c_b.delete(f"/iso-b/obs/api/studio/audio/{aud_a['id']}", headers={"X-CSRF-Token": csrf_b}).status_code == 404
    assert c_b.get(f"/iso-b/obs/api/studio/clips/{clip_a['id']}/download").status_code == 404
    assert c_b.delete(f"/iso-b/obs/api/studio/clips/{clip_a['id']}", headers={"X-CSRF-Token": csrf_b}).status_code == 404

    # 5) 경로 순회(Path Traversal) 방어 검증
    for bad_name in ("../secret.wav", "..\\secret.wav", "sub/file.webm", "", "."):
        with pytest.raises(ValueError):
            studio_assist_core.resolve_safe_media_path("audio", bad_name, tenant_slug="iso-a", base_dir=isolated_env)
        with pytest.raises(ValueError):
            studio_assist_core.resolve_safe_media_path("clips", bad_name, tenant_slug="iso-a", base_dir=isolated_env)


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js runtime required for studio_assist.js VM check")
def test_r1_js_get_client_media_signals_live_img_and_standby_guard_via_node():
    """[M3] studio_assist.js getClientMediaSignals()가 활성 #monitorStreamImg/#cam1MultiviewImg 라이브 프레임은
    client_cam='1'로 감지하고, 대기(standby)/미로드/숨김/플레이스홀더 상태에서는 client_cam='0'을 반환하는지 검증."""
    assist_js_path = os.path.join(ROOT_DIR, "static", "js", "studio_assist.js")
    assert os.path.isfile(assist_js_path)

    js_probe = r"""
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

function makeImgEl(overrides = {}) {
    const classes = new Set(overrides.classes || []);
    const attrs = Object.assign({}, overrides.attrs || {});
    const srcVal = overrides.src !== undefined ? overrides.src : '/guest1/obs/api/camera/latest-frame?cam=1&t=1';
    if (attrs.src === undefined && overrides.omitSrcAttr !== true) {
        attrs.src = srcVal;
    }
    return {
        style: Object.assign({ display: 'block' }, overrides.style || {}),
        dataset: Object.assign({}, overrides.dataset || {}),
        classList: {
            contains: (c) => classes.has(c),
        },
        src: srcVal,
        complete: overrides.complete !== undefined ? overrides.complete : true,
        naturalWidth: overrides.naturalWidth !== undefined ? overrides.naturalWidth : 360,
        naturalHeight: overrides.naturalHeight !== undefined ? overrides.naturalHeight : 640,
        getAttribute(name) {
            return Object.prototype.hasOwnProperty.call(attrs, name) ? attrs[name] : null;
        },
    };
}

let elements = {};
let telemetryState = { isCameraConnected: true, audioDb: -60, localPcDb: -60, audioLevelPct: 0, localPcLevelPct: 0, micSource: 'none' };

const sandbox = {
    console, Date, Math, Number, String, Boolean, Array, Object, Set, Map,
    setTimeout: () => 0,
    clearTimeout: () => {},
    setInterval: () => 0,
    clearInterval: () => {},
    fetch: async () => ({ ok: true, json: async () => ({}) }),
    getStudioTelemetryState: () => telemetryState,
    getStudioMicStream: () => null,
    document: {
        getElementById: (id) => elements[id] || null,
        querySelector: () => null,
        querySelectorAll: () => [],
        addEventListener: () => {},
        createElement: () => ({ style: {}, className: '', children: [], appendChild() {} }),
    },
};
sandbox.window = sandbox;
sandbox.globalThis = sandbox;

vm.runInNewContext(fs.readFileSync(process.env.ASSIST_JS_PATH, 'utf8'), sandbox);

const { StudioAssist } = sandbox;
assert.equal(typeof StudioAssist.getClientMediaSignals, 'function', 'StudioAssist.getClientMediaSignals must be exported');

// 1) 활성 #monitorStreamImg 라이브 프레임 -> client_cam === '1'
elements = { monitorStreamImg: makeImgEl() };
telemetryState = { isCameraConnected: true };
assert.equal(StudioAssist.getClientMediaSignals().client_cam, '1');

// 2) 활성 #cam1MultiviewImg 라이브 프레임 (#monitorStreamImg 없음) -> client_cam === '1'
elements = { cam1MultiviewImg: makeImgEl() };
telemetryState = { isCameraConnected: true };
assert.equal(StudioAssist.getClientMediaSignals().client_cam, '1');

// 3) 텔레메트리 비활성(tel === null) + 정상 라이브 <img> -> client_cam === '1'
sandbox.getStudioTelemetryState = () => null;
elements = { monitorStreamImg: makeImgEl() };
assert.equal(StudioAssist.getClientMediaSignals().client_cam, '1');
sandbox.getStudioTelemetryState = () => telemetryState;

// 4) 대기 플레이스홀더 상태들 -> 모두 client_cam === '0'
const standbyCases = [
    {
        name: 'tel.isCameraConnected === false with 720x1280 waiting frame',
        tel: { isCameraConnected: false },
        els: {
            monitorStreamImg: makeImgEl({ naturalWidth: 720, naturalHeight: 1280 }),
            cam1MultiviewImg: makeImgEl({ naturalWidth: 720, naturalHeight: 1280 }),
        },
    },
    {
        name: 'data-standby="1"',
        tel: null,
        els: { monitorStreamImg: makeImgEl({ dataset: { standby: '1' } }) },
    },
    {
        name: 'data-placeholder="1"',
        tel: null,
        els: { cam1MultiviewImg: makeImgEl({ dataset: { placeholder: '1' } }) },
    },
    {
        name: 'class="is-standby"',
        tel: null,
        els: { monitorStreamImg: makeImgEl({ classes: ['is-standby'] }) },
    },
    {
        name: 'class="is-placeholder"',
        tel: null,
        els: { cam1MultiviewImg: makeImgEl({ classes: ['is-placeholder'] }) },
    },
    {
        name: 'standby URL',
        tel: null,
        els: { monitorStreamImg: makeImgEl({ src: '/static/images/camera_standby.jpg' }) },
    },
    {
        name: 'placeholder URL',
        tel: null,
        els: { cam1MultiviewImg: makeImgEl({ src: '/static/images/placeholder_cam.png' }) },
    },
    {
        name: 'waiting-frame URL',
        tel: null,
        els: { monitorStreamImg: makeImgEl({ src: '/api/camera/waiting-frame?cam=1' }) },
    },
    {
        name: 'complete === false',
        tel: null,
        els: { monitorStreamImg: makeImgEl({ complete: false }) },
    },
    {
        name: 'naturalWidth === 0',
        tel: null,
        els: { monitorStreamImg: makeImgEl({ naturalWidth: 0, naturalHeight: 0 }) },
    },
    {
        name: 'display: none',
        tel: null,
        els: { monitorStreamImg: makeImgEl({ style: { display: 'none' } }) },
    },
    {
        name: 'empty src',
        tel: null,
        els: { monitorStreamImg: makeImgEl({ src: '   ' }) },
    },
];

for (const tc of standbyCases) {
    telemetryState = tc.tel;
    elements = tc.els;
    const sig = StudioAssist.getClientMediaSignals();
    assert.equal(sig.client_cam, '0', `Expected client_cam='0' for standby case: ${tc.name}`);
}

console.log('ASSIST_SIGNALS_OK');
"""
    env = dict(os.environ, ASSIST_JS_PATH=assist_js_path)
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", js_probe],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=15,
    )
    assert proc.returncode == 0, f"Node assist probe failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}"
    assert "ASSIST_SIGNALS_OK" in proc.stdout

