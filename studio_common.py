# -*- coding: utf-8 -*-
"""
루트 스튜디오/관리자 백엔드 공통 유틸리티 (studio_common.py)
- JSON 요청 본문 엄격 파싱(dict 검증 + HTTP 400 반환)
- 엄격한 정수/실수 파싱(bool/NaN/Inf 차단 및 범위 검증)
- 요청 호스트·스킴 추출 및 공개 URL 해석
"""

import json
import math
import os
from typing import Any, Callable, Dict, Optional, Tuple

from flask import jsonify, request


def read_json_dict(
    allow_form: bool = False,
    error_code: str = "INVALID_JSON",
    message: str = "유효한 JSON 객체(dict) 형식의 요청 본문이 필요합니다.",
) -> Tuple[Optional[Dict[str, Any]], Optional[Tuple[Any, int]]]:
    """
    Flask 요청에서 JSON 객체(dict) 본문을 안전하게 파싱합니다.
    - 본문이 비어 있으면 `{}`(또는 `allow_form=True`일 때 form dict)를 반환합니다.
    - JSON 문법 오류 또는 비-객체 JSON(`[]`, `"str"`, `123`, `true`, `null`)이면
      HTTP 400 JSON 에러 응답 튜플을 반환합니다.
    """
    if allow_form and request.form:
        return request.form.to_dict(), None

    raw_body = request.get_data(cache=True) or b""
    if not raw_body.strip():
        if allow_form and request.form:
            return request.form.to_dict(), None
        return {}, None

    mimetype = (request.mimetype or "").lower()
    if not request.is_json and mimetype in (
        "application/x-www-form-urlencoded",
        "multipart/form-data",
    ):
        if allow_form and request.form:
            return request.form.to_dict(), None
        return {}, None

    try:
        parsed = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return None, (
            jsonify({
                "status": "error",
                "code": error_code,
                "message": "올바른 JSON 형식이 아닙니다.",
            }),
            400,
        )

    if not isinstance(parsed, dict):
        return None, (
            jsonify({
                "status": "error",
                "code": error_code,
                "message": message,
            }),
            400,
        )

    return parsed, None


def parse_strict_int(
    val: Any,
    min_val: Optional[int] = None,
    max_val: Optional[int] = None,
    default: Optional[int] = None,
    clamp: bool = False,
) -> Optional[int]:
    """bool·NaN·Inf·비정수 문자열을 배제하고 엄격하게 정수를 파싱합니다."""
    if val is None or isinstance(val, bool):
        return default
    if isinstance(val, int):
        parsed = val
    elif isinstance(val, float):
        if not math.isfinite(val) or not val.is_integer():
            return default
        parsed = int(val)
    elif isinstance(val, str):
        s = val.strip()
        if not s:
            return default
        try:
            parsed = int(s, 10)
        except ValueError:
            return default
    else:
        return default

    if min_val is not None and parsed < min_val:
        return min_val if clamp else default
    if max_val is not None and parsed > max_val:
        return max_val if clamp else default
    return parsed


def parse_strict_float(
    val: Any,
    min_val: Optional[float] = None,
    max_val: Optional[float] = None,
    default: Optional[float] = None,
    clamp: bool = False,
) -> Optional[float]:
    """bool·NaN·Inf·비숫자 입력을 배제하고 유한한 실수를 파싱합니다."""
    if val is None or isinstance(val, bool):
        return default
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return default
        val = s
    elif not isinstance(val, (int, float)):
        return default

    try:
        parsed = float(val)
    except (TypeError, ValueError, OverflowError):
        return default

    if not math.isfinite(parsed):
        return default

    if min_val is not None and parsed < min_val:
        return float(min_val) if clamp else default
    if max_val is not None and parsed > max_val:
        return float(max_val) if clamp else default
    return parsed


def parse_optional_str(
    data: Dict[str, Any],
    key: str,
    default: str = "",
    strip: bool = True,
) -> Tuple[Optional[str], bool]:
    """요청 dict에서 선택 문자열 필드를 검증·추출합니다. None/미지정이면 default, 비-문자열이면 (None, False)를 반환합니다."""
    if key not in data or data[key] is None:
        return (default.strip() if strip else default), True
    val = data[key]
    if not isinstance(val, str):
        return None, False
    out = val.strip() if strip else val
    return (out if out else (default.strip() if strip else default)), True


def parse_item_id(val: Any) -> Optional[int]:
    """상품 ID(양의 정수 또는 'item-<정수>' 문자열)를 엄격하게 파싱합니다."""
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, str):
        s = val.strip()
        if s.startswith("item-"):
            s = s[5:].strip()
        return parse_strict_int(s, min_val=1)
    return parse_strict_int(val, min_val=1)


def extract_request_hostname_and_scheme() -> Tuple[str, str]:
    """현재 브라우저가 접속한 서버의 프로토콜(http/https)과 호스트명을 추출합니다."""
    try:
        fwd_host = (request.headers.get("X-Forwarded-Host") or "").split(",")[0].strip()
        raw_host = fwd_host or (request.host or "localhost")
        if raw_host.startswith("[") and "]" in raw_host:
            hostname = raw_host[: raw_host.index("]") + 1]
        else:
            hostname = raw_host.split(":")[0].strip() or "localhost"
        scheme = (request.headers.get("X-Forwarded-Proto") or request.scheme or "http").split(",")[0].strip()
        return scheme, hostname
    except Exception:
        return "http", "localhost"


def normalize_mall_port_url(raw_url: str, default_port: int = 6001) -> str:
    """이전 기본 포트(:3000, :6000)로 저장된 쇼핑몰 URL을 현재 포트로 보정합니다."""
    u = str(raw_url or "").strip().rstrip("/")
    if not u:
        return f"http://127.0.0.1:{default_port}"
    for legacy_p in (":3000", ":6000"):
        if u.endswith(legacy_p):
            u = u[: -len(legacy_p)] + f":{default_port}"
        elif f"{legacy_p}/" in u:
            u = u.replace(f"{legacy_p}/", f":{default_port}/", 1)
    return u


def resolve_public_url(
    port: int,
    env_var_name: str = "",
    fallback_env_url: str = "",
    remote_url_getter: Optional[Callable[[], Optional[str]]] = None,
    normalize_legacy_mall_port: bool = False,
) -> str:
    """공개 접속 URL(환경변수 -> 원격 설정 -> 현재 요청 호스트:포트)을 일관되게 해석합니다."""
    raw_env_pub = (
        os.getenv(env_var_name, fallback_env_url) if env_var_name else fallback_env_url
    ).strip().rstrip("/")
    if raw_env_pub and not any(h in raw_env_pub for h in ("localhost", "127.0.0.1")):
        return normalize_mall_port_url(raw_env_pub, port) if normalize_legacy_mall_port else raw_env_pub
    if callable(remote_url_getter):
        try:
            remote_u = str(remote_url_getter() or "").strip()
            if remote_u:
                return normalize_mall_port_url(remote_u, port) if normalize_legacy_mall_port else remote_u
        except Exception:
            pass
    scheme, hostname = extract_request_hostname_and_scheme()
    return f"{scheme}://{hostname}:{int(port)}"
