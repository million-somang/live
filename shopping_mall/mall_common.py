# -*- coding: utf-8 -*-
"""
독립 쇼핑몰 공용 백엔드 유틸리티 모듈 (mall_common.py)
- 단독 배포(shopping_mall/) 경계 준수: 상위 루트(d:\\project\\live) 모듈 임포트 금지
- 순환 참조 방지를 위해 모듈 최상위에서 mall_database를 임포트하지 않음
"""

from __future__ import annotations

import io
import math
import re
from datetime import datetime
from typing import Any, Optional

from flask import current_app, jsonify, request, session

SQLITE_INT64_MIN = -9223372036854775808
SQLITE_INT64_MAX = 9223372036854775807

_BOOL_TRUE_STRS = ("1", "true", "yes", "y", "on")
_BOOL_FALSE_STRS = ("0", "false", "no", "n", "off", "")


def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def parse_bool_flag(val: Any, default: bool = False) -> bool:
    if isinstance(val, bool):
        return val
    if val is None:
        return default
    if isinstance(val, (int, float)):
        if isinstance(val, float) and not math.isfinite(val):
            return default
        return int(val) != 0
    s = str(val).strip().lower()
    if s in _BOOL_TRUE_STRS:
        return True
    if s in _BOOL_FALSE_STRS:
        return False
    return default


parse_strict_bool = parse_bool_flag


def parse_strict_int(
    val: Any,
    min_val: Optional[int] = None,
    max_val: Optional[int] = None,
    allow_commas: bool = False,
    allow_integral_float: bool = False,
    allow_plus: bool = False,
) -> Optional[int]:
    """bool/NaN/Inf/비수치 문자열 및 범위 초과 정수를 거부합니다."""
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, float):
        if not allow_integral_float or not math.isfinite(val) or not val.is_integer():
            return None
        num = int(val)
    elif isinstance(val, int):
        num = val
    else:
        s = str(val).strip()
        if allow_commas:
            s = s.replace(",", "")
        pattern = r"[+-]?[0-9]+" if allow_plus else r"-?[0-9]+"
        if not s or not re.fullmatch(pattern, s):
            return None
        is_neg = s.startswith("-")
        digits = (s[1:] if s[0] in "+-" else s).lstrip("0") or "0"
        if len(digits) > 19:
            return None
        num = -int(digits) if is_neg else int(digits)

    if num < SQLITE_INT64_MIN or num > SQLITE_INT64_MAX:
        return None
    if min_val is not None and num < min_val:
        return None
    if max_val is not None and num > max_val:
        return None
    return num


def parse_strict_int64(
    val: Any,
    min_val: Optional[int] = None,
    max_val: Optional[int] = None,
) -> Optional[int]:
    """bool/float/문자열 쓰레기값 및 SQLite int64 범위 초과 정수를 거부합니다."""
    return parse_strict_int(
        val,
        min_val=min_val,
        max_val=max_val,
        allow_commas=False,
        allow_integral_float=False,
        allow_plus=False,
    )


def parse_strict_non_neg_int(
    raw_val: Any,
    field_name: str = "값",
    max_val: Optional[int] = None,
    default: Optional[int] = None,
) -> tuple[bool, Optional[int], str]:
    effective_max = (
        SQLITE_INT64_MAX
        if max_val is None
        else min(int(max_val), SQLITE_INT64_MAX)
    )
    if raw_val is None or (isinstance(raw_val, str) and raw_val.strip() == ""):
        if default is not None:
            return True, int(default), ""
        return False, None, f"{field_name}을(를) 입력해 주세요."
    if isinstance(raw_val, bool):
        return False, None, f"{field_name}은(는) 0 이상의 정수로 입력해 주세요."
    if isinstance(raw_val, float):
        if math.isnan(raw_val) or math.isinf(raw_val) or not raw_val.is_integer():
            return False, None, f"{field_name}은(는) 0 이상의 정수로 입력해 주세요."
        parsed = int(raw_val)
    elif isinstance(raw_val, int):
        parsed = int(raw_val)
    else:
        s = str(raw_val).strip().replace(",", "")
        if not re.fullmatch(r"-?[0-9]+", s):
            return False, None, f"{field_name}은(는) 0 이상의 정수로 입력해 주세요."
        is_neg = s.startswith("-")
        digits = (s[1:] if is_neg else s).lstrip("0") or "0"
        if is_neg and digits != "0":
            return False, None, f"{field_name}은(는) 0 이상이어야 합니다."
        if len(digits) > 19:
            if max_val is not None:
                return False, None, f"{field_name}은(는) {effective_max:,} 이하로 입력해 주세요."
            return False, None, f"{field_name}이(가) 허용 범위를 초과했습니다."
        try:
            parsed = int(digits)
        except ValueError:
            return False, None, f"{field_name}이(가) 허용 범위를 초과했습니다."

    if parsed < 0:
        return False, None, f"{field_name}은(는) 0 이상이어야 합니다."
    if parsed > effective_max:
        if max_val is not None:
            return False, None, f"{field_name}은(는) {effective_max:,} 이하로 입력해 주세요."
        return False, None, f"{field_name}이(가) 허용 범위를 초과했습니다."
    return True, parsed, ""


def parse_clamped_query_int(raw_val: Any, default_val: int, min_val: int, max_val: int) -> int:
    if raw_val is None or isinstance(raw_val, bool):
        return default_val
    s = str(raw_val).strip()
    if not s or not re.fullmatch(r"-?[0-9]+", s):
        return default_val
    is_neg = s.startswith("-")
    digits = (s[1:] if is_neg else s).lstrip("0") or "0"
    if len(digits) > 19:
        return min_val if is_neg else max_val
    val = -int(digits) if is_neg else int(digits)
    if val <= 0:
        return default_val
    return max(min_val, min(val, max_val))


def escape_like_pattern(val: Any) -> str:
    return str(val or "").replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def resolve_current_user() -> Optional[dict]:
    fn = current_app.config.get("MALL_GET_CURRENT_USER")
    if callable(fn):
        return fn()
    uid = session.get("mall_user_id")
    if uid:
        parsed_uid = parse_strict_int(uid, min_val=1)
        if parsed_uid is not None:
            try:
                import mall_database
            except ImportError:
                from shopping_mall import mall_database
            return mall_database.get_mall_user_by_id(parsed_uid)
    return None


def read_json_dict(allow_form: bool = False) -> tuple[Optional[dict], Optional[tuple]]:
    """요청 JSON 본문이 dict인지 엄격히 검증하고 비-객체/손상 JSON은 HTTP 400으로 거부합니다."""
    if request.is_json:
        raw = request.get_json(silent=True)
        if raw is None:
            raw_bytes = request.get_data() or b""
            if raw_bytes.strip():
                return None, (
                    jsonify({"status": "error", "ok": False, "message": "유효한 JSON 객체 형식이 아닙니다."}),
                    400,
                )
            return {}, None
        if not isinstance(raw, dict):
            return None, (
                jsonify({"status": "error", "ok": False, "message": "요청 본문은 JSON 객체(dict)여야 합니다."}),
                400,
            )
        return raw, None
    if allow_form:
        return request.form.to_dict(), None
    raw = request.get_json(silent=True)
    if raw is None:
        return {}, None
    if not isinstance(raw, dict):
        return None, (
            jsonify({"status": "error", "ok": False, "message": "요청 본문은 JSON 객체(dict)여야 합니다."}),
            400,
        )
    return raw, None


def read_request_payload() -> dict:
    if request.is_json:
        data = request.get_json(silent=True)
        return data if isinstance(data, dict) else {}
    return request.form.to_dict()


def validate_uploaded_image_bytes(
    raw_bytes: bytes,
    ext: str,
    max_bytes: int,
    label: str = "이미지",
) -> tuple[bool, str]:
    if not raw_bytes:
        return False, "빈 이미지 파일은 업로드할 수 없습니다."
    if len(raw_bytes) > max_bytes:
        max_mb = max(1, max_bytes // (1024 * 1024))
        return False, f"{label}는 {max_mb}MB 이하만 업로드할 수 있습니다."

    e = str(ext or "").lower()
    magic_ok = False
    if e == "png":
        magic_ok = raw_bytes.startswith(b"\x89PNG\r\n\x1a\n")
    elif e in ("jpg", "jpeg", "jfif"):
        magic_ok = raw_bytes.startswith(b"\xff\xd8\xff")
    elif e == "gif":
        magic_ok = raw_bytes.startswith(b"GIF87a") or raw_bytes.startswith(b"GIF89a")
    elif e == "webp":
        magic_ok = len(raw_bytes) >= 12 and raw_bytes[:4] == b"RIFF" and raw_bytes[8:12] == b"WEBP"

    if not magic_ok:
        return False, "이미지 파일의 실제 헤더가 확장자와 일치하지 않습니다."

    try:
        from PIL import Image

        expected_fmt = "JPEG" if e in ("jpg", "jpeg", "jfif") else e.upper()
        with Image.open(io.BytesIO(raw_bytes)) as im:
            detected_fmt = str(im.format or "").upper()
            im.verify()
        if detected_fmt != expected_fmt:
            return False, "이미지 포맷 검증에 실패했습니다."
    except ImportError:
        pass
    except Exception:
        return False, "손상되었거나 유효하지 않은 이미지 파일입니다."

    return True, ""
