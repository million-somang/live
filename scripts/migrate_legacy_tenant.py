# -*- coding: utf-8 -*-
"""
기존 단일 데이터(live_commerce.db / studio_users)를 지정된 분양 테넌트로 안전하게 스냅샷·이관하는 CLI 유틸리티.
자동 실행되지 않으며, 운영자가 명시적으로 실행할 때만 동작합니다.

사용 예:
  python scripts/migrate_legacy_tenant.py --username myuser --slug mybrand --dry-run
  python scripts/migrate_legacy_tenant.py --user-id 2 --slug mybrand --copy-obs-data
"""

import argparse
import os
import shutil
import sqlite3
import sys
from datetime import datetime
from typing import Optional

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

import database
import tenant_core
import tenant_provisioning


def _backup_sqlite_file(src_path: str, backup_dir: str, prefix: str) -> str:
    os.makedirs(backup_dir, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    dst_path = os.path.join(backup_dir, f"{prefix}_{ts}.db")
    src_conn = sqlite3.connect(src_path)
    dst_conn = sqlite3.connect(dst_path)
    try:
        src_conn.backup(dst_conn)
    finally:
        dst_conn.close()
        src_conn.close()
    return dst_path


def _copy_legacy_obs_tables(source_obs_db: str, target_obs_db: str) -> dict:
    """기존 live_commerce.db의 상품/옵션/오버레이 설정/고객 데이터를 테넌트 obs.db로 안전하게 복사합니다."""
    src_conn = sqlite3.connect(source_obs_db)
    src_conn.row_factory = sqlite3.Row
    dst_conn = sqlite3.connect(target_obs_db)
    dst_conn.row_factory = sqlite3.Row
    counts = {}
    try:
        s_cur = src_conn.cursor()
        d_cur = dst_conn.cursor()
        for table in ("products", "product_options", "overlay_state", "customers"):
            s_cur.execute(f"SELECT * FROM {table}")
            rows = s_cur.fetchall()
            if not rows:
                counts[table] = 0
                continue
            cols = list(rows[0].keys())
            placeholders = ", ".join(["?"] * len(cols))
            col_list = ", ".join(cols)
            d_cur.executemany(
                f"INSERT OR IGNORE INTO {table} ({col_list}) VALUES ({placeholders})",
                [tuple(r[c] for c in cols) for r in rows],
            )
            counts[table] = len(rows)
        dst_conn.commit()
    finally:
        src_conn.close()
        dst_conn.close()
    return counts


def migrate_legacy_user(
    slug: str,
    user_id: Optional[int] = None,
    username: Optional[str] = None,
    source_obs_db: Optional[str] = None,
    base_dir: Optional[str] = None,
    copy_obs_data: bool = False,
    dry_run: bool = False,
) -> dict:
    root_dir = os.path.abspath(base_dir or PROJECT_ROOT)
    obs_src = os.path.abspath(source_obs_db or os.path.join(root_dir, database.DB_PATH))
    norm_slug = tenant_core.normalize_tenant_slug(slug)

    if not os.path.exists(obs_src):
        return {"ok": False, "message": f"원본 DB 파일을 찾을 수 없습니다: {obs_src}"}

    conn = database.get_connection(db_path=obs_src)
    try:
        cur = conn.cursor()
        if user_id is not None:
            cur.execute("SELECT * FROM studio_users WHERE id = ?", (int(user_id),))
        elif username:
            cur.execute("SELECT * FROM studio_users WHERE username = ?", (str(username).strip().lower(),))
        else:
            return {"ok": False, "message": "--user-id 또는 --username 중 하나를 지정해야 합니다."}

        user_row = cur.fetchone()
        if not user_row:
            return {"ok": False, "message": "대상 회원을 찾을 수 없습니다."}
        user_dict = dict(user_row)
        uid = int(user_dict["id"])

        ok_slug, slug_msg = tenant_core.validate_tenant_slug(norm_slug, db=conn, exclude_user_id=uid)
        if not ok_slug:
            return {"ok": False, "message": slug_msg}

        if dry_run:
            return {
                "ok": True,
                "dry_run": True,
                "user_id": uid,
                "username": user_dict["username"],
                "target_slug": norm_slug,
                "source_obs_db": obs_src,
                "copy_obs_data": copy_obs_data,
            }

        # 스냅샷 백업 선행
        snapshot_dir = os.path.join(root_dir, "data", "migrations", "snapshots")
        snapshot_path = _backup_sqlite_file(obs_src, snapshot_dir, f"legacy_obs_uid{uid}")

        # 대상 회원의 tenant_slug 설정
        cur.execute("UPDATE studio_users SET tenant_slug = ? WHERE id = ?", (norm_slug, uid))
        conn.commit()
    finally:
        conn.close()

    # 원자적 분양 프로비저닝 실행 (임시로 DB_PATH가 다를 경우를 고려해 기본/지정 DB 연결 지원)
    prov_conn = database.get_connection(db_path=obs_src)
    try:
        prov_res = tenant_provisioning.provision_tenant_for_user(
            user_id=uid,
            conn=prov_conn,
            base_dir=root_dir,
            actor_id="CLI_MIGRATE",
        )
        if prov_res.get("ok"):
            prov_conn.commit()
    finally:
        prov_conn.close()

    if not prov_res.get("ok"):
        return prov_res

    copied_counts = {}
    if copy_obs_data:
        target_obs_db = prov_res["tenant"]["obs_db_path"]
        copied_counts = _copy_legacy_obs_tables(obs_src, target_obs_db)

    return {
        "ok": True,
        "user_id": uid,
        "tenant_slug": norm_slug,
        "snapshot_path": snapshot_path,
        "tenant": prov_res["tenant"],
        "copied_counts": copied_counts,
    }


def main():
    parser = argparse.ArgumentParser(description="기존 단일 OBS 데이터를 분양 테넌트로 안전 이관")
    parser.add_argument("--user-id", type=int, default=None, help="대상 studio_users ID")
    parser.add_argument("--username", type=str, default=None, help="대상 studio_users username")
    parser.add_argument("--slug", type=str, required=True, help="부여할 회원식별자 (tenant_slug)")
    parser.add_argument("--source-obs-db", type=str, default=None, help="원본 live_commerce.db 경로")
    parser.add_argument("--copy-obs-data", action="store_true", help="기존 상품/옵션/오버레이/고객 데이터 복사")
    parser.add_argument("--dry-run", action="store_true", help="실제 변경 없이 사전 검증만 수행")
    args = parser.parse_args()

    res = migrate_legacy_user(
        slug=args.slug,
        user_id=args.user_id,
        username=args.username,
        source_obs_db=args.source_obs_db,
        copy_obs_data=args.copy_obs_data,
        dry_run=args.dry_run,
    )
    print(res)
    if not res.get("ok"):
        sys.exit(1)


if __name__ == "__main__":
    main()
