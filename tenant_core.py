# -*- coding: utf-8 -*-
"""
테넌트(회원식별자) 검증 및 경로/상태 상수 유틸리티 (tenant_core.py)
"""

import re
import sqlite3
from typing import Optional, Tuple, Union

SLUG_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{1,30}[a-z0-9]$")

RESERVED_SLUGS = frozenset({
    "admin",
    "auth",
    "api",
    "static",
    "portal",
    "broadcast",
    "overlay",
    "obs",
    "obs-studio",
    "live-studio",
    "studio",
    "host",
    "inventory",
    "cs",
    "analytics",
    "cam",
    "remote-cam",
    "chat",
    "webhook",
    "download",
    "live",
    "mall",
    "cart",
    "checkout",
    "orders",
    "order-complete",
    "wishlist",
    "mypage",
    "policy",
    "main",
    "hq",
    "www",
    "app",
    "assets",
    "uploads",
    "status",
    "health",
    "sitemap",
    "robots",
    "favicon",
    "login",
    "register",
    "logout",
    "pending",
    "tenants",
    "tenant",
    "system",
    "metrics",
    "docs",
    "well-known",
})

WINDOWS_RESERVED_DEVICE_NAMES = frozenset({
    "con",
    "prn",
    "aux",
    "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
})

TENANT_USER_STATUSES = frozenset({
    "PENDING",
    "APPROVED",
    "REJECTED",
    "SUSPENDED",
    "TERMINATED",
})

ACTIVE_OR_LOCKED_USER_STATUSES = frozenset({
    "PENDING",
    "APPROVED",
    "SUSPENDED",
    "TERMINATED",
})


def normalize_tenant_slug(slug: Optional[str]) -> str:
    """회원식별자 문자열을 정규화(소문자/공백제거)합니다."""
    return str(slug or "").strip().lower()


def validate_tenant_slug(
    slug: Optional[str],
    db: Optional[Union[sqlite3.Connection, str]] = None,
    exclude_user_id: Optional[int] = None,
) -> Tuple[bool, str]:
    """
    회원식별자(tenant_slug)의 형식, 예약어, Windows 장치명, 중복 및 해지 재사용 여부를 검증합니다.
    반환: (is_valid: bool, error_message: str)
    """
    raw = str(slug or "").strip()
    if not raw:
        return False, "회원식별자(tenant_slug)를 입력해 주세요."
    if len(raw) < 3 or len(raw) > 32:
        return False, "회원식별자는 3~32자 사이여야 합니다."
    if not SLUG_PATTERN.match(raw):
        return (
            False,
            "회원식별자는 영문 소문자, 숫자, 하이픈(-)만 사용할 수 있으며 시작과 끝은 영문 소문자 또는 숫자여야 합니다.",
        )
    if "--" in raw:
        return False, "회원식별자에는 연속된 하이픈(--)을 사용할 수 없습니다."
    if raw in RESERVED_SLUGS:
        return False, f"'{raw}'은(는) 시스템 예약어이므로 회원식별자로 사용할 수 없습니다."
    if raw in WINDOWS_RESERVED_DEVICE_NAMES:
        return False, f"'{raw}'은(는) 시스템 예약 장치명이므로 회원식별자로 사용할 수 없습니다."

    if db is not None:
        own_conn = False
        conn: Optional[sqlite3.Connection] = None
        try:
            if isinstance(db, str):
                conn = sqlite3.connect(db, check_same_thread=False, timeout=20.0)
                conn.row_factory = sqlite3.Row
                own_conn = True
            else:
                conn = db

            cur = conn.cursor()

            # 1) 영구 잠금(해지/차단) 테이블 검사
            try:
                cur.execute("SELECT slug FROM reserved_slugs WHERE slug = ?", (raw,))
                if cur.fetchone():
                    return False, "해지되었거나 사용이 영구 제한된 회원식별자입니다."
            except sqlite3.OperationalError:
                pass

            # 2) tenants 테이블 검사 (APPROVED, SUSPENDED, TERMINATED 모두 재사용 불가)
            try:
                cur.execute(
                    "SELECT id, owner_user_id, status FROM tenants WHERE tenant_slug = ?",
                    (raw,),
                )
                t_row = cur.fetchone()
                if t_row:
                    t_status = str(t_row["status"] if isinstance(t_row, sqlite3.Row) else t_row[2]).upper()
                    t_owner = t_row["owner_user_id"] if isinstance(t_row, sqlite3.Row) else t_row[1]
                    if t_status == "TERMINATED" or exclude_user_id is None or int(t_owner) != int(exclude_user_id):
                        return False, "이미 사용 중이거나 해지된 회원식별자입니다."
            except sqlite3.OperationalError:
                pass

            # 3) studio_users 테이블 검사
            try:
                cur.execute(
                    "SELECT id, status, reapply_blocked FROM studio_users WHERE tenant_slug = ?",
                    (raw,),
                )
                for u_row in cur.fetchall():
                    u_id = u_row["id"] if isinstance(u_row, sqlite3.Row) else u_row[0]
                    u_status = str(u_row["status"] if isinstance(u_row, sqlite3.Row) else u_row[1]).upper()
                    u_blocked = int((u_row["reapply_blocked"] if isinstance(u_row, sqlite3.Row) else u_row[2]) or 0)
                    if u_status == "TERMINATED" or u_blocked == 1:
                        return False, "사용이 제한되었거나 해지된 회원식별자입니다."
                    if exclude_user_id is not None and int(u_id) == int(exclude_user_id):
                        continue
                    if u_status in ACTIVE_OR_LOCKED_USER_STATUSES:
                        return False, "이미 신청되었거나 사용 중인 회원식별자입니다."
            except sqlite3.OperationalError:
                pass
        finally:
            if own_conn and conn is not None:
                conn.close()

    return True, ""
