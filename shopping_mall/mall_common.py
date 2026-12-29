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


_IMG_FMT_TO_EXT = {
    "JPEG": "jpg",
    "PNG": "png",
    "WEBP": "webp",
    "GIF": "gif",
}
_MAX_IMAGE_PIXELS = 80_000_000


def _detect_magic_image_format(raw_bytes: bytes) -> str:
    if not raw_bytes:
        return ""
    if raw_bytes.startswith(b"\xff\xd8\xff"):
        return "JPEG"
    if raw_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        return "PNG"
    if raw_bytes.startswith(b"GIF87a") or raw_bytes.startswith(b"GIF89a"):
        return "GIF"
    if len(raw_bytes) >= 12 and raw_bytes[:4] == b"RIFF" and raw_bytes[8:12] == b"WEBP":
        return "WEBP"
    if raw_bytes.startswith(b"BM"):
        return "BMP"
    return ""


def _flatten_to_rgb(im):
    from PIL import Image

    if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
        rgba = im.convert("RGBA")
        bg = Image.new("RGB", rgba.size, (255, 255, 255))
        bg.paste(rgba, mask=rgba.split()[3])
        return bg
    if im.mode != "RGB":
        return im.convert("RGB")
    return im


def _encode_image_to_limit(
    im,
    target_fmt: str,
    out_limit: int,
    allowed_set: set[str],
) -> tuple[Optional[bytes], str]:
    from PIL import Image

    resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS")

    has_alpha = im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info)
    save_fmt = target_fmt
    if save_fmt == "PNG" and not has_alpha and "JPEG" in allowed_set:
        # 불투명 대용량 PNG는 JPEG로 최적화하여 용량 제한 충족
        save_fmt = "JPEG"

    def _encode_once(img_obj, fmt_name: str, quality: Optional[int] = None) -> bytes:
        buf = io.BytesIO()
        if fmt_name == "JPEG":
            rgb = _flatten_to_rgb(img_obj)
            rgb.save(buf, format="JPEG", quality=int(quality or 85), optimize=True)
        elif fmt_name == "WEBP":
            w_img = img_obj
            if w_img.mode not in ("RGB", "RGBA"):
                w_img = w_img.convert("RGBA" if has_alpha else "RGB")
            w_img.save(buf, format="WEBP", quality=int(quality or 85), method=4)
        elif fmt_name == "PNG":
            img_obj.save(buf, format="PNG", optimize=True)
        else:
            img_obj.save(buf, format=fmt_name)
        return buf.getvalue()

    work_img = im
    for shrink_pass in range(4):
        if shrink_pass > 0:
            nw = max(1, int(round(work_img.size[0] * 0.75)))
            nh = max(1, int(round(work_img.size[1] * 0.75)))
            work_img = work_img.resize((nw, nh), resample)

        if save_fmt in ("JPEG", "WEBP"):
            qualities = (88, 82, 75) if shrink_pass == 0 else (75,)
            for q in qualities:
                cand = _encode_once(work_img, save_fmt, quality=q)
                if len(cand) <= out_limit:
                    return cand, _IMG_FMT_TO_EXT[save_fmt]
        else:
            cand = _encode_once(work_img, save_fmt)
            if len(cand) <= out_limit:
                return cand, _IMG_FMT_TO_EXT[save_fmt]
            if save_fmt == "PNG" and "WEBP" in allowed_set:
                w_cand = _encode_once(work_img, "WEBP", quality=82)
                if len(w_cand) <= out_limit:
                    return w_cand, "webp"
    return None, ""


def normalize_and_validate_uploaded_image(
    raw_bytes: bytes,
    ext: str,
    max_input_bytes: int,
    max_output_bytes: Optional[int] = None,
    allowed_formats: tuple[str, ...] = ("JPEG", "PNG", "WEBP", "GIF"),
    label: str = "이미지",
    max_dimension: int = 2400,
) -> tuple[bool, bytes, str, str]:
    """
    업로드된 이미지의 실제 바이트(매직 시그니처 + Pillow 디코딩)를 검증하고:
    - 확장자 불일치(예: .jpg 속 WebP/PNG)는 실제 정규 확장자로 안전 저장
    - 스마트폰 MPO(.jpg) / BMP는 표준 JPEG/PNG로 자동 변환
    - EXIF 회전(Orientation != 1)은 정방향 자동 보정
    - 출력 한도 초과 시 종횡비 유지 리사이즈 + 단계적 압축으로 최적화
    - 비이미지/HTML/악성 파일/디컴프레션 폭탄은 즉시 거부
    반환: (ok, normalized_bytes, final_ext, error_message)
    """
    if not raw_bytes:
        return False, b"", "", "빈 이미지 파일은 업로드할 수 없습니다."
    if len(raw_bytes) > max_input_bytes:
        max_mb = max(1, max_input_bytes // (1024 * 1024))
        return False, b"", "", f"{label}는 {max_mb}MB 이하만 업로드할 수 있습니다."

    out_limit = int(max_output_bytes) if max_output_bytes is not None else int(max_input_bytes)
    allowed_set = {str(f or "").upper() for f in allowed_formats if str(f or "").strip()}
    if not allowed_set:
        allowed_set = {"JPEG", "PNG", "WEBP", "GIF"}

    magic_fmt = _detect_magic_image_format(raw_bytes)
    if not magic_fmt:
        return False, b"", "", "유효한 이미지 파일이 아닙니다. (JPG, PNG, WebP, GIF 파일만 업로드 가능)"

    try:
        from PIL import Image, ImageOps
    except ImportError:
        target_fmt = "JPEG" if magic_fmt == "BMP" else magic_fmt
        if target_fmt not in allowed_set:
            return False, b"", "", f"지원하지 않는 {label} 형식입니다."
        if len(raw_bytes) > out_limit:
            max_mb = max(1, out_limit // (1024 * 1024))
            return False, b"", "", f"{label}는 {max_mb}MB 이하만 업로드할 수 있습니다."
        return True, raw_bytes, _IMG_FMT_TO_EXT.get(target_fmt, "jpg"), ""

    try:
        with Image.open(io.BytesIO(raw_bytes)) as im:
            detected_fmt = str(im.format or "").upper()
            if not detected_fmt:
                detected_fmt = magic_fmt
            if detected_fmt == "MPO":
                try:
                    im.seek(0)
                except Exception:
                    pass
                target_fmt = "JPEG"
            elif detected_fmt == "BMP":
                target_fmt = "JPEG" if "JPEG" in allowed_set else "PNG"
            else:
                target_fmt = detected_fmt

            if target_fmt not in allowed_set:
                return False, b"", "", f"지원하지 않는 {label} 형식입니다. ({', '.join(sorted(allowed_set))} 가능)"

            w, h = im.size
            if w <= 0 or h <= 0 or (int(w) * int(h)) > _MAX_IMAGE_PIXELS:
                return False, b"", "", "해상도가 너무 크거나 손상된 이미지 파일입니다."

            im.load()

            orientation = 1
            if target_fmt != "GIF":
                try:
                    exif = im.getexif()
                    orientation = int(exif.get(274, 1) or 1)
                except Exception:
                    orientation = 1

            needs_reencode = (
                detected_fmt in ("MPO", "BMP")
                or (target_fmt != "GIF" and orientation != 1)
                or len(raw_bytes) > out_limit
            )

            if not needs_reencode:
                return True, raw_bytes, _IMG_FMT_TO_EXT[target_fmt], ""

            work_im = im.copy()
            if target_fmt != "GIF":
                try:
                    work_im = ImageOps.exif_transpose(work_im)
                except Exception:
                    pass

            cur_w, cur_h = work_im.size
            resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS")
            if max_dimension and max_dimension > 0:
                if cur_h > cur_w * 2 and cur_w > 2000:
                    # 세로로 긴 상세페이지 이미지는 가로 폭만 제한해 글자 가독성 유지
                    new_w = min(2000, max_dimension) if max_dimension < 2000 else 2000
                    new_h = max(1, int(round(cur_h * (new_w / float(cur_w)))))
                    if new_w < cur_w:
                        work_im = work_im.resize((new_w, new_h), resample)
                elif len(raw_bytes) > out_limit and max(cur_w, cur_h) > max_dimension:
                    work_im.thumbnail((max_dimension, max_dimension), resample)
                elif max(cur_w, cur_h) > max_dimension and target_fmt != "GIF" and detected_fmt in ("MPO", "BMP"):
                    work_im.thumbnail((max_dimension, max_dimension), resample)

            if target_fmt == "GIF":
                if len(raw_bytes) <= out_limit:
                    return True, raw_bytes, "gif", ""
                max_mb = max(1, out_limit // (1024 * 1024))
                return False, b"", "", f"GIF {label}는 {max_mb}MB 이하만 업로드할 수 있습니다."

            out_bytes, final_ext = _encode_image_to_limit(work_im, target_fmt, out_limit, allowed_set)
            if not out_bytes:
                max_mb = max(1, out_limit // (1024 * 1024))
                return False, b"", "", f"{label} 용량을 {max_mb}MB 이하로 최적화하지 못했습니다."
            return True, out_bytes, final_ext, ""
    except Exception:
        return False, b"", "", "손상되었거나 유효하지 않은 이미지 파일입니다."


def validate_uploaded_image_bytes(
    raw_bytes: bytes,
    ext: str,
    max_bytes: int,
    label: str = "이미지",
) -> tuple[bool, str]:
    ok, _norm, _final_ext, err = normalize_and_validate_uploaded_image(
        raw_bytes,
        ext,
        max_input_bytes=max_bytes,
        max_output_bytes=max_bytes,
        allowed_formats=("JPEG", "PNG", "WEBP", "GIF"),
        label=label,
    )
    return ok, err
