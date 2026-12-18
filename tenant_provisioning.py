# -*- coding: utf-8 -*-
"""
원자적 자동 분양 프로비저닝 엔진 (tenant_provisioning.py)
승인(APPROVED) 또는 유효한 초대코드 즉시 승인 시:
  1. tenants 레코드 및 OBS/분양 몰 초기 설정 생성
  2. 회원 독립 OBS DB(obs.db) 및 몰 DB(mall.db) 스키마 초기화 (상품/주문 0건)
  3. 회원 독립 공개 업로드 및 비공개 아카이브/백업 디렉토리 생성
  4. 전용 보안 자격증명(cam/ov/live_order/sync/webhook/agent secrets) 발급
  5. 어느 한 단계라도 실패 시 DB/디렉토리 보상 롤백하여 PENDING 유지
  6. 커밋 후 비동기/non-blocking 개설 안내 알림 발송
"""

import json
import os
import secrets
import shutil
import sqlite3
import sys
import threading
from datetime import datetime
from typing import Callable, Optional

import database
import tenant_core

PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
SHOPPING_MALL_DIR = os.path.join(PROJECT_ROOT, "shopping_mall")
if SHOPPING_MALL_DIR not in sys.path:
    sys.path.insert(0, SHOPPING_MALL_DIR)

import mall_database  # noqa: E402


def _seed_tenant_obs_db(obs_db_path: str, slug: str, display_name: str, now_str: str) -> None:
    """회원 전용 obs.db에 초기 9:16 오버레이, 티커, 기본 계좌 템플릿을 시드합니다."""
    conn = database.get_connection(db_path=obs_db_path)
    try:
        cur = conn.cursor()
        initial_states = {
            "overlay_config": {
                "aspect_ratio": "9:16",
                "theme": "dark",
                "brand_name": display_name,
                "ticker_text": f"{display_name} LIVE 방송 중입니다!",
                "ticker_enabled": True,
                "tenant_slug": slug,
            },
            "payment_template": {
                "bank_name": "",
                "account_number": "",
                "account_holder": display_name,
                "guide_text": "입금 후 성함을 채팅으로 남겨주세요.",
            },
            "broadcast_config": {
                "tenant_slug": slug,
                "display_name": display_name,
            },
        }
        for key, val in initial_states.items():
            cur.execute(
                """
                INSERT OR REPLACE INTO overlay_state (key, value, updated_at)
                VALUES (?, ?, ?)
                """,
                (key, json.dumps(val, ensure_ascii=False), now_str),
            )
        conn.commit()
    finally:
        conn.close()


def _seed_tenant_mall_db(
    mall_db_path: str,
    slug: str,
    display_name: str,
    email: str,
    phone: str,
    now_str: str,
    owner_password_hash: str = "",
) -> None:
    """회원 전용 mall.db에 초기 스토어 정보(브랜드명=display_name), 기본 약관 템플릿을 시드합니다."""
    conn = mall_database.get_connection(db_path=mall_db_path)
    try:
        cur = conn.cursor()
        store_info = dict(mall_database.DEFAULT_STORE_INFO)
        store_info.update({
            "brand_name": display_name,
            "company_name": display_name,
            "ceo_name": display_name,
            "privacy_officer": display_name,
            "bank_holder": display_name,
            "contact_email": email or store_info.get("contact_email", ""),
            "cs_phone": phone or store_info.get("cs_phone", ""),
            "hosting_provider": f"{display_name} (골라방 LIVE)",
            "tenant_slug": slug,
        })
        policy_defaults = dict(mall_database.DEFAULT_MALL_POLICIES)

        for key, val in (
            ("store_info", store_info),
            ("policy_defaults", policy_defaults),
        ):
            cur.execute(
                """
                INSERT OR REPLACE INTO mall_live_state (key, value, updated_at)
                VALUES (?, ?, ?)
                """,
                (key, json.dumps(val, ensure_ascii=False), now_str),
            )

        owner_email = str(email or "").strip().lower()
        owner_pw_hash = str(owner_password_hash or "").strip()
        if owner_email and owner_pw_hash:
            owner_phone = str(phone or "").strip() or "010-0000-0000"
            cur.execute(
                """
                INSERT INTO mall_users (email, password_hash, name, phone, role, is_active, created_at)
                VALUES (?, ?, ?, ?, 'ADMIN', 1, ?)
                ON CONFLICT(email) DO UPDATE SET
                    password_hash = excluded.password_hash,
                    name = excluded.name,
                    phone = excluded.phone,
                    role = 'ADMIN',
                    is_active = 1,
                    withdrawn_at = ''
                """,
                (owner_email, owner_pw_hash, display_name, owner_phone, now_str),
            )
        conn.commit()
    finally:
        conn.close()


def _dispatch_provisioned_notification(tenant_record: dict, user_record: dict) -> None:
    """커밋 완료 후 개설 안내 알림을 비동기로 기록/발송합니다 (실패해도 분양에 영향 없음)."""
    def _worker():
        try:
            database.log_security_audit(
                action="TENANT_PROVISION_NOTIFIED",
                actor_id=str(user_record.get("username") or "SYSTEM"),
                detail=(
                    f"slug={tenant_record.get('tenant_slug')}, "
                    f"obs=/{tenant_record.get('tenant_slug')}/obs, "
                    f"mall=/{tenant_record.get('tenant_slug')}/mall"
                ),
            )
        except Exception:
            pass

    t = threading.Thread(target=_worker, daemon=True)
    t.start()


def provision_tenant_for_user(
    user_id: int,
    conn: Optional[sqlite3.Connection] = None,
    base_dir: Optional[str] = None,
    notify_fn: Optional[Callable[[dict, dict], None]] = None,
    actor_id: str = "SYSTEM",
    ip_address: str = "",
) -> dict:
    """
    지정된 studio_users 회원에 대해 독립 분양 공간(DB/디렉토리/시크릿/초기설정)을 원자적으로 생성합니다.
    어느 단계에서든 실패 시 DB 변경 및 생성된 디렉토리를 보상 롤백하여 PENDING 상태를 유지합니다.
    """
    root_dir = os.path.abspath(base_dir or PROJECT_ROOT)
    own_conn = conn is None
    active_conn = conn if conn is not None else database.get_connection()
    created_roots: list[str] = []
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    try:
        cur = active_conn.cursor()
        cur.execute(
            """
            SELECT id, username, email, password_hash, display_name, phone, role, status, tenant_slug
            FROM studio_users
            WHERE id = ?
            """,
            (int(user_id),),
        )
        user_row = cur.fetchone()
        if not user_row:
            return {"ok": False, "message": "대상 회원을 찾을 수 없습니다."}

        user_dict = dict(user_row)
        cur_status = str(user_dict.get("status") or "").upper()
        if cur_status == "TERMINATED":
            return {"ok": False, "message": "해지(TERMINATED)된 회원은 분양 개설이 불가합니다."}

        slug = tenant_core.normalize_tenant_slug(user_dict.get("tenant_slug"))
        ok_slug, slug_msg = tenant_core.validate_tenant_slug(
            slug, db=active_conn, exclude_user_id=int(user_id)
        )
        if not ok_slug:
            return {"ok": False, "message": slug_msg}

        # 이미 분양 레코드가 존재하는 경우 (정지 해제 등)
        cur.execute("SELECT * FROM tenants WHERE owner_user_id = ?", (int(user_id),))
        existing_tenant = cur.fetchone()
        if existing_tenant:
            existing_dict = dict(existing_tenant)
            if str(existing_dict.get("status") or "").upper() == "TERMINATED":
                return {"ok": False, "message": "해지(TERMINATED)된 테넌트는 복구할 수 없습니다."}
            cur.execute(
                """
                UPDATE studio_users
                SET status = 'APPROVED',
                    approved_at = CASE WHEN approved_at = '' THEN ? ELSE approved_at END,
                    suspended_reason = '',
                    suspended_at = '',
                    failed_login_count = 0,
                    locked_until = 0
                WHERE id = ?
                """,
                (now_str, int(user_id)),
            )
            cur.execute(
                "UPDATE tenants SET status = 'APPROVED', updated_at = ? WHERE id = ?",
                (now_str, existing_dict["id"]),
            )
            if own_conn:
                active_conn.commit()
            return {
                "ok": True,
                "already_provisioned": True,
                "tenant": existing_dict,
                "urls": {
                    "obs": f"/{slug}/obs",
                    "mall": f"/{slug}/mall",
                    "mall_admin": f"/{slug}/mall/admin",
                },
            }

        display_name = str(user_dict.get("display_name") or user_dict.get("username") or slug).strip()

        # ③ 독립 파일/미디어 저장소 경로 정의
        upload_root = os.path.join(root_dir, "static", "uploads", "tenants", slug)
        data_root = os.path.join(root_dir, "data", "tenants", slug)

        for candidate_root in (upload_root, data_root):
            if not os.path.exists(candidate_root):
                created_roots.append(candidate_root)

        upload_products_dir = os.path.join(upload_root, "products")
        upload_overlays_dir = os.path.join(upload_root, "overlays")
        upload_reviews_dir = os.path.join(upload_root, "reviews")
        archive_dir = os.path.join(data_root, "archives")
        backup_dir = os.path.join(data_root, "backups")
        audio_dir = os.path.join(data_root, "audio")
        clips_dir = os.path.join(data_root, "clips")

        for d in (
            upload_products_dir,
            upload_overlays_dir,
            upload_reviews_dir,
            archive_dir,
            backup_dir,
            audio_dir,
            clips_dir,
        ):
            os.makedirs(d, exist_ok=True)

        # ④ 전용 보안 자격증명 발급
        secrets_bundle = {
            "cam_secret": secrets.token_urlsafe(32),
            "ov_secret": secrets.token_urlsafe(32),
            "live_order_secret": secrets.token_urlsafe(32),
            "sync_secret": secrets.token_urlsafe(32),
            "webhook_secret": secrets.token_urlsafe(32),
            "agent_secret": secrets.token_urlsafe(32),
        }

        # ② 회원 독립 OBS DB 및 분양 몰 DB 스키마 초기화
        obs_db_path = os.path.join(data_root, "obs.db")
        mall_db_path = os.path.join(data_root, "mall.db")
        database.init_db(reset=False, db_path=obs_db_path)
        mall_database.init_mall_db(db_path=mall_db_path, create_default_admin=False)

        # ① 회원 전용 OBS 및 몰 초기 설정 시드
        _seed_tenant_obs_db(obs_db_path, slug, display_name, now_str)
        _seed_tenant_mall_db(
            mall_db_path,
            slug,
            display_name,
            str(user_dict.get("email") or ""),
            str(user_dict.get("phone") or ""),
            now_str,
            owner_password_hash=str(user_dict.get("password_hash") or ""),
        )

        # ①-b 메인 DB에 tenants 레코드 생성 및 studio_users APPROVED 전환
        cur.execute(
            """
            INSERT INTO tenants (
                tenant_slug, owner_user_id, status, display_name,
                obs_db_path, mall_db_path, upload_dir, archive_dir,
                cam_secret, ov_secret, live_order_secret, sync_secret, webhook_secret, agent_secret,
                created_at, updated_at
            )
            VALUES (?, ?, 'APPROVED', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                slug,
                int(user_id),
                display_name,
                obs_db_path,
                mall_db_path,
                upload_root,
                archive_dir,
                secrets_bundle["cam_secret"],
                secrets_bundle["ov_secret"],
                secrets_bundle["live_order_secret"],
                secrets_bundle["sync_secret"],
                secrets_bundle["webhook_secret"],
                secrets_bundle["agent_secret"],
                now_str,
                now_str,
            ),
        )
        tenant_id = cur.lastrowid

        cur.execute(
            """
            UPDATE studio_users
            SET status = 'APPROVED',
                approved_at = ?,
                provisioned_at = ?,
                reject_reason = '',
                suspended_reason = '',
                suspended_at = '',
                failed_login_count = 0,
                locked_until = 0
            WHERE id = ?
            """,
            (now_str, now_str, int(user_id)),
        )

        if own_conn:
            active_conn.commit()

        tenant_record = {
            "id": tenant_id,
            "tenant_slug": slug,
            "owner_user_id": int(user_id),
            "status": "APPROVED",
            "display_name": display_name,
            "obs_db_path": obs_db_path,
            "mall_db_path": mall_db_path,
            "upload_dir": upload_root,
            "archive_dir": archive_dir,
            **secrets_bundle,
            "created_at": now_str,
            "updated_at": now_str,
        }

    except Exception as exc:
        # ⑤ 보상 롤백: DB 트랜잭션 롤백 및 생성된 디렉토리 삭제
        try:
            active_conn.rollback()
        except Exception:
            pass
        for root_p in created_roots:
            shutil.rmtree(root_p, ignore_errors=True)
        try:
            database.log_security_audit(
                action="TENANT_PROVISION_FAILED",
                actor_id=actor_id,
                ip_address=ip_address,
                detail=f"user_id={user_id}, error={exc}",
            )
        except Exception:
            pass
        return {"ok": False, "message": f"자동 분양 프로비저닝 중 오류가 발생하여 롤백되었습니다: {exc}"}
    finally:
        if own_conn:
            active_conn.close()

    # ⑥ 커밋 후 비동기/non-blocking 개설 안내 알림
    try:
        database.log_security_audit(
            action="TENANT_PROVISIONED",
            actor_id=actor_id,
            ip_address=ip_address,
            detail=f"user_id={user_id}, slug={slug}",
        )
    except Exception:
        pass

    try:
        if notify_fn is not None:
            notify_fn(tenant_record, user_dict)
        else:
            _dispatch_provisioned_notification(tenant_record, user_dict)
    except Exception:
        pass

    return {
        "ok": True,
        "tenant": tenant_record,
        "urls": {
            "obs": f"/{slug}/obs",
            "mall": f"/{slug}/mall",
            "mall_admin": f"/{slug}/mall/admin",
        },
    }


def approve_and_provision_user(
    user_id: int,
    actor_id: str = "admin",
    ip_address: str = "",
    base_dir: Optional[str] = None,
) -> dict:
    """관리자 승인 시 원자적 분양 프로비저닝을 실행합니다."""
    with database.db_lock:
        return provision_tenant_for_user(
            user_id=user_id,
            base_dir=base_dir,
            actor_id=actor_id,
            ip_address=ip_address,
        )
