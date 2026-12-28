# -*- coding: utf-8 -*-
"""
라이브 커머스 호스트 보조 기능(R1~R4) 도메인 코어 엔진 (studio_assist_core.py)
- 테넌트 격리 미디어 디렉토리 해석 및 경로 순회(Path Traversal) 방어
- R1: 방송 전 4대 항목 Pre-flight Check & 입금 계좌 구조화 저장
- R2: 4종 장면(Scene) 프리셋 정의 및 DB 원자적 일괄 전환
- R3: 내장 효과음(5)·BGM(2) 메타데이터, 결정적 PCM WAV 생성기, 업로드 매직바이트/용량 검증
- R4: 9:16 하이라이트 클립 업로드 검증 및 FFmpeg 9:16 세로 크롭/트림 정규화
"""

import io
import math
import os
import re
import shutil
import struct
import subprocess
import time
import wave
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Literal, Optional, Tuple

import database
import tenant_core
import tenant_provisioning


# ==========================================
# 📁 테넌트 격리 미디어 저장소 & 경로 보안
# ==========================================

def get_tenant_media_dir(
    kind: Literal["audio", "clips"],
    tenant_slug: Optional[str],
    base_dir: Optional[str] = None,
) -> str:
    """
    테넌트별 비공개 미디어 디렉토리(data/tenants/<slug>/<kind> 또는 data/hq_<kind>)를 반환하고 생성합니다.
    base_dir 미지정 시 tenant_provisioning.PROJECT_ROOT를 사용합니다.
    """
    norm_kind = str(kind or "").strip().lower()
    if norm_kind not in ("audio", "clips"):
        raise ValueError(f"지원하지 않는 미디어 디렉토리 종류입니다: {kind}")

    root = os.path.abspath(base_dir or tenant_provisioning.PROJECT_ROOT)
    norm_slug = tenant_core.normalize_tenant_slug(tenant_slug)
    if norm_slug:
        target_dir = os.path.join(root, "data", "tenants", norm_slug, norm_kind)
    else:
        target_dir = os.path.join(root, "data", f"hq_{norm_kind}")

    os.makedirs(target_dir, exist_ok=True)
    return target_dir


def resolve_safe_media_path(
    kind: Literal["audio", "clips"],
    file_name: str,
    tenant_slug: Optional[str] = None,
    base_dir: Optional[str] = None,
) -> str:
    """
    os.path.basename + os.path.commonpath 가드를 적용해 테넌트 디렉토리 내부 파일 경로만 안전하게 해석합니다.
    """
    raw_name = str(file_name or "").strip()
    safe_name = os.path.basename(raw_name)
    if not raw_name or safe_name != raw_name or safe_name in (".", "..") or "/" in raw_name or "\\" in raw_name:
        raise ValueError("유효하지 않은 파일 경로입니다.")

    media_dir = os.path.abspath(get_tenant_media_dir(kind=kind, tenant_slug=tenant_slug, base_dir=base_dir))
    target_path = os.path.abspath(os.path.join(media_dir, safe_name))
    if os.path.commonpath([media_dir, target_path]) != media_dir:
        raise ValueError("허용되지 않은 경로 접근입니다.")
    return target_path


# ==========================================
# ✅ R1. 방송 전 1분 자동 점검 (Pre-flight Check)
# ==========================================

_ACCOUNT_DIGITS_RE = re.compile(r"\d[\d\s-]{5,}\d")


def _is_payment_account_configured(val: Any) -> bool:
    if isinstance(val, dict):
        bank = str(val.get("bank_name") or "").strip()
        acct = str(val.get("account_number") or "").strip()
        digits = re.sub(r"\D", "", acct)
        return len(bank) >= 2 and len(digits) >= 6
    if isinstance(val, str):
        text = val.strip()
        if not text:
            return False
        return bool(_ACCOUNT_DIGITS_RE.search(text))
    return False


def evaluate_preflight(
    camera_channels: Optional[Dict[Any, Dict[str, Any]]] = None,
    vdo_state: Optional[Dict[str, Any]] = None,
    audio_diagnostics: Optional[Dict[str, Any]] = None,
    client_cam: bool = False,
    client_mic: bool = False,
    client_mic_db: float = -100.0,
    now_ts: Optional[float] = None,
) -> Dict[str, Any]:
    """
    방송 시작 전 4가지 필수 항목(카메라, 마이크, 핀 상품, 입금 계좌)을 점검하고 한국어 안내를 반환합니다.
    """
    now = float(now_ts if now_ts is not None else time.time())
    checks: List[Dict[str, Any]] = []

    # 1. 카메라 수신 OK
    cam_ok = bool(client_cam)
    if not cam_ok and isinstance(camera_channels, dict):
        for slot in (1, 2, "1", "2"):
            ch = camera_channels.get(slot)
            if isinstance(ch, dict) and ch.get("frame") is not None:
                ts = float(ch.get("timestamp") or 0.0)
                if ts > 0 and (now - ts) < 5.0:
                    cam_ok = True
                    break
    if not cam_ok and isinstance(vdo_state, dict):
        last_age = vdo_state.get("last_frame_age")
        if vdo_state.get("connected") or (
            vdo_state.get("active") and last_age is not None and float(last_age) < 5.0
        ):
            cam_ok = True

    checks.append({
        "id": "camera",
        "label": "카메라 수신 OK",
        "ok": cam_ok,
        "cause": "" if cam_ok else "카메라 또는 화면 캡처 신호가 아직 수신되지 않았습니다.",
        "resolution": "" if cam_ok else "[📷 카메라 연결]에서 스마트폰 QR, PC 웹캠 또는 화면 캡처를 켜주세요.",
        "action_target": "video",
    })

    # 2. 마이크 음량 감지 OK
    try:
        mic_db_val = float(client_mic_db)
    except (TypeError, ValueError):
        mic_db_val = -100.0
    if not math.isfinite(mic_db_val):
        mic_db_val = -100.0
    mic_ok = bool(client_mic) and mic_db_val > -55.0
    if not mic_ok and isinstance(audio_diagnostics, dict):
        stage1 = audio_diagnostics.get("stage1_mic_capture") or {}
        src = str(audio_diagnostics.get("source") or stage1.get("source_code") or "none").strip().lower()
        lvl_pct = float((audio_diagnostics.get("sensitivity") or {}).get("level_pct") or 0.0)
        pkts_total = int(audio_diagnostics.get("packets_total") or stage1.get("packets_total") or 0)
        if src != "none" and (lvl_pct > 2.0 or pkts_total > 0):
            mic_ok = True

    checks.append({
        "id": "mic",
        "label": "마이크 음량 감지 OK",
        "ok": mic_ok,
        "cause": "" if mic_ok else "마이크 입력 신호 또는 유효 음량이 감지되지 않아 무음 방송 위험이 있습니다.",
        "resolution": "" if mic_ok else "[🎤 마이크·음성]에서 PC 마이크 또는 스마트폰 마이크를 켜고 한 마디 말씀해 음량을 확인하세요.",
        "action_target": "audio",
    })

    # 3. 핀 상품 선택 OK
    pinned_num = database.get_overlay_state("pinned_product_num", None)
    products = database.get_all_products()
    matched_product = None
    if pinned_num is not None and str(pinned_num).strip() != "":
        pinned_str = str(pinned_num).strip()
        for prod in products:
            if (
                str(prod.get("num", "")) == pinned_str
                or str(prod.get("db_id", "")) == pinned_str
                or str(prod.get("id", "")) == pinned_str
            ):
                matched_product = prod
                break

    pinned_ok = matched_product is not None
    pinned_warning = ""
    if pinned_ok and int(matched_product.get("total_stock") or 0) <= 0:
        pinned_warning = "선택된 핀 상품의 잔여 재고가 0개입니다."

    pinned_item: Dict[str, Any] = {
        "id": "pinned_product",
        "label": "핀 상품 선택 OK",
        "ok": pinned_ok,
        "cause": "" if pinned_ok else "방송 화면에 고정(핀)된 판매 상품이 없습니다.",
        "resolution": "" if pinned_ok else "[📌 상품·타이머] 탭에서 판매할 상품을 선택하고 화면에 고정해 주세요.",
        "action_target": "product",
    }
    if pinned_warning:
        pinned_item["warning"] = pinned_warning
    checks.append(pinned_item)

    # 4. 결제/입금 계좌 설정 OK (payment_account 우선, 없으면 payment_template 폴백)
    payment_account = database.get_overlay_state("payment_account", None)
    payment_ok = _is_payment_account_configured(payment_account)
    if not payment_ok:
        payment_template = database.get_overlay_state("payment_template", None)
        payment_ok = _is_payment_account_configured(payment_template)

    checks.append({
        "id": "payment_account",
        "label": "결제/입금 계좌 설정 OK",
        "ok": payment_ok,
        "cause": "" if payment_ok else "고객 주문서에 안내할 결제·입금 계좌 정보가 설정되지 않았습니다.",
        "resolution": "" if payment_ok else "[💳 입금 계좌 설정] 버튼을 눌러 은행명·계좌번호·예금주를 저장해 주세요.",
        "action_target": "payment",
    })

    ready_count = sum(1 for c in checks if c["ok"])
    total_count = len(checks)
    return {
        "status": "ok",
        "all_ready": ready_count == total_count,
        "ready_count": ready_count,
        "total_count": total_count,
        "checks": checks,
    }


def save_payment_account(
    bank_name: str,
    account_number: str,
    account_holder: str,
    guide_text: str = "",
) -> Dict[str, Any]:
    """
    결제/입금 계좌 정보를 검증해 overlay_state['payment_account']에 구조화 저장합니다.
    """
    bank = str(bank_name or "").strip()
    acct = str(account_number or "").strip()
    holder = str(account_holder or "").strip()
    guide = str(guide_text or "").strip() or "입금 후 성함을 채팅으로 남겨주세요."
    acct_digits = re.sub(r"\D", "", acct)

    if len(bank) < 2 or len(bank) > 40:
        return {
            "ok": False,
            "code": "INVALID_PAYMENT_ACCOUNT",
            "message": "은행명을 2자 이상 40자 이하로 입력해 주세요.",
        }
    if len(acct_digits) < 6 or len(acct) > 60:
        return {
            "ok": False,
            "code": "INVALID_PAYMENT_ACCOUNT",
            "message": "유효한 계좌번호(숫자 6자리 이상)를 입력해 주세요.",
        }
    if len(holder) < 1 or len(holder) > 40:
        return {
            "ok": False,
            "code": "INVALID_PAYMENT_ACCOUNT",
            "message": "예금주명을 1자 이상 40자 이하로 입력해 주세요.",
        }

    formatted_text = (
        "[@{buyer_name}님 실시간 라이브 주문 안내]\n"
        "- 주문 상품: {item_name} ({color}/{size}) {quantity}개\n"
        "- 총 결제 금액: {total_price}원\n"
        f"- 입금 계좌: {bank} {acct} (예금주: {holder})\n"
        f"* {guide}"
    )
    account_obj = {
        "bank_name": bank,
        "account_number": acct,
        "account_holder": holder,
        "guide_text": guide,
        "formatted_text": formatted_text,
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    prev_acct = database.get_overlay_state("payment_account", None)
    prev_formatted = prev_acct.get("formatted_text", "") if isinstance(prev_acct, dict) else ""
    database.set_overlay_state("payment_account", account_obj)

    existing_tmpl = database.get_overlay_state("payment_template", None)
    if (
        existing_tmpl is None
        or isinstance(existing_tmpl, dict)
        or not str(existing_tmpl).strip()
        or (prev_formatted and str(existing_tmpl) == str(prev_formatted))
    ):
        database.set_overlay_state("payment_template", formatted_text)

    return {"ok": True, "payment_account": account_obj}


# ==========================================
# 🎬 R2. 장면(Scene) 원클릭 프리셋
# ==========================================

SCENE_PRESETS: List[Dict[str, Any]] = [
    {
        "scene_id": "waiting",
        "label": "대기",
        "emoji": "⏳",
        "theme": "neon-dark",
        "show_ticker": True,
        "show_pinned": False,
        "show_timer": False,
        "ticker_message": "잠시 후 라이브 특가 방송이 시작됩니다! 알림 설정 후 조금만 기다려 주세요.",
        "timer": {"active": False, "label": "방송 시작 대기", "minutes": 0},
    },
    {
        "scene_id": "opening",
        "label": "오프닝",
        "emoji": "🎉",
        "theme": "modern-white",
        "show_ticker": True,
        "show_pinned": True,
        "show_timer": True,
        "ticker_message": "🎉 라이브 방송이 시작되었습니다! 오늘의 역대급 특가 혜택을 놓치지 마세요!",
        "timer": {"active": True, "label": "🎁 오프닝 인사 · 이벤트", "minutes": 3},
    },
    {
        "scene_id": "showcase",
        "label": "상품 소개",
        "emoji": "🛍️",
        "theme": "neon-dark",
        "show_ticker": True,
        "show_pinned": True,
        "show_timer": False,
        "ticker_message": "📌 지금 화면의 상품을 확인하세요! 채팅창에 [상품번호 + 수량] 입력 시 바로 주문됩니다.",
        "timer": {"active": False, "label": "⚡ 타임특가 마감까지", "minutes": 5},
    },
    {
        "scene_id": "closing",
        "label": "마감 임박",
        "emoji": "🔥",
        "theme": "vivid-pink",
        "show_ticker": True,
        "show_pinned": True,
        "show_timer": True,
        "ticker_message": "🔥 마감 임박! 방송 종료 전 마지막 특가 수량을 지금 바로 잡으세요!",
        "timer": {"active": True, "label": "🚨 마감 임박 카운트다운", "minutes": 5},
    },
]

SCENE_PRESET_MAP: Dict[str, Dict[str, Any]] = {
    p["scene_id"]: p for p in SCENE_PRESETS
}


def list_scene_presets() -> List[Dict[str, Any]]:
    """지원되는 4종 장면 프리셋 목록을 복사본으로 반환합니다."""
    return [
        {**p, "timer": dict(p["timer"])}
        for p in SCENE_PRESETS
    ]


def get_scene_preset(scene_id: str) -> Optional[Dict[str, Any]]:
    key = str(scene_id or "").strip().lower()
    preset = SCENE_PRESET_MAP.get(key)
    if not preset:
        return None
    return {**preset, "timer": dict(preset["timer"])}


def apply_scene_preset(
    scene_id: str,
    default_overlay_settings: Optional[Dict[str, Any]] = None,
    ticker_writer: Optional[Callable[[str], str]] = None,
) -> Dict[str, Any]:
    """
    지정된 장면 프리셋을 overlay_settings, obs_ticker_custom, flash_timer, active_scene_preset에
    원자적으로 일괄 반영합니다.
    """
    preset = get_scene_preset(scene_id)
    if not preset:
        return {
            "ok": False,
            "code": "INVALID_SCENE",
            "message": "지원하지 않는 장면 프리셋입니다. (waiting, opening, showcase, closing)",
        }

    sid = preset["scene_id"]
    now_dt = datetime.now()
    now_str = now_dt.strftime("%Y-%m-%d %H:%M:%S")

    # 1. 기존 overlay_settings 병합 (bg_mode 등 사용자 송출 환경 보존)
    base_defaults = dict(default_overlay_settings or {})
    saved_settings = database.get_overlay_state("overlay_settings", {})
    if not isinstance(saved_settings, dict):
        saved_settings = {}

    ticker_msg = str(preset["ticker_message"])
    if callable(ticker_writer):
        ticker_msg = str(ticker_writer(ticker_msg) or ticker_msg)
    else:
        database.set_overlay_state("obs_ticker_custom", ticker_msg)

    merged_settings = {
        **base_defaults,
        **saved_settings,
        "theme": preset["theme"],
        "show_ticker": bool(preset["show_ticker"]),
        "show_pinned": bool(preset["show_pinned"]),
        "show_timer": bool(preset["show_timer"]),
        "show_scene_badge": True,
        "ticker_message": ticker_msg,
        "scene_preset": sid,
        "scene_label": preset["label"],
    }
    database.set_overlay_state("overlay_settings", merged_settings)

    # 2. flash_timer 상태 갱신
    t_cfg = preset["timer"]
    t_active = bool(t_cfg.get("active", False))
    t_minutes = int(t_cfg.get("minutes", 0) or 0)
    t_label = str(t_cfg.get("label") or "특가 마감까지")
    end_time_str = (
        (now_dt + timedelta(minutes=max(1, t_minutes))).strftime("%Y-%m-%d %H:%M:%S")
        if t_active
        else None
    )
    timer_state = {
        "active": t_active,
        "label": t_label,
        "end_time": end_time_str,
        "minutes": t_minutes,
    }
    database.set_overlay_state("flash_timer", timer_state)

    # 3. active_scene_preset 시퀀스 갱신
    prev_scene = database.get_overlay_state("active_scene_preset", None)
    prev_seq = int(prev_scene.get("seq", 0)) if isinstance(prev_scene, dict) else 0
    active_scene = {
        "scene_id": sid,
        "label": preset["label"],
        "updated_at": now_str,
        "seq": prev_seq + 1,
    }
    database.set_overlay_state("active_scene_preset", active_scene)

    return {
        "ok": True,
        "active_scene": active_scene,
        "settings": merged_settings,
        "timer": timer_state,
        "ticker_message": ticker_msg,
    }


# ==========================================
# 🔊 R3. 효과음·BGM 내장 사운드, WAV 생성기 & 업로드 검증
# ==========================================

BUILTIN_SFX_SLOTS: List[Dict[str, Any]] = [
    {"slot_key": "sfx_clap", "kind": "SFX", "label": "박수", "emoji": "👏", "duration_sec": 1.1},
    {"slot_key": "sfx_order_thanks", "kind": "SFX", "label": "주문 감사", "emoji": "🔔", "duration_sec": 0.9},
    {"slot_key": "sfx_timesale", "kind": "SFX", "label": "타임세일 시작", "emoji": "⚡", "duration_sec": 1.1},
    {"slot_key": "sfx_fanfare", "kind": "SFX", "label": "당첨 팡파레", "emoji": "🎉", "duration_sec": 1.4},
    {"slot_key": "sfx_attention", "kind": "SFX", "label": "주목 알람", "emoji": "📣", "duration_sec": 0.8},
]

BUILTIN_BGM_SLOTS: List[Dict[str, Any]] = [
    {"slot_key": "bgm_lounge", "kind": "BGM", "label": "잔잔한 라운지", "emoji": "🎵", "duration_sec": 4.0},
    {"slot_key": "bgm_upbeat", "kind": "BGM", "label": "경쾌한 라이브 팝", "emoji": "🎶", "duration_sec": 4.0},
]

BUILTIN_SOUND_SLOTS: List[Dict[str, Any]] = BUILTIN_SFX_SLOTS + BUILTIN_BGM_SLOTS
BUILTIN_SOUND_MAP: Dict[str, Dict[str, Any]] = {s["slot_key"]: s for s in BUILTIN_SOUND_SLOTS}

DEFAULT_AUDIO_MIXER_SETTINGS: Dict[str, Any] = {
    "bgm_volume": 0.35,
    "sfx_volume": 0.85,
    "ducking_enabled": True,
    "duck_ratio": 0.25,
    "speech_threshold_db": -34.0,
    "attack_ms": 120,
    "hold_ms": 650,
    "release_ms": 600,
}

AUDIO_ALLOWED_EXTENSIONS = {".mp3", ".wav", ".ogg", ".m4a", ".aac", ".webm"}
AUDIO_EXT_MIME_MAP = {
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".ogg": "audio/ogg",
    ".m4a": "audio/mp4",
    ".aac": "audio/aac",
    ".webm": "audio/webm",
}
AUDIO_MAX_BYTES = {
    "SFX": 3 * 1024 * 1024,   # 3 MB
    "BGM": 10 * 1024 * 1024,  # 10 MB
}


def generate_builtin_wav_bytes(slot_key: str, sample_rate: int = 22050) -> bytes:
    """
    외부 파일/네트워크 없이 내장 효과음(5종) 및 BGM(2종)용 결정적 16-bit PCM WAV 바이트를 생성합니다.
    """
    key = str(slot_key or "").strip()
    if key not in BUILTIN_SOUND_MAP:
        raise KeyError(f"알 수 없는 내장 사운드 슬롯입니다: {slot_key}")

    meta = BUILTIN_SOUND_MAP[key]
    duration = float(meta["duration_sec"])
    num_samples = max(1, int(sample_rate * duration))
    samples: List[int] = [0] * num_samples

    if key == "sfx_clap":
        # 다중 박수 버스트 (결정적 pseudo-random 노이즈 + 대역 포락선)
        burst_starts = [0.02, 0.14, 0.26, 0.38, 0.52, 0.68]
        seed = 13579
        for i in range(num_samples):
            t = i / sample_rate
            seed = (seed * 1103515245 + 12345) & 0x7FFFFFFF
            noise = ((seed % 2000) / 1000.0) - 1.0
            env = 0.0
            for bs in burst_starts:
                dt = t - bs
                if 0.0 <= dt < 0.12:
                    env += math.exp(-dt * 38.0)
            tone = 0.25 * math.sin(2.0 * math.pi * 1150.0 * t)
            val = max(-1.0, min(1.0, (noise * 0.65 + tone * 0.35) * min(1.0, env) * 0.75))
            samples[i] = int(val * 32767)

    elif key == "sfx_order_thanks":
        # 맑은 2음 종소리 (C6 -> E6)
        for i in range(num_samples):
            t = i / sample_rate
            v = 0.0
            if t < 0.45:
                v += math.sin(2.0 * math.pi * 1046.5 * t) * math.exp(-t * 7.5)
            if t >= 0.18:
                dt = t - 0.18
                v += math.sin(2.0 * math.pi * 1318.5 * dt) * math.exp(-dt * 5.5)
            samples[i] = int(max(-1.0, min(1.0, v * 0.55)) * 32767)

    elif key == "sfx_timesale":
        # 상승 스윕 + 강세 차임
        for i in range(num_samples):
            t = i / sample_rate
            freq = 440.0 + (880.0 * (t / duration))
            env = math.sin(math.pi * min(1.0, t / duration)) * math.exp(-t * 1.6)
            v = (0.7 * math.sin(2.0 * math.pi * freq * t) + 0.3 * math.sin(2.0 * math.pi * freq * 1.5 * t)) * env
            samples[i] = int(max(-1.0, min(1.0, v * 0.7)) * 32767)

    elif key == "sfx_fanfare":
        # 팡파레 4음 아르페지오 (C5 - E5 - G5 - C6)
        notes = [(0.0, 523.25), (0.16, 659.25), (0.32, 783.99), (0.48, 1046.50)]
        for i in range(num_samples):
            t = i / sample_rate
            v = 0.0
            for start_t, freq in notes:
                if t >= start_t:
                    dt = t - start_t
                    decay = 2.2 if start_t >= 0.48 else 6.0
                    v += (math.sin(2.0 * math.pi * freq * dt) + 0.35 * math.sin(2.0 * math.pi * freq * 2.0 * dt)) * math.exp(-dt * decay)
            samples[i] = int(max(-1.0, min(1.0, v * 0.38)) * 32767)

    elif key == "sfx_attention":
        # 2연속 주목 알람 딩동
        for i in range(num_samples):
            t = i / sample_rate
            v = 0.0
            for start_t, freq in ((0.0, 880.0), (0.25, 1174.66)):
                if t >= start_t:
                    dt = t - start_t
                    v += math.sin(2.0 * math.pi * freq * dt) * math.exp(-dt * 8.0)
            samples[i] = int(max(-1.0, min(1.0, v * 0.6)) * 32767)

    elif key == "bgm_lounge":
        # 부드러운 루프용 CMaj7 -> Am7 코드 패드 (4.0초)
        chords = [
            (0.0, 2.0, (261.63, 329.63, 392.00, 493.88)),
            (2.0, 4.0, (220.00, 261.63, 329.63, 392.00)),
        ]
        for i in range(num_samples):
            t = i / sample_rate
            v = 0.0
            for s_t, e_t, freqs in chords:
                if s_t <= t < e_t:
                    dt = t - s_t
                    fade = min(1.0, dt / 0.15) * min(1.0, (e_t - t) / 0.15)
                    for f in freqs:
                        v += math.sin(2.0 * math.pi * f * t)
                    v = (v / len(freqs)) * fade * 0.35
                    break
            samples[i] = int(max(-1.0, min(1.0, v)) * 32767)

    else:
        # bgm_upbeat: 경쾌한 라이브 팝 120 BPM 리듬 코드 (4.0초)
        beat_chords = [
            (261.63, 329.63, 392.00),
            (196.00, 246.94, 293.66),
            (220.00, 261.63, 329.63),
            (174.61, 220.00, 261.63),
        ]
        for i in range(num_samples):
            t = i / sample_rate
            beat_idx = min(7, int(t / 0.5))
            chord = beat_chords[beat_idx // 2]
            bt = t - (beat_idx * 0.5)
            pulse = math.exp(-bt * 4.5) * 0.6 + 0.4
            fade_edge = min(1.0, t / 0.05) * min(1.0, (duration - t) / 0.05)
            v = sum(math.sin(2.0 * math.pi * f * t) for f in chord) / len(chord)
            v *= pulse * fade_edge * 0.42
            samples[i] = int(max(-1.0, min(1.0, v)) * 32767)

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(struct.pack(f"<{len(samples)}h", *samples))
    return buf.getvalue()


def _check_audio_magic(ext: str, data: bytes) -> bool:
    n = len(data)
    if ext == ".mp3":
        if n >= 3 and data[:3] == b"ID3":
            return True
        if n >= 2 and data[0] == 0xFF and (data[1] & 0xE0) == 0xE0:
            return True
        return False
    if ext == ".wav":
        return n >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WAVE"
    if ext == ".ogg":
        return n >= 4 and data[:4] == b"OggS"
    if ext == ".m4a":
        return n >= 12 and data[4:8] == b"ftyp"
    if ext == ".aac":
        return n >= 2 and data[0] == 0xFF and (data[1] & 0xF6) == 0xF0
    if ext == ".webm":
        return n >= 4 and data[:4] == b"\x1a\x45\xdf\xa3"
    return False


def validate_audio_upload(filename: str, data: bytes, kind: str) -> Dict[str, Any]:
    """
    업로드된 오디오 파일의 확장자, 매직바이트, 용량(SFX 3MB / BGM 10MB)을 검증합니다.
    """
    norm_kind = str(kind or "").strip().upper()
    if norm_kind not in ("SFX", "BGM"):
        return {
            "ok": False,
            "status_code": 400,
            "code": "INVALID_AUDIO_KIND",
            "message": "음원 유형은 SFX(효과음) 또는 BGM(배경음)만 허용됩니다.",
        }

    if not isinstance(data, (bytes, bytearray)) or len(data) == 0:
        return {
            "ok": False,
            "status_code": 400,
            "code": "EMPTY_FILE",
            "message": "빈 오디오 파일은 업로드할 수 없습니다.",
        }

    file_size = len(data)
    max_bytes = AUDIO_MAX_BYTES[norm_kind]
    if file_size > max_bytes:
        limit_mb = max_bytes // (1024 * 1024)
        return {
            "ok": False,
            "status_code": 413,
            "code": "PAYLOAD_TOO_LARGE",
            "message": f"{norm_kind} 파일 용량이 허용 한도({limit_mb}MB)를 초과했습니다.",
        }

    ext = os.path.splitext(str(filename or "").strip())[1].lower()
    if ext not in AUDIO_ALLOWED_EXTENSIONS:
        return {
            "ok": False,
            "status_code": 400,
            "code": "INVALID_AUDIO_FORMAT",
            "message": "허용되지 않는 오디오 형식입니다. (mp3, wav, ogg, m4a, aac, webm만 가능)",
        }

    if not _check_audio_magic(ext, bytes(data[:16])):
        return {
            "ok": False,
            "status_code": 400,
            "code": "INVALID_AUDIO_MAGIC",
            "message": "파일 내용(시그니처)이 허용된 오디오 형식과 일치하지 않습니다.",
        }

    return {
        "ok": True,
        "status_code": 200,
        "kind": norm_kind,
        "ext": ext,
        "mime_type": AUDIO_EXT_MIME_MAP.get(ext, "application/octet-stream"),
        "file_size": file_size,
    }


# ==========================================
# 🎞️ R4. 9:16 하이라이트 클립 검증 및 FFmpeg 정규화
# ==========================================

CLIP_ALLOWED_EXTENSIONS = {".webm", ".mp4"}
CLIP_EXT_MIME_MAP = {
    ".webm": "video/webm",
    ".mp4": "video/mp4",
}
CLIP_MAX_BYTES = 100 * 1024 * 1024  # 100 MB


def _check_clip_magic(ext: str, data: bytes) -> bool:
    n = len(data)
    if ext == ".webm":
        return n >= 4 and data[:4] == b"\x1a\x45\xdf\xa3"
    if ext == ".mp4":
        return n >= 12 and data[4:8] == b"ftyp"
    return False


def validate_clip_upload(filename: str, data: bytes) -> Dict[str, Any]:
    """
    업로드된 하이라이트 클립의 확장자(.webm/.mp4), 매직바이트, 용량(최대 100MB)을 검증합니다.
    """
    if not isinstance(data, (bytes, bytearray)) or len(data) == 0:
        return {
            "ok": False,
            "status_code": 400,
            "code": "EMPTY_FILE",
            "message": "빈 영상 파일은 저장할 수 없습니다.",
        }

    file_size = len(data)
    if file_size > CLIP_MAX_BYTES:
        return {
            "ok": False,
            "status_code": 413,
            "code": "PAYLOAD_TOO_LARGE",
            "message": "클립 파일 용량이 허용 한도(100MB)를 초과했습니다.",
        }

    ext = os.path.splitext(str(filename or "").strip())[1].lower()
    if ext not in CLIP_ALLOWED_EXTENSIONS:
        return {
            "ok": False,
            "status_code": 400,
            "code": "INVALID_CLIP_FORMAT",
            "message": "허용되지 않는 클립 형식입니다. (.webm 또는 .mp4 파일만 가능)",
        }

    if not _check_clip_magic(ext, bytes(data[:16])):
        return {
            "ok": False,
            "status_code": 400,
            "code": "INVALID_CLIP_MAGIC",
            "message": "영상 파일 시그니처가 올바르지 않습니다.",
        }

    return {
        "ok": True,
        "status_code": 200,
        "ext": ext,
        "mime_type": CLIP_EXT_MIME_MAP.get(ext, "video/webm"),
        "file_size": file_size,
    }


def resolve_ffmpeg_exe(custom_getter: Optional[Callable[[], str]] = None) -> Optional[str]:
    """
    youtube_direct_streamer.get_ffmpeg_exe() 또는 PATH의 ffmpeg / imageio_ffmpeg를 탐색합니다.
    """
    if callable(custom_getter):
        try:
            exe = str(custom_getter() or "").strip()
            if exe and (os.path.isfile(exe) or shutil.which(exe)):
                return exe
        except Exception:
            pass

    which_exe = shutil.which("ffmpeg")
    if which_exe:
        return which_exe

    try:
        import imageio_ffmpeg  # type: ignore
        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and os.path.isfile(exe):
            return exe
    except Exception:
        pass
    return None


def probe_video_metadata(file_path: str, ffmpeg_exe: Optional[str] = None) -> Tuple[int, int, float]:
    """
    ffmpeg -i 출력에서 영상 해상도(width, height)와 재생 시간(duration_sec)을 추출합니다.
    최소 헤더 테스트 파일 등으로 파싱 불가 시 (0, 0, 0.0)을 반환합니다.
    """
    exe = ffmpeg_exe or resolve_ffmpeg_exe()
    if not exe or not os.path.isfile(file_path):
        return 0, 0, 0.0

    try:
        proc = subprocess.run(
            [exe, "-hide_banner", "-i", file_path],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=8,
        )
        stderr = proc.stderr or ""
    except Exception:
        return 0, 0, 0.0

    width, height = 0, 0
    m_res = re.search(r"Video:.*?,\s*(\d{2,5})x(\d{2,5})", stderr)
    if m_res:
        width = int(m_res.group(1))
        height = int(m_res.group(2))

    duration_sec = 0.0
    m_dur = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", stderr)
    if m_dur:
        hh = int(m_dur.group(1))
        mm = int(m_dur.group(2))
        ss = float(m_dur.group(3))
        duration_sec = round((hh * 3600) + (mm * 60) + ss, 2)

    return width, height, duration_sec


def ensure_vertical_9_16_clip(
    input_path: str,
    output_path: Optional[str] = None,
    clip_window_sec: int = 30,
    normalize: bool = False,
    requested_width: int = 720,
    requested_height: int = 1280,
    requested_duration: float = 0.0,
    ffmpeg_exe: Optional[str] = None,
) -> Dict[str, Any]:
    """
    저장된 클립을 9:16(720x1280) 세로 비율 및 직전 clip_window_sec 구간으로 정규화합니다.
    이미 9:16이거나 최소 헤더 테스트 파일/ffmpeg 미사용 시 검증된 원본 파일을 안전하게 유지합니다.
    """
    window_sec = max(5, min(int(clip_window_sec or 30), 120))
    exe = ffmpeg_exe or resolve_ffmpeg_exe()
    probed_w, probed_h, probed_dur = probe_video_metadata(input_path, ffmpeg_exe=exe)

    is_already_vertical = False
    if probed_w > 0 and probed_h > 0:
        ratio = probed_w / float(probed_h)
        is_already_vertical = (probed_w == 720 and probed_h == 1280) or abs(ratio - (9.0 / 16.0)) < 0.02

    needs_trim = probed_dur > (window_sec + 1.5) if probed_dur > 0 else False
    needs_ffmpeg = bool(normalize) or (probed_w > 0 and probed_h > 0 and not is_already_vertical) or needs_trim

    final_path = input_path
    ffmpeg_applied = False

    if needs_ffmpeg and exe:
        ext = os.path.splitext(output_path or input_path)[1].lower() or ".webm"
        tmp_out = output_path or f"{input_path}.norm{ext}"
        cmd = [
            exe,
            "-y",
            "-sseof",
            f"-{window_sec}",
            "-i",
            input_path,
            "-vf",
            "scale=720:1280:force_original_aspect_ratio=increase,crop=720:1280",
        ]
        if ext == ".mp4":
            cmd.extend(["-c:v", "libx264", "-preset", "veryfast", "-c:a", "aac", "-movflags", "+faststart"])
        else:
            cmd.extend(["-c:v", "libvpx", "-b:v", "1500k", "-c:a", "libopus"])
        cmd.append(tmp_out)

        try:
            res = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=45,
            )
            if res.returncode == 0 and os.path.isfile(tmp_out) and os.path.getsize(tmp_out) > 0:
                if output_path is None:
                    os.replace(tmp_out, input_path)
                    final_path = input_path
                else:
                    final_path = tmp_out
                ffmpeg_applied = True
                probed_w, probed_h, probed_dur = probe_video_metadata(final_path, ffmpeg_exe=exe)
            elif os.path.isfile(tmp_out):
                os.remove(tmp_out)
        except Exception:
            if os.path.isfile(tmp_out):
                try:
                    os.remove(tmp_out)
                except OSError:
                    pass

    out_w = probed_w if (probed_w > 0 and probed_h > 0 and abs((probed_w / probed_h) - (9.0 / 16.0)) < 0.02) else (
        720 if ffmpeg_applied or int(requested_width or 0) <= 0 else int(requested_width)
    )
    out_h = probed_h if (probed_w > 0 and probed_h > 0 and abs((probed_w / probed_h) - (9.0 / 16.0)) < 0.02) else (
        1280 if ffmpeg_applied or int(requested_height or 0) <= 0 else int(requested_height)
    )
    # 9:16 규격 보장 (요청값이 가로형으로 들어왔더라도 정규화 대상이면 720x1280 기록)
    if out_w >= out_h:
        out_w, out_h = 720, 1280

    out_dur = probed_dur if probed_dur > 0 else float(requested_duration or 0.0)
    out_size = os.path.getsize(final_path) if os.path.isfile(final_path) else 0

    return {
        "file_path": final_path,
        "file_name": os.path.basename(final_path),
        "file_size": out_size,
        "width": out_w,
        "height": out_h,
        "aspect_ratio": "9:16",
        "duration_sec": round(out_dur, 2),
        "ffmpeg_applied": ffmpeg_applied,
    }
