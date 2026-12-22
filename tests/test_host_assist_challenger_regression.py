# -*- coding: utf-8 -*-
"""
Gate 2 Challenger 회귀 테스트 스위트 (R1~R6 경계값·보안·격리·JS 상태머신):
1. R6: 분양 테넌트(SELLER)가 프리픽스 없는 /api/studio/* 및 /api/host/* 로 본사(HQ) DB/미디어에 접근·삭제 차단 (403 TENANT_FORBIDDEN)
2. R3 JS: studio_audio_mixer.js renderAudioManagerList / renderSfxPadGrids 따옴표 이스케이프 및 data-* 이벤트 위임(XSS 차단)
3. R3 JS: AutoDuckingEngine.updateSpeechLevelDb(null/""/false/NaN/Infinity) 0dB 오인 덕킹 방지 및 경계값
4. R5: chat_mood_analyzer 40건 이상의 공식/봇 메시지(📢/🎤/OFFICIAL) 유입 시 시청자 채팅 팁 누락 방지
5. R1: client_mic_db=inf/-inf/nan/경계값(-55.0 vs -54.9) 마이크 점검 우회 차단
6. R3: replace_id 및 slot_key 교체 시 대상 음원의 kind(SFX 3MB / BGM 10MB) 용량 한도 엄격 적용
7. R1: 입금 계좌 2회 연속 저장 시 payment_template 자동 갱신 및 사용자 커스텀 템플릿 보존
"""

import io
import json
import os
import shutil
import socket
import subprocess
import sys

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
def isolated_env(tmp_path, monkeypatch):
    base_dir = str(tmp_path)
    obs_db_path = os.path.join(base_dir, "live_commerce.db")
    mall_db_path = os.path.join(base_dir, "shopping_mall.db")

    monkeypatch.setattr(database, "DB_PATH", obs_db_path)
    database.init_db(reset=True, db_path=obs_db_path)
    database.ensure_default_studio_admin()

    monkeypatch.setattr(mall_database, "MALL_DB_PATH", mall_db_path)
    mall_database.init_mall_db(db_path=mall_db_path, create_default_admin=True)
    monkeypatch.setattr(tenant_provisioning, "PROJECT_ROOT", base_dir)

    tenant_runtime._tenant_token_epochs.clear()
    tenant_runtime._tenant_stream_stopped.clear()
    tenant_runtime._tenant_runtime_states.clear()
    live_commerce_server._cached_tenant_cam_tokens.clear()
    live_commerce_server._cached_tenant_ov_tokens.clear()
    security_core.rate_limiter._hits.clear()
    with database._assist_tables_lock:
        database._assist_tables_ready.clear()

    live_commerce_server.app.config["TESTING"] = True
    return base_dir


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
    csrf_tok = "csrf-reg-" + str(user.get("username") or "u")
    with client.session_transaction() as sess:
        sess["studio_user_id"] = user["id"]
        sess["studio_role"] = user["role"]
        sess["studio_username"] = user["username"]
        sess["studio_tenant_slug"] = user.get("tenant_slug") or ""
        sess["_csrf_token"] = csrf_tok
    return csrf_tok


# ---------------------------------------------------------------------
# 1. R6: 테넌트 계정의 무프리픽스 /api/studio/* · /api/host/* 우회 차단
# ---------------------------------------------------------------------

def test_r6_tenant_cannot_access_or_delete_hq_via_unprefixed_studio_routes(isolated_env):
    user_b, _ = _create_approved_tenant("shop-b", "owner_b", isolated_env)
    admin_user = database.get_studio_user_by_id(1) or {
        "id": 1,
        "role": "ADMIN",
        "username": "admin",
        "tenant_slug": "",
    }

    c_hq = live_commerce_server.app.test_client()
    c_b = live_commerce_server.app.test_client()
    csrf_hq = _set_studio_session(c_hq, admin_user)
    csrf_b = _set_studio_session(c_b, user_b)

    wav_bytes = studio_assist_core.generate_builtin_wav_bytes("sfx_clap")
    hq_aud = c_hq.post(
        "/api/studio/audio/upload",
        data={"file": (io.BytesIO(wav_bytes), "hq_only.wav"), "kind": "SFX", "label": "본사전용음원"},
        headers={"X-CSRF-Token": csrf_hq},
        content_type="multipart/form-data",
    )
    assert hq_aud.status_code == 201
    hq_aud_id = hq_aud.get_json()["sound"]["id"]

    fake_webm = b"\x1a\x45\xdf\xa3" + b"\x00" * 128
    hq_clip = c_hq.post(
        "/api/studio/clips",
        data={"file": (io.BytesIO(fake_webm), "hq_clip.webm"), "title": "본사전용클립"},
        headers={"X-CSRF-Token": csrf_hq},
        content_type="multipart/form-data",
    )
    assert hq_clip.status_code == 201
    hq_clip_id = hq_clip.get_json()["clip"]["id"]

    blocked_calls = [
        c_b.get("/api/studio/preflight"),
        c_b.post("/api/studio/preflight/payment-account", json={"bank_name": "국민은행", "account_number": "123456", "account_holder": "침입자"}, headers={"X-CSRF-Token": csrf_b}),
        c_b.get("/api/studio/scenes"),
        c_b.post("/api/studio/scene", json={"scene_id": "closing"}, headers={"X-CSRF-Token": csrf_b}),
        c_b.get("/api/studio/audio"),
        c_b.get(f"/api/studio/audio/{hq_aud_id}/file"),
        c_b.delete(f"/api/studio/audio/{hq_aud_id}", headers={"X-CSRF-Token": csrf_b}),
        c_b.post(
            "/api/studio/audio/upload",
            data={"file": (io.BytesIO(wav_bytes), "hijack.wav"), "kind": "SFX", "replace_id": str(hq_aud_id)},
            headers={"X-CSRF-Token": csrf_b},
            content_type="multipart/form-data",
        ),
        c_b.get("/api/studio/clips"),
        c_b.get(f"/api/studio/clips/{hq_clip_id}/download"),
        c_b.delete(f"/api/studio/clips/{hq_clip_id}", headers={"X-CSRF-Token": csrf_b}),
        c_b.get("/api/host/chat-tip"),
        c_b.get("/api/host/data"),
    ]
    for resp in blocked_calls:
        assert resp.status_code == 403, f"Expected 403 TENANT_FORBIDDEN, got {resp.status_code}: {resp.get_data(as_text=True)}"
        assert (resp.get_json() or {}).get("code") == "TENANT_FORBIDDEN"

    # 본인 테넌트 prefix에서는 정상 조회 가능하며 본사 리소스는 훼손되지 않음
    assert c_b.get("/shop-b/obs/api/studio/audio").status_code == 200
    assert c_b.get(f"/shop-b/obs/api/studio/audio/{hq_aud_id}/file").status_code == 404
    assert c_b.get(f"/shop-b/obs/api/studio/clips/{hq_clip_id}/download").status_code == 404
    assert c_hq.get(f"/api/studio/audio/{hq_aud_id}/file").status_code == 200
    assert c_hq.get(f"/api/studio/clips/{hq_clip_id}/download").status_code == 200


# ---------------------------------------------------------------------
# 2 & 3. R3 JS: AutoDuckingEngine 강건성 & XSS 이스케이프 / 이벤트 위임
# ---------------------------------------------------------------------

@pytest.mark.skipif(not shutil.which("node"), reason="Node.js runtime required for studio_audio_mixer.js VM check")
def test_r3_js_auto_ducking_non_numeric_and_audio_list_xss():
    mixer_js_path = os.path.join(ROOT_DIR, "static", "js", "studio_audio_mixer.js")
    js_probe = r"""
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

function makeElement(tag = 'div') {
    return {
        tagName: tag.toUpperCase(),
        style: {},
        dataset: {},
        classList: {
            _set: new Set(),
            add(...c) { c.forEach((x) => this._set.add(x)); },
            remove(...c) { c.forEach((x) => this._set.delete(x)); },
            toggle(c, f) { if (f === undefined) { this._set.has(c) ? this._set.delete(c) : this._set.add(c); } else if (f) { this._set.add(c); } else { this._set.delete(c); } }
        },
        _innerHTML: '',
        listeners: {},
        get innerHTML() { return this._innerHTML; },
        set innerHTML(v) { this._innerHTML = String(v ?? ''); },
        addEventListener(evt, fn) { (this.listeners[evt] = this.listeners[evt] || []).push(fn); },
        setAttribute() {},
        getAttribute() { return ''; },
        querySelectorAll() { return []; },
        querySelector() { return null; }
    };
}

const listEl = makeElement('div');
const sfxGridEl = makeElement('div');
const sandbox = {
    console, Date, Math, Number, String, Boolean, Array, Object, Map, Set, Float32Array,
    setTimeout, clearTimeout, setInterval, clearInterval,
    fetch: async () => ({
        ok: true,
        json: async () => ({
            status: 'ok',
            sfx: [{
                id: 7,
                slot_key: 'custom_sfx_7',
                kind: 'SFX',
                label: "evil'); alert('XSS\" onclick=\"alert(2)",
                emoji: '🔊',
                is_builtin: false,
                is_custom: true,
                original_filename: "a'b\"<script>.wav",
                file_size: 2048
            }],
            bgm: []
        })
    }),
    document: {
        createElement: (t) => makeElement(t),
        querySelector: () => null,
        querySelectorAll: () => [],
        getElementById: (id) => {
            if (id === 'audioLibraryList') return listEl;
            if (id === 'sfxPadGrid') return sfxGridEl;
            return null;
        },
        addEventListener: () => {}
    }
};
sandbox.window = sandbox;

const code = fs.readFileSync(process.env.MIXER_JS_PATH, 'utf8');
vm.runInNewContext(code, sandbox);

const { AutoDuckingEngine, StudioAudioMixer } = sandbox;

// 1) null / "" / "  " / false / true / undefined / NaN / Infinity must NOT trigger DUCKED
for (const badDb of [null, undefined, '', '   ', false, true, 'not-a-number', NaN, Infinity, -Infinity]) {
    const eng = new AutoDuckingEngine({ baseVolume: 0.35, speechThresholdDb: -34.0, attackMs: 120, holdMs: 650, releaseMs: 600 });
    const st = eng.updateSpeechLevelDb(badDb, 5000);
    assert.equal(st.state, 'IDLE', `badDb=${String(badDb)} should stay IDLE`);
    assert.equal(st.lastDb, -60.0, `badDb=${String(badDb)} should normalize to -60.0`);
    assert.ok(Number.isFinite(st.gain) && Math.abs(st.gain - 0.35) < 0.001);
}

// 2) Rapid flicker & exact threshold (-34.0 vs -34.01) & holdMs (649 vs 650)
const eng2 = new AutoDuckingEngine({ baseVolume: 0.4, speechThresholdDb: -34.0, attackMs: 120, holdMs: 650, releaseMs: 600 });
assert.equal(eng2.updateSpeechLevelDb(-34.01, 1000).state, 'IDLE');
assert.equal(eng2.updateSpeechLevelDb(-34.0, 1050).state, 'DUCKED');
assert.equal(eng2.updateSpeechLevelDb(-50.0, 1699).state, 'DUCKED');
assert.equal(eng2.updateSpeechLevelDb(-50.0, 1700).state, 'IDLE');
assert.ok(Math.abs(eng2.updateSpeechLevelDb(-50.0, 2300).gain - 0.4) < 0.001);

// 3) XSS check in renderAudioManagerList & renderSfxPadGrids
await StudioAudioMixer.reloadLibrary();
assert.ok(!/\sonclick\s*=\s*["']/i.test(listEl.innerHTML), 'renderAudioManagerList must not emit inline onclick attributes');
assert.ok(!/\sonclick\s*=\s*["']/i.test(sfxGridEl.innerHTML), 'renderSfxPadGrids must not emit inline onclick attributes');
assert.ok(listEl.innerHTML.includes('&#39;') && listEl.innerHTML.includes('&quot;'), 'quotes must be HTML-escaped');
assert.ok(listEl.innerHTML.includes('data-audio-action="replace"'), 'replace button must use data-audio-action delegation');
assert.ok(!listEl.innerHTML.includes('<script>'), 'angle brackets must be HTML-escaped');
assert.ok(Array.isArray(listEl.listeners.click) && listEl.listeners.click.length >= 1, 'delegated click listener must be bound');
console.log('JS_REGRESSION_OK');
"""
    env = dict(os.environ, MIXER_JS_PATH=mixer_js_path)
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", js_probe],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=15,
    )
    assert proc.returncode == 0, f"Node probe failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}"
    assert "JS_REGRESSION_OK" in proc.stdout


# ---------------------------------------------------------------------
# 4. R5: 40건 이상의 공식/봇 메시지가 앞단에 있어도 시청자 질문 팁 유지
# ---------------------------------------------------------------------

def test_r5_official_messages_do_not_starve_viewer_window(monkeypatch):
    def blocked(*args, **kwargs):
        raise AssertionError("외부 네트워크 호출이 금지되어 있습니다.")

    monkeypatch.setattr(socket, "socket", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)

    chats = [
        {
            "id": 200 - i,
            "sender": "📢 방송관리자" if i % 2 == 0 else "🎤 쇼호스트",
            "message": "사이즈 M L 무료배송 주문 감사드립니다",
            "category": "OFFICIAL",
            "chat_time": "2026-12-16 15:00:55",
        }
        for i in range(45)
    ] + [
        {"id": 10, "sender": "시청자1", "message": "배송비 얼마인가요?", "category": "QUESTION", "chat_time": "2026-12-16 15:00:50"},
        {"id": 9, "sender": "시청자2", "message": "무료배송 되나요?", "category": "QUESTION", "chat_time": "2026-12-16 15:00:45"},
    ]

    tip = chat_mood_analyzer.analyze_recent_chats(chats, window_limit=40, window_sec=120)
    assert tip["has_tip"] is True
    assert tip["category"] == "SHIPPING"
    assert tip["sample_count"] == 2
    assert tip["match_count"] == 2


# ---------------------------------------------------------------------
# 5. R1: client_mic_db=inf/-inf/nan 및 -55.0 경계값 우회 차단
# ---------------------------------------------------------------------

def test_r1_preflight_mic_db_non_finite_and_boundary_guards(isolated_env):
    user_a, _ = _create_approved_tenant("mic-shop", "mic_owner", isolated_env)
    client = live_commerce_server.app.test_client()
    _set_studio_session(client, user_a)

    for raw_db, expected_ok in [
        ("inf", False),
        ("-inf", False),
        ("nan", False),
        ("-55.0", False),
        ("-54.9", True),
    ]:
        r = client.get(f"/mic-shop/obs/api/studio/preflight?client_mic=1&client_mic_db={raw_db}")
        assert r.status_code == 200
        mic_chk = {c["id"]: c for c in r.get_json()["checks"]}["mic"]
        assert mic_chk["ok"] is expected_ok, f"client_mic_db={raw_db} -> {mic_chk}"

    # 코어 함수 직접 호출 시에도 비유한값 방어 확인
    for bad_float in (float("inf"), float("-inf"), float("nan")):
        direct = studio_assist_core.evaluate_preflight(client_mic=True, client_mic_db=bad_float)
        mic_direct = {c["id"]: c for c in direct["checks"]}["mic"]
        assert mic_direct["ok"] is False


# ---------------------------------------------------------------------
# 6. R3: replace_id 및 slot_key 교체 시 대상 음원의 kind(SFX 3MB / BGM 10MB) 적용
# ---------------------------------------------------------------------

def test_r3_replace_id_and_slot_key_enforce_target_kind_size_cap(isolated_env):
    user_a, _ = _create_approved_tenant("cap-shop", "cap_owner", isolated_env)
    client = live_commerce_server.app.test_client()
    csrf = _set_studio_session(client, user_a)

    small_mp3 = b"ID3\x04\x00\x00\x00\x00\x00\x00" + b"\xff\xfb\x90\x00" * 16
    four_mb_mp3 = b"ID3\x04\x00\x00\x00\x00\x00\x00" + (b"\xff\xfb\x90\x00" * (1024 * 1024))  # ~4MB (>3MB SFX, <10MB BGM)

    # 1) 커스텀 SFX & 커스텀 BGM 생성
    r_sfx = client.post(
        "/cap-shop/obs/api/studio/audio/upload",
        data={"file": (io.BytesIO(small_mp3), "s1.mp3"), "kind": "SFX", "label": "작은효과음"},
        headers={"X-CSRF-Token": csrf},
        content_type="multipart/form-data",
    )
    assert r_sfx.status_code == 201
    sfx_id = r_sfx.get_json()["sound"]["id"]

    r_bgm = client.post(
        "/cap-shop/obs/api/studio/audio/upload",
        data={"file": (io.BytesIO(small_mp3), "b1.mp3"), "kind": "BGM", "label": "작은배경음"},
        headers={"X-CSRF-Token": csrf},
        content_type="multipart/form-data",
    )
    assert r_bgm.status_code == 201
    bgm_id = r_bgm.get_json()["sound"]["id"]

    # 2) 4MB 파일로 SFX replace_id 교체 시 kind='BGM'을 넘겨도 대상이 SFX이므로 413 차단!
    r_hijack_sfx = client.post(
        "/cap-shop/obs/api/studio/audio/upload",
        data={"file": (io.BytesIO(four_mb_mp3), "big.mp3"), "kind": "BGM", "replace_id": str(sfx_id)},
        headers={"X-CSRF-Token": csrf},
        content_type="multipart/form-data",
    )
    assert r_hijack_sfx.status_code == 413
    assert r_hijack_sfx.get_json()["code"] == "PAYLOAD_TOO_LARGE"

    # 3) 4MB 파일로 BGM replace_id 교체 시 form kind='SFX'여도 대상이 BGM이므로 200 성공!
    r_rep_bgm = client.post(
        "/cap-shop/obs/api/studio/audio/upload",
        data={"file": (io.BytesIO(four_mb_mp3), "big_bgm.mp3"), "kind": "SFX", "replace_id": str(bgm_id)},
        headers={"X-CSRF-Token": csrf},
        content_type="multipart/form-data",
    )
    assert r_rep_bgm.status_code == 200
    assert r_rep_bgm.get_json()["sound"]["kind"] == "BGM"

    # 4) 내장 slot_key 교체 시에도 대상 슬롯 kind 기준 적용 (sfx_clap 4MB -> 413, bgm_lounge 4MB -> 201)
    r_builtin_sfx_over = client.post(
        "/cap-shop/obs/api/studio/audio/upload",
        data={"file": (io.BytesIO(four_mb_mp3), "big_clap.mp3"), "kind": "BGM", "slot_key": "sfx_clap"},
        headers={"X-CSRF-Token": csrf},
        content_type="multipart/form-data",
    )
    assert r_builtin_sfx_over.status_code == 413

    r_builtin_bgm_ok = client.post(
        "/cap-shop/obs/api/studio/audio/upload",
        data={"file": (io.BytesIO(four_mb_mp3), "big_lounge.mp3"), "kind": "SFX", "slot_key": "bgm_lounge"},
        headers={"X-CSRF-Token": csrf},
        content_type="multipart/form-data",
    )
    assert r_builtin_bgm_ok.status_code == 201
    assert r_builtin_bgm_ok.get_json()["sound"]["kind"] == "BGM"


# ---------------------------------------------------------------------
# 7. R1: 입금 계좌 2회 연속 수정 시 payment_template 갱신 + 커스텀 보존
# ---------------------------------------------------------------------

def test_r1_second_payment_account_update_refreshes_auto_template_but_preserves_custom(isolated_env):
    user_a, _ = _create_approved_tenant("acct2-shop", "acct2_owner", isolated_env)
    client = live_commerce_server.app.test_client()
    csrf = _set_studio_session(client, user_a)

    # 1차 계좌 저장 -> payment_template 자동 생성
    r1 = client.post(
        "/acct2-shop/obs/api/studio/preflight/payment-account",
        json={"bank_name": "국민은행", "account_number": "111-222-333444", "account_holder": "홍길동"},
        headers={"X-CSRF-Token": csrf},
    )
    assert r1.status_code == 200
    t1 = client.get("/acct2-shop/obs/api/payment-template").get_json()["template"]
    assert "국민은행 111-222-333444" in t1

    # 2차 계좌 수정 저장 -> 자동 생성된 payment_template도 새 계좌로 갱신되어야 함
    r2 = client.post(
        "/acct2-shop/obs/api/studio/preflight/payment-account",
        json={"bank_name": "신한은행", "account_number": "999-888-777666", "account_holder": "김영희"},
        headers={"X-CSRF-Token": csrf},
    )
    assert r2.status_code == 200
    t2 = client.get("/acct2-shop/obs/api/payment-template").get_json()["template"]
    assert "신한은행 999-888-777666" in t2
    assert "김영희" in t2
    assert "국민은행" not in t2

    # 사용자가 커스텀 템플릿을 직접 저장한 이후 3차 계좌 수정 시에는 커스텀 템플릿을 덮어쓰지 않음
    custom_tmpl = "커스텀 안내문: 우리은행 1002-123-456789 (예금주: 스토어)"
    r_cust = client.post(
        "/acct2-shop/obs/api/payment-template",
        json={"template": custom_tmpl},
        headers={"X-CSRF-Token": csrf},
    )
    assert r_cust.status_code == 200

    r3 = client.post(
        "/acct2-shop/obs/api/studio/preflight/payment-account",
        json={"bank_name": "하나은행", "account_number": "555-666-777888", "account_holder": "박민수"},
        headers={"X-CSRF-Token": csrf},
    )
    assert r3.status_code == 200
    assert r3.get_json()["payment_account"]["bank_name"] == "하나은행"
    t3 = client.get("/acct2-shop/obs/api/payment-template").get_json()["template"]
    assert t3 == custom_tmpl


# ---------------------------------------------------------------------
# 8. R4/R1 JS: 리허설 비동기 취소·재시작 레이스 및 5개 진입점·스텝 정규화 회귀 검증
# ---------------------------------------------------------------------

@pytest.mark.skipif(not shutil.which("node"), reason="Node.js runtime required for JS wizard/rehearsal VM check")
def test_r4_js_rehearsal_async_cancel_and_restart_races():
    clip_js_path = os.path.join(ROOT_DIR, "static", "js", "studio_clip_recorder.js")
    assist_js_path = os.path.join(ROOT_DIR, "static", "js", "studio_assist.js")
    js_probe = r"""
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const clipJs = fs.readFileSync(process.env.CLIP_JS_PATH, 'utf8');
const assistJs = fs.readFileSync(process.env.ASSIST_JS_PATH, 'utf8');

function makeElement(id = '', tag = 'div') {
    return {
        id,
        tagName: tag.toUpperCase(),
        style: {},
        dataset: {},
        children: [],
        value: '',
        innerText: '',
        textContent: '',
        disabled: false,
        hidden: false,
        options: [],
        selectedIndex: -1,
        listeners: {},
        attrs: {},
        classList: {
            _set: new Set(),
            add(...c) { c.forEach((x) => this._set.add(x)); },
            remove(...c) { c.forEach((x) => this._set.delete(x)); },
            contains(c) { return this._set.has(c); },
            toggle(c, f) {
                if (f === undefined) {
                    if (this._set.has(c)) { this._set.delete(c); return false; }
                    this._set.add(c); return true;
                }
                if (f) { this._set.add(c); return true; }
                this._set.delete(c); return false;
            }
        },
        appendChild(ch) { this.children.push(ch); return ch; },
        addEventListener(evt, fn) { (this.listeners[evt] = this.listeners[evt] || []).push(fn); },
        setAttribute(k, v) { this.attrs[k] = String(v); },
        getAttribute(k) { return this.attrs[k] ?? null; },
        removeAttribute(k) { delete this.attrs[k]; },
        pause() {}, load() {}, remove() {}, click() {}, focus() {},
        getContext() {
            return {
                createLinearGradient() { return { addColorStop() {} }; },
                fillRect() {}, strokeRect() {}, beginPath() {}, roundRect() {}, rect() {},
                fill() {}, fillText() {}, drawImage() {}
            };
        },
        captureStream() {
            const track = { readyState: 'live', stopped: false, stop() { this.stopped = true; this.readyState = 'ended'; } };
            return { _track: track, getVideoTracks() { return [track]; }, getAudioTracks() { return []; } };
        }
    };
}

function createHarness() {
    const dom = new Map();
    const getEl = (id) => {
        if (!dom.has(id)) dom.set(id, makeElement(id, id.includes('Video') ? 'video' : (id.includes('Canvas') ? 'canvas' : 'div')));
        return dom.get(id);
    };
    [
        'clipVerticalCanvas', 'rehearsalPlaybackVideo', 'rehearsalCountdownText',
        'btnStartRehearsal', 'btnStopRehearsal', 'btnDownloadRehearsal',
        'clipBufferStatusBadge', 'clipWindowSecSelect',
        'broadcastPrepWizardModal', 'prepWizardSummaryBadge', 'wizardStepBadge_ready',
        'wizardStepTab_1', 'wizardStepTab_2', 'wizardStepTab_3', 'wizardStepTab_4', 'wizardStepTab_5',
        'wizardStepPanel_1', 'wizardStepPanel_2', 'wizardStepPanel_3', 'wizardStepPanel_4', 'wizardStepPanel_5',
        'btnWizardPrev', 'btnWizardNext', 'btnWizardStartBroadcast',
        'wizardStepStatus_camera', 'wizardStepStatus_mic', 'wizardStepStatus_pinned_product', 'wizardStepStatus_payment_account',
        'wizardCameraSourceText', 'wizardMicVuTrack', 'wizardMicDbText', 'wizardPinnedProductText',
        'wizardRehearsalStatusText', 'wizardProductSelect', 'productSelect'
    ].forEach(getEl);

    const toasts = [];
    const createdRecorders = [];
    const activeIntervals = new Set();
    const activeTimeouts = new Set();

    class FakeMediaRecorder {
        constructor(stream, opts) {
            this.stream = stream;
            this.opts = opts;
            this.state = 'inactive';
            this.ondataavailable = null;
            this.onstop = null;
            createdRecorders.push(this);
        }
        static isTypeSupported() { return true; }
        start() { this.state = 'recording'; }
        stop() {
            this.state = 'inactive';
            setTimeout(() => {
                if (this.ondataavailable) this.ondataavailable({ data: { size: 128 } });
                if (this.onstop) this.onstop();
            }, 25);
        }
    }

    const docListeners = {};
    const sandbox = {
        console, Date, Math, Number, String, Boolean, Array, Object, Map, Set, Promise, Error, URLSearchParams,
        Blob: class FakeBlob { constructor(parts, opts) { this.parts = parts; this.type = opts?.type; this.size = 128; } },
        URL: { _n: 0, createObjectURL() { return `blob:fake-${++this._n}`; }, revokeObjectURL() {} },
        MediaStream: class FakeMediaStream {
            constructor(tracks) { this._tracks = tracks; }
            getVideoTracks() { return this._tracks; }
            getAudioTracks() { return []; }
        },
        MediaRecorder: FakeMediaRecorder,
        BroadcastChannel: class FakeBC { postMessage() {} addEventListener() {} },
        showToast(msg) { toasts.push(msg); },
        setTimeout(fn, ms) {
            const id = globalThis.setTimeout(() => { activeTimeouts.delete(id); fn(); }, ms);
            activeTimeouts.add(id);
            return id;
        },
        clearTimeout(id) { activeTimeouts.delete(id); globalThis.clearTimeout(id); },
        setInterval(fn, ms) {
            const id = globalThis.setInterval(fn, ms);
            activeIntervals.add(id);
            return id;
        },
        clearInterval(id) { activeIntervals.delete(id); globalThis.clearInterval(id); },
        fetch: async () => ({
            ok: true,
            json: async () => ({
                status: 'ok', all_ready: true, ready_count: 4, total_count: 4,
                checks: [
                    { id: 'camera', ok: true },
                    { id: 'mic', ok: true },
                    { id: 'pinned_product', ok: true },
                    { id: 'payment_account', ok: true }
                ]
            })
        }),
        document: {
            body: makeElement('body', 'body'),
            createElement: (t) => makeElement('', t),
            getElementById: (id) => dom.get(id) || null,
            querySelector: () => null,
            querySelectorAll: () => [],
            addEventListener(evt, fn) { (docListeners[evt] = docListeners[evt] || []).push(fn); }
        }
    };
    sandbox.window = sandbox;
    vm.runInNewContext(clipJs, sandbox);
    vm.runInNewContext(assistJs, sandbox);
    (docListeners.DOMContentLoaded || []).forEach((fn) => fn());
    return {
        sandbox, toasts, createdRecorders, getEl,
        cleanup() {
            for (const id of activeIntervals) globalThis.clearInterval(id);
            for (const id of activeTimeouts) globalThis.clearTimeout(id);
        }
    };
}

const wait = (ms) => new Promise((r) => setTimeout(r, ms));

// Case A: Cancel during 160ms ring-buffer-stop await must NOT start recording after closePrepWizard()
{
    const h = createHarness();
    try {
        h.sandbox.StudioClipRecorder.startRollingClipRingBuffer();
        await wait(25);
        const startPromise = h.sandbox.StudioClipRecorder.startRehearsalRecording();
        await wait(20);
        h.sandbox.StudioAssist.closePrepWizard();
        await startPromise;
        await wait(50);
        assert.equal(h.sandbox.StudioClipRecorder.isRehearsalRecording(), false, 'must not start recording after closePrepWizard during 160ms wait');
        assert.equal(h.createdRecorders.some((r) => r.state === 'recording'), false, 'no recorder should remain recording after close');
    } finally {
        h.cleanup();
    }
}

// Case B: Normal stopRehearsalRecording() followed immediately by closePrepWizard() before onstop fires
{
    const h = createHarness();
    try {
        await h.sandbox.StudioClipRecorder.startRehearsalRecording();
        await wait(10);
        h.sandbox.StudioClipRecorder.stopRehearsalRecording();
        h.sandbox.StudioAssist.closePrepWizard();
        await wait(60);
        const vid = h.getEl('rehearsalPlaybackVideo');
        assert.equal(vid.src || '', '', 'cancelled close before onstop must not mutate #rehearsalPlaybackVideo.src');
        assert.equal(h.sandbox.StudioClipRecorder.hasRehearsalRecording(), false, 'hasRehearsalRecording must remain false');
        assert.equal(h.toasts.some((t) => t.includes('리허설 녹화가 완료')), false, 'must not emit completion toast after closePrepWizard');
    } finally {
        h.cleanup();
    }
}

// Case C: Cancel rec1 then immediately start rec2 before rec1.onstop fires must not clobber rec2
{
    const h = createHarness();
    try {
        await h.sandbox.StudioClipRecorder.startRehearsalRecording();
        const rec1 = h.createdRecorders[0];
        h.sandbox.StudioClipRecorder.stopRehearsalRecording({ cancel: true });
        await h.sandbox.StudioClipRecorder.startRehearsalRecording();
        const rec2 = h.createdRecorders[1];
        await wait(60);
        assert.equal(h.sandbox.StudioClipRecorder.isRehearsalRecording(), true, 'rec2 must stay recording when stale rec1.onstop fires');
        assert.equal(rec1.stream.getVideoTracks()[0].stopped, true, 'rec1 capture stream track must be stopped');
        assert.equal(rec2.stream.getVideoTracks()[0].stopped, false, 'rec2 capture stream track must not be stopped by rec1.onstop');
        assert.equal(h.toasts.some((t) => t.includes('리허설 녹화가 완료')), false, 'stale rec1.onstop must not fire completion toast');
    } finally {
        h.cleanup();
    }
}
console.log('REHEARSAL_RACE_CHECKS_OK');
"""
    env = dict(os.environ, CLIP_JS_PATH=clip_js_path, ASSIST_JS_PATH=assist_js_path)
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", js_probe],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=15,
    )
    assert proc.returncode == 0, f"Rehearsal race probe failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}"
    assert "REHEARSAL_RACE_CHECKS_OK" in proc.stdout


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js runtime required for JS wizard VM check")
def test_r1_js_wizard_5_entrypoints_gating_and_step_normalization():
    assist_js_path = os.path.join(ROOT_DIR, "static", "js", "studio_assist.js")
    js_probe = r"""
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const assistJs = fs.readFileSync(process.env.ASSIST_JS_PATH, 'utf8');

function makeEl(id) {
    return {
        id, style: {}, dataset: {}, children: [], value: '', innerText: '', textContent: '',
        disabled: false, hidden: false, options: [], selectedIndex: -1, attrs: {},
        classList: {
            _s: new Set(),
            add(...c) { c.forEach((x) => this._s.add(x)); },
            remove(...c) { c.forEach((x) => this._s.delete(x)); },
            contains(c) { return this._s.has(c); },
            toggle(c, f) { if (f === undefined) { this._s.has(c) ? this._s.delete(c) : this._s.add(c); } else if (f) { this._s.add(c); } else { this._s.delete(c); } }
        },
        appendChild(ch) { this.children.push(ch); return ch; },
        addEventListener() {}, setAttribute(k, v) { this.attrs[k] = String(v); }, getAttribute(k) { return this.attrs[k] ?? null; },
        focus() {}
    };
}

const dom = new Map();
[
    'broadcastPrepWizardModal', 'prepWizardSummaryBadge', 'wizardStepBadge_ready',
    'wizardStepTab_1', 'wizardStepTab_2', 'wizardStepTab_3', 'wizardStepTab_4', 'wizardStepTab_5',
    'wizardStepPanel_1', 'wizardStepPanel_2', 'wizardStepPanel_3', 'wizardStepPanel_4', 'wizardStepPanel_5',
    'btnWizardPrev', 'btnWizardNext', 'btnWizardStartBroadcast',
    'wizardStepStatus_camera', 'wizardStepStatus_mic', 'wizardStepStatus_pinned_product', 'wizardStepStatus_payment_account',
    'wizardCameraSourceText', 'wizardMicVuTrack', 'wizardMicDbText', 'wizardPinnedProductText',
    'wizardRehearsalStatusText', 'wizardProductSelect', 'productSelect'
].forEach((id) => dom.set(id, makeEl(id)));

let currentPf = {
    status: 'ok', all_ready: true, ready_count: 4, total_count: 4,
    checks: [
        { id: 'camera', ok: true },
        { id: 'mic', ok: true },
        { id: 'pinned_product', ok: true },
        { id: 'payment_account', ok: true }
    ]
};
const calledOrig = [];
const activeIntervals = new Set();
const docListeners = {};

const sandbox = {
    console, Date, Math, Number, String, Boolean, Array, Object, Map, Set, Promise, Error, URLSearchParams,
    BroadcastChannel: class FakeBC { postMessage() {} addEventListener() {} },
    showToast() {},
    setInterval(fn, ms) { const id = globalThis.setInterval(fn, ms); activeIntervals.add(id); return id; },
    clearInterval(id) { activeIntervals.delete(id); globalThis.clearInterval(id); },
    setTimeout: globalThis.setTimeout,
    clearTimeout: globalThis.clearTimeout,
    fetch: async () => ({ ok: true, json: async () => currentPf }),
    startSimulcastDirectRtmp() { calledOrig.push('simulcast'); return 'started'; },
    startOneClickAutoSimulcast() { calledOrig.push('auto'); return 'started'; },
    startYouTubeDirectRtmp() { calledOrig.push('yt'); return 'started'; },
    startTikTokDirectRtmp() { calledOrig.push('tt'); return 'started'; },
    startInstagramDirectRtmp() { calledOrig.push('ig'); return 'started'; },
    document: {
        createElement: (t) => makeEl(t),
        getElementById: (id) => dom.get(id) || null,
        querySelector: () => null,
        querySelectorAll: () => [],
        addEventListener(evt, fn) { (docListeners[evt] = docListeners[evt] || []).push(fn); }
    }
};
sandbox.window = sandbox;

try {
    vm.runInNewContext(assistJs, sandbox);
    (docListeners.DOMContentLoaded || []).forEach((fn) => fn());
    await sandbox.StudioAssist.evaluatePreflightChecks();

    // 1) Fractional step input must normalize to an integer 1..5 so a panel remains active
    sandbox.StudioAssist.goToWizardStep(2.5);
    const stFrac = sandbox.StudioAssist.getWizardState();
    assert.equal(Number.isInteger(stFrac.currentStep), true, `currentStep must be integer, got ${stFrac.currentStep}`);
    const activePanels = [1, 2, 3, 4, 5].filter((n) => dom.get(`wizardStepPanel_${n}`).classList.contains('is-active'));
    assert.equal(activePanels.length, 1, 'exactly 1 wizard panel must stay active');

    // 2) All 5 broadcast start entrypoints must gate when wizardSessionCompleted === false even if all 4 checks are ok
    for (const fn of [
        'startSimulcastDirectRtmp',
        'startOneClickAutoSimulcast',
        'startYouTubeDirectRtmp',
        'startTikTokDirectRtmp',
        'startInstagramDirectRtmp'
    ]) {
        const ret = await sandbox[fn]();
        assert.equal(ret, null, `${fn} must return null when wizardSessionCompleted === false`);
        assert.equal(sandbox.StudioAssist.getWizardState().open, true, `${fn} must open wizard`);
        sandbox.StudioAssist.closePrepWizard();
    }
    assert.equal(calledOrig.length, 0, 'no original broadcast start function may run before wizard completion');

    // 3) Complete wizard via Step 5 -> all 5 entrypoints execute when all_ready === true
    await sandbox.StudioAssist.openPrepWizard({ initialStep: 5 });
    const done = await sandbox.StudioAssist.completeWizardAndStartBroadcast();
    assert.equal(done, 'started');
    assert.equal(sandbox.StudioAssist.isWizardSessionCompleted(), true);
    calledOrig.length = 0;
    for (const fn of [
        'startSimulcastDirectRtmp',
        'startOneClickAutoSimulcast',
        'startYouTubeDirectRtmp',
        'startTikTokDirectRtmp',
        'startInstagramDirectRtmp'
    ]) {
        const ret = await sandbox[fn]();
        assert.equal(ret, 'started', `${fn} should run immediately after session completion`);
    }
    assert.deepEqual(calledOrig, ['simulcast', 'auto', 'yt', 'tt', 'ig']);

    // 4) Mid-session degradation (Step 4 payment_account unmet) must re-block and jump to Step 4
    currentPf = {
        status: 'ok', all_ready: false, ready_count: 3, total_count: 4,
        checks: [
            { id: 'camera', ok: true },
            { id: 'mic', ok: true },
            { id: 'pinned_product', ok: true },
            { id: 'payment_account', ok: false, cause: '미설정' }
        ]
    };
    calledOrig.length = 0;
    const blockedRet = await sandbox.startInstagramDirectRtmp();
    assert.equal(blockedRet, null);
    assert.equal(calledOrig.length, 0);
    assert.equal(sandbox.StudioAssist.getWizardState().open, true);
    assert.equal(sandbox.StudioAssist.getWizardState().currentStep, 4);
    console.log('WIZARD_GATING_5_ENTRYPOINTS_OK');
} finally {
    for (const id of activeIntervals) globalThis.clearInterval(id);
}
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
    assert proc.returncode == 0, f"Wizard gating probe failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}"
    assert "WIZARD_GATING_5_ENTRYPOINTS_OK" in proc.stdout
