# -*- coding: utf-8 -*-
"""
본사 메인 쇼핑몰 ↔ 독립 분양몰 상품 소싱 · 실시간 공유 재고 · 발주/송장 역동기화 · 본사 입금 정산 코어 모듈
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
from datetime import datetime
from typing import Any, Callable, Optional

import mall_database
import mall_shipping

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
HQ_UPLOADS_DIR = os.path.join(BASE_DIR, "static", "uploads", "products")
PARENT_UPLOADS_DIR = os.path.abspath(os.path.join(BASE_DIR, "..", "static", "uploads", "products"))
TENANTS_UPLOADS_ROOT = os.path.abspath(os.path.join(BASE_DIR, "..", "static", "uploads", "tenants"))

VALID_SETTLEMENT_STATUSES = ("미입금", "입금요청", "입금확인", "정산취소")
_CANCEL_ORDER_STATUSES = ("주문취소", "환불완료")


def _now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def get_hq_db_path() -> str:
    """항상 mall_database.MALL_DB_PATH를 동적으로 참조해 테스트 monkeypatch와 호환됩니다."""
    return str(mall_database.MALL_DB_PATH)


def _tenant_uploads_dir(tenant_slug: str) -> str:
    slug = str(tenant_slug or "").strip().lower()
    if not slug:
        return ""
    d = os.path.join(TENANTS_UPLOADS_ROOT, slug, "products")
    os.makedirs(d, exist_ok=True)
    return d


def ensure_hq_sourcing_schema(conn: sqlite3.Connection) -> None:
    """hq_tenant_dispatches 테이블 및 인덱스, mall_products/mall_order_items 소싱 컬럼을 보장합니다."""
    cur = conn.cursor()
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS hq_tenant_dispatches (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            tenant_slug TEXT NOT NULL,
            tenant_brand_name TEXT DEFAULT '',
            tenant_order_id INTEGER NOT NULL,
            tenant_order_code TEXT NOT NULL,
            buyer_name TEXT NOT NULL,
            buyer_phone TEXT NOT NULL,
            zipcode TEXT DEFAULT '',
            address TEXT NOT NULL,
            address_detail TEXT DEFAULT '',
            delivery_memo TEXT DEFAULT '',
            items_json TEXT NOT NULL DEFAULT '[]',
            total_qty INTEGER NOT NULL DEFAULT 0,
            total_supply_amount INTEGER NOT NULL DEFAULT 0,
            total_seller_amount INTEGER NOT NULL DEFAULT 0,
            payment_status TEXT NOT NULL DEFAULT '입금대기',
            order_status TEXT NOT NULL DEFAULT '결제대기',
            carrier_code TEXT DEFAULT '',
            carrier_name TEXT DEFAULT '',
            tracking_number TEXT DEFAULT '',
            shipped_at TEXT DEFAULT '',
            stock_restored INTEGER NOT NULL DEFAULT 0,
            settlement_status TEXT NOT NULL DEFAULT '미입금',
            remit_amount INTEGER NOT NULL DEFAULT 0,
            remit_depositor TEXT DEFAULT '',
            remit_memo TEXT DEFAULT '',
            remit_reported_at TEXT DEFAULT '',
            remit_confirmed_at TEXT DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(tenant_slug, tenant_order_code)
        )
        """
    )
    cur.execute("CREATE INDEX IF NOT EXISTS idx_hq_disp_tenant ON hq_tenant_dispatches(tenant_slug)")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_hq_disp_settlement ON hq_tenant_dispatches(settlement_status)")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_hq_disp_order_status ON hq_tenant_dispatches(order_status)")
    for tbl, col_name, col_def in (
        ("mall_products", "seller_supply_price", "INTEGER NOT NULL DEFAULT 0"),
        ("mall_products", "source_hq_product_id", "INTEGER NOT NULL DEFAULT 0"),
        ("mall_products", "source_hq_product_num", "INTEGER NOT NULL DEFAULT 0"),
        ("mall_products", "source_hq_price", "INTEGER NOT NULL DEFAULT 0"),
        ("mall_products", "source_hq_cost_price", "INTEGER NOT NULL DEFAULT 0"),
        ("mall_order_items", "source_hq_product_id", "INTEGER NOT NULL DEFAULT 0"),
    ):
        try:
            cur.execute(f"SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (tbl,))
            if cur.fetchone():
                cur.execute(f"ALTER TABLE {tbl} ADD COLUMN {col_name} {col_def}")
        except sqlite3.OperationalError:
            pass


def _open_hq_conn(isolation_level: Optional[str] = "") -> sqlite3.Connection:
    hq_path = get_hq_db_path()
    os.makedirs(os.path.dirname(os.path.abspath(hq_path)), exist_ok=True)
    conn = sqlite3.connect(hq_path, timeout=10.0, isolation_level=isolation_level)
    conn.row_factory = sqlite3.Row
    ensure_hq_sourcing_schema(conn)
    return conn


def _bump_catalog_version_on_conn(conn: sqlite3.Connection, now_str: str) -> None:
    cur = conn.cursor()
    cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='mall_live_state'")
    if not cur.fetchone():
        return
    for key in ("state_version", "catalog_version"):
        cur.execute("SELECT value FROM mall_live_state WHERE key = ?", (key,))
        row = cur.fetchone()
        cur_v = 0
        if row and row["value"] is not None:
            try:
                cur_v = max(0, int(json.loads(row["value"])))
            except Exception:
                cur_v = 0
        cur.execute(
            """
            INSERT INTO mall_live_state (key, value, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
            """,
            (key, json.dumps(cur_v + 1), now_str),
        )


def _compute_supply_unit_price(hq_price: int, seller_supply_price: int) -> int:
    """셀러 배급가가 설정(>0)되어 있으면 해당 값을, 미입력(0)이면 본사 일반 판매가를 폴백으로 반환합니다."""
    s = max(0, int(seller_supply_price or 0))
    p = max(0, int(hq_price or 0))
    return s if s > 0 else p


def _parse_json_list(raw: Any) -> list:
    if isinstance(raw, list):
        return raw
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, list) else []
    except Exception:
        return []


def copy_hq_media_to_tenant(image_url: str, tenant_slug: str) -> str:
    """본사 상품 이미지가 로컬 업로드 경로일 경우 테넌트 업로드 폴더로 복제합니다."""
    raw = str(image_url or "").strip()
    slug = str(tenant_slug or "").strip().lower()
    if not raw or not slug:
        return raw
    if raw.startswith("http://") or raw.startswith("https://") or raw.startswith("/static/uploads/tenants/"):
        return raw
    if not raw.startswith("/static/uploads/products/"):
        return raw
    fname = os.path.basename(raw.split("?")[0])
    if not fname or fname in (".", ".."):
        return raw
    dest_dir = _tenant_uploads_dir(slug)
    dest_path = os.path.join(dest_dir, fname)
    if os.path.exists(dest_path) and os.path.getsize(dest_path) > 0:
        return f"/static/uploads/products/{fname}"
    for src_dir in (HQ_UPLOADS_DIR, PARENT_UPLOADS_DIR):
        src_path = os.path.join(src_dir, fname)
        if os.path.exists(src_path) and os.path.getsize(src_path) > 0:
            try:
                shutil.copy2(src_path, dest_path)
            except OSError:
                pass
            break
    return f"/static/uploads/products/{fname}"


def get_hq_bank_info() -> dict[str, str]:
    """본사 store_info에서 입금 계좌 및 브랜드 정보를 조회합니다."""
    fallback = {
        "brand_name": str(mall_database.DEFAULT_STORE_INFO.get("brand_name") or "골라방 LIVE"),
        "bank_name": str(mall_database.DEFAULT_STORE_INFO.get("bank_name") or ""),
        "bank_account": str(mall_database.DEFAULT_STORE_INFO.get("bank_account") or ""),
        "bank_holder": str(mall_database.DEFAULT_STORE_INFO.get("bank_holder") or ""),
    }
    hq_path = get_hq_db_path()
    if not os.path.exists(hq_path):
        return fallback
    conn = None
    try:
        conn = _open_hq_conn()
        cur = conn.cursor()
        cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='mall_live_state'")
        if not cur.fetchone():
            return fallback
        cur.execute("SELECT value FROM mall_live_state WHERE key = 'store_info'")
        row = cur.fetchone()
        if not row or not row["value"]:
            return fallback
        parsed = json.loads(row["value"])
        if isinstance(parsed, dict):
            return {
                "brand_name": str(parsed.get("brand_name") or fallback["brand_name"]),
                "bank_name": str(parsed.get("bank_name") or fallback["bank_name"]),
                "bank_account": str(parsed.get("bank_account") or fallback["bank_account"]),
                "bank_holder": str(parsed.get("bank_holder") or fallback["bank_holder"]),
            }
    except Exception:
        pass
    finally:
        if conn is not None:
            conn.close()
    return fallback


def _get_tenant_brand_name() -> str:
    try:
        info = mall_database.get_mall_store_info()
        return str(info.get("brand_name") or info.get("company_name") or "").strip()
    except Exception:
        return ""


def list_hq_catalog_for_tenant(
    tenant_slug: str,
    search: str = "",
    category: str = "ALL",
    only_unimported: bool = False,
    page: int = 1,
    per_page: int = 20,
) -> dict[str, Any]:
    """본사 공개 상품 목록 + 실시간 재고 + 현재 테넌트 기가져오기 여부를 페이지네이션 조회합니다."""
    slug = str(tenant_slug or "").strip().lower()
    clean_search = str(search or "").strip().lower()
    clean_cat = str(category or "ALL").strip().upper() or "ALL"
    try:
        eff_page = max(1, int(page or 1))
    except (TypeError, ValueError):
        eff_page = 1
    try:
        eff_per_page = max(1, min(100, int(per_page or 20)))
    except (TypeError, ValueError):
        eff_per_page = 20

    # 1) 현재 테넌트에서 이미 소싱한 본사 상품 ID 매핑 조회
    imported_map: dict[int, dict[str, Any]] = {}
    with mall_database.mall_db_lock:
        t_conn = mall_database.get_connection()
        try:
            t_cur = t_conn.cursor()
            t_cur.execute("PRAGMA table_info(mall_products)")
            t_cols = {str(r[1]) for r in t_cur.fetchall()}
            if "source_hq_product_id" in t_cols:
                t_cur.execute(
                    """
                    SELECT id, num, price, live_price, is_draft, source_hq_product_id
                    FROM mall_products
                    WHERE COALESCE(source_hq_product_id, 0) > 0
                    """
                )
                for r in t_cur.fetchall():
                    hq_id = int(r["source_hq_product_id"] or 0)
                    if hq_id > 0:
                        imported_map[hq_id] = {
                            "tenant_product_id": int(r["id"]),
                            "tenant_num": int(r["num"]),
                            "tenant_price": int(r["price"] or 0),
                            "tenant_live_price": int(r["live_price"] or r["price"] or 0),
                            "tenant_is_visible": not bool(int(r["is_draft"] or 0)),
                        }
        finally:
            t_conn.close()

    # 2) 본사 DB에서 공개 상품 필터링 후 해당 페이지 항목만 옵션 재고 조회
    hq_conn = _open_hq_conn()
    try:
        h_cur = hq_conn.cursor()
        categories: list[dict[str, Any]] = []
        cat_labels: dict[str, str] = {}
        h_cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='mall_categories'")
        if h_cur.fetchone():
            h_cur.execute("SELECT id, code, name, sort_order, is_active FROM mall_categories ORDER BY sort_order ASC, id ASC")
            for cr in h_cur.fetchall():
                c_dict = dict(cr)
                code = str(c_dict.get("code") or "").upper()
                cat_labels[code] = str(c_dict.get("name") or code)
                if c_dict.get("is_active", 1):
                    categories.append(c_dict)

        h_cur.execute("SELECT * FROM mall_products WHERE COALESCE(is_draft, 0) = 0 ORDER BY num ASC, id DESC")
        prows = h_cur.fetchall()
        matched_rows: list[tuple[Any, Optional[dict[str, Any]]]] = []
        for pr in prows:
            pid = int(pr["id"])
            p_cat = str(pr["category"] or "TOP").strip().upper()
            p_name = str(pr["name"] or "")
            p_num = int(pr["num"] or 0)
            p_specs = str(pr["specs"] or "")

            if clean_cat not in ("ALL", "") and p_cat != clean_cat:
                continue
            if clean_search:
                hay = f"{p_num} {p_name} {p_specs}".lower()
                if clean_search not in hay:
                    continue

            imp_info = imported_map.get(pid)
            if only_unimported and imp_info is not None:
                continue
            matched_rows.append((pr, imp_info))

        total_count = len(matched_rows)
        offset = (eff_page - 1) * eff_per_page
        page_rows = matched_rows[offset : offset + eff_per_page]

        items: list[dict[str, Any]] = []
        for pr, imp_info in page_rows:
            pid = int(pr["id"])
            keys = set(pr.keys())
            p_cat = str(pr["category"] or "TOP").strip().upper()
            p_name = str(pr["name"] or "")
            p_num = int(pr["num"] or 0)
            p_specs = str(pr["specs"] or "")
            already = imp_info is not None

            h_cur.execute(
                "SELECT color, size, stock FROM mall_product_options WHERE product_id = ? ORDER BY id ASC",
                (pid,),
            )
            opts = []
            total_stock = 0
            for orow in h_cur.fetchall():
                stk = max(0, int(orow["stock"] or 0))
                total_stock += stk
                opts.append({
                    "color": str(orow["color"] or "-").strip() or "-",
                    "size": str(orow["size"] or "-").strip() or "-",
                    "stock": stk,
                })

            hq_price = int(pr["price"] or 0)
            raw_seller_sup = max(0, int(pr["seller_supply_price"] or 0)) if "seller_supply_price" in keys and pr["seller_supply_price"] else 0
            eff_seller_supply = _compute_supply_unit_price(hq_price, raw_seller_sup)

            items.append({
                "hq_product_id": pid,
                "num": p_num,
                "name": p_name,
                "category": p_cat,
                "category_name": cat_labels.get(p_cat, p_cat),
                "seller_supply_price": eff_seller_supply,
                "hq_supply_price": eff_seller_supply,
                "image_url": str(pr["image_url"] or "").strip(),
                "detail_images_count": len(_parse_json_list(pr["detail_images"] if "detail_images" in keys else [])),
                "specs": p_specs,
                "options": opts,
                "total_stock": total_stock,
                "is_sold_out": total_stock <= 0,
                "already_imported": already,
                "tenant_product_id": imp_info["tenant_product_id"] if imp_info else None,
                "tenant_num": imp_info["tenant_num"] if imp_info else None,
                "tenant_price": imp_info["tenant_price"] if imp_info else None,
                "tenant_live_price": imp_info["tenant_live_price"] if imp_info else None,
                "tenant_is_visible": imp_info["tenant_is_visible"] if imp_info else False,
            })

        has_more = (offset + len(items)) < total_count
        return {
            "ok": True,
            "tenant_slug": slug,
            "products": items,
            "categories": categories,
            "total_count": total_count,
            "page": eff_page,
            "per_page": eff_per_page,
            "has_more": has_more,
            "next_page": (eff_page + 1) if has_more else None,
        }
    finally:
        hq_conn.close()


def import_hq_products_to_tenant(tenant_slug: str, items: list[dict[str, Any]]) -> dict[str, Any]:
    """선택한 본사 상품(들)을 셀러 지정 가격·카테고리로 현재 테넌트 mall.db에 소싱 등록합니다."""
    slug = str(tenant_slug or "").strip().lower()
    if not slug:
        return {"ok": False, "message": "분양몰(테넌트) 컨텍스트에서만 본사 상품을 가져올 수 있습니다."}
    if not isinstance(items, list) or not items:
        return {"ok": False, "message": "가져올 본사 상품을 1개 이상 선택해 주세요."}

    now_str = _now_str()
    imported: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []

    hq_conn = _open_hq_conn()
    try:
        h_cur = hq_conn.cursor()
        with mall_database.mall_db_lock:
            t_conn = mall_database.get_connection()
            try:
                ensure_hq_sourcing_schema(t_conn)
                t_cur = t_conn.cursor()
                t_cur.execute("SELECT UPPER(code) FROM mall_categories")
                tenant_cat_codes = {str(r[0]) for r in t_cur.fetchall()}

                for raw_item in items:
                    if not isinstance(raw_item, dict):
                        continue
                    hq_pid = mall_database.parse_strict_int64(raw_item.get("hq_product_id"), min_val=1)
                    if hq_pid is None:
                        skipped.append({"hq_product_id": raw_item.get("hq_product_id"), "reason": "유효하지 않은 본사 상품 ID"})
                        continue

                    t_cur.execute(
                        "SELECT id, num FROM mall_products WHERE source_hq_product_id = ? LIMIT 1",
                        (hq_pid,),
                    )
                    dup = t_cur.fetchone()
                    if dup:
                        skipped.append({
                            "hq_product_id": hq_pid,
                            "reason": f"이미 #{dup['num']}번으로 가져온 상품입니다.",
                        })
                        continue

                    h_cur.execute(
                        "SELECT * FROM mall_products WHERE id = ? AND COALESCE(is_draft, 0) = 0 LIMIT 1",
                        (hq_pid,),
                    )
                    hq_row = h_cur.fetchone()
                    if not hq_row:
                        skipped.append({"hq_product_id": hq_pid, "reason": "본사 상품이 존재하지 않거나 비공개 상태입니다."})
                        continue

                    keys = set(hq_row.keys())
                    hq_price = int(hq_row["price"] or 0)
                    raw_seller_sup = max(0, int(hq_row["seller_supply_price"] or 0)) if "seller_supply_price" in keys and hq_row["seller_supply_price"] else 0
                    eff_seller_supply = _compute_supply_unit_price(hq_price, raw_seller_sup)

                    raw_price = raw_item.get("price")
                    if raw_price in (None, ""):
                        skipped.append({"hq_product_id": hq_pid, "reason": "독립쇼핑몰 판매가를 입력해 주세요."})
                        continue
                    sell_price = mall_database.parse_strict_int64(raw_price, min_val=1)
                    if sell_price is None:
                        skipped.append({"hq_product_id": hq_pid, "reason": "유효한 독립쇼핑몰 판매가(1원 이상)를 입력해 주세요."})
                        continue

                    raw_live = raw_item.get("live_price")
                    if raw_live in (None, ""):
                        skipped.append({"hq_product_id": hq_pid, "reason": "독립쇼핑몰 라이브 특가를 입력해 주세요."})
                        continue
                    live_price = mall_database.parse_strict_int64(raw_live, min_val=1)
                    if live_price is None:
                        skipped.append({"hq_product_id": hq_pid, "reason": "유효한 독립쇼핑몰 라이브 특가(1원 이상)를 입력해 주세요."})
                        continue

                    raw_cons = raw_item.get("consumer_price")
                    if raw_cons in (None, "", 0, "0"):
                        cons_price = max(sell_price, live_price)
                    else:
                        parsed_cons = mall_database.parse_strict_int64(raw_cons, min_val=0)
                        cons_price = max(sell_price, parsed_cons if parsed_cons is not None else max(sell_price, live_price))

                    raw_cat = str(raw_item.get("category") or "").strip().upper()
                    hq_cat = str(hq_row["category"] or "TOP").strip().upper()
                    if raw_cat:
                        category = raw_cat
                    elif hq_cat in tenant_cat_codes:
                        category = hq_cat
                    else:
                        category = next(iter(sorted(tenant_cat_codes)), "TOP")

                    is_visible = bool(raw_item.get("is_visible", True))
                    is_draft = 0 if is_visible else 1

                    # 이미지 테넌트 업로드 폴더로 복제
                    main_img = copy_hq_media_to_tenant(str(hq_row["image_url"] or ""), slug)
                    raw_details = _parse_json_list(hq_row["detail_images"] if "detail_images" in keys else [])
                    copied_details = [copy_hq_media_to_tenant(str(u or ""), slug) for u in raw_details if str(u or "").strip()]

                    t_cur.execute("SELECT COALESCE(MAX(num), 0) + 1 FROM mall_products")
                    next_num = int((t_cur.fetchone() or [1])[0] or 1)

                    t_cur.execute(
                        """
                        INSERT INTO mall_products (
                            obs_product_id, source_hq_product_id, source_hq_product_num,
                            source_hq_price, source_hq_cost_price,
                            num, name, category, price, live_price, consumer_price, cost_price,
                            image_url, specs, detail_content, detail_images,
                            shipping_info, exchange_return_info, non_returnable_info, as_info,
                            is_featured, is_draft, updated_at, created_at
                        ) VALUES (0, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?)
                        """,
                        (
                            hq_pid,
                            int(hq_row["num"] or 0),
                            hq_price,
                            eff_seller_supply,
                            next_num,
                            str(hq_row["name"] or ""),
                            category,
                            sell_price,
                            live_price,
                            cons_price,
                            eff_seller_supply,
                            main_img,
                            str(hq_row["specs"] or ""),
                            str(hq_row["detail_content"] or "") if "detail_content" in keys else "",
                            json.dumps(copied_details, ensure_ascii=False),
                            str(hq_row["shipping_info"] or "") if "shipping_info" in keys else "",
                            str(hq_row["exchange_return_info"] or "") if "exchange_return_info" in keys else "",
                            str(hq_row["non_returnable_info"] or "") if "non_returnable_info" in keys else "",
                            str(hq_row["as_info"] or "") if "as_info" in keys else "",
                            is_draft,
                            now_str,
                            now_str,
                        ),
                    )
                    new_pid = int(t_cur.lastrowid)

                    h_cur.execute(
                        "SELECT color, size, stock FROM mall_product_options WHERE product_id = ? ORDER BY id ASC",
                        (hq_pid,),
                    )
                    hq_opts = h_cur.fetchall()
                    if hq_opts:
                        for o in hq_opts:
                            t_cur.execute(
                                """
                                INSERT OR REPLACE INTO mall_product_options (product_id, color, size, stock)
                                VALUES (?, ?, ?, ?)
                                """,
                                (
                                    new_pid,
                                    str(o["color"] or "-").strip() or "-",
                                    str(o["size"] or "-").strip() or "-",
                                    max(0, int(o["stock"] or 0)),
                                ),
                            )
                    else:
                        t_cur.execute(
                            "INSERT OR REPLACE INTO mall_product_options (product_id, color, size, stock) VALUES (?, '기본', 'FREE', 0)",
                            (new_pid,),
                        )

                    imported.append({"id": new_pid, "num": next_num, "hq_product_id": hq_pid, "is_visible": is_visible})

                t_conn.commit()
            except Exception:
                t_conn.rollback()
                raise
            finally:
                t_conn.close()

        if imported:
            mall_database.bump_state_version(bump_catalog=True)
        hydrated_imported = []
        for entry in imported:
            prod = mall_database.get_mall_product_by_num(entry["num"], include_drafts=True)
            if prod:
                hydrated_imported.append(prod)

        if not imported:
            first_reason = skipped[0]["reason"] if skipped else "가져올 수 있는 본사 상품이 없습니다."
            return {"ok": False, "message": first_reason, "imported": [], "skipped": skipped}

        return {"ok": True, "imported": hydrated_imported, "skipped": skipped}
    finally:
        hq_conn.close()


def hydrate_tenant_sourced_products(
    products: list[dict[str, Any]],
    tenant_slug: str = "",
) -> list[dict[str, Any]]:
    """
    테넌트 상품 목록에서 source_hq_product_id > 0 인 상품의
    이름·이미지·상세·옵션·실시간 재고·본사 가격/원가를 본사 DB 최신값으로 덮어씁니다.
    셀러가 관리하는 num, category, price, live_price, consumer_price, is_draft는 유지합니다.
    """
    if not products:
        return products
    slug = str(tenant_slug or mall_database.get_mall_tenant_slug_context() or "").strip().lower()
    if not slug:
        return products

    hq_ids = sorted({
        int(p.get("source_hq_product_id") or 0)
        for p in products
        if isinstance(p, dict) and int(p.get("source_hq_product_id") or 0) > 0
    })
    if not hq_ids:
        return products

    hq_path = get_hq_db_path()
    if not os.path.exists(hq_path):
        for p in products:
            if isinstance(p, dict) and int(p.get("source_hq_product_id") or 0) > 0:
                p["is_hq_sourced"] = True
                p["is_hq_discontinued"] = True
                p["options"] = []
                p["colors"] = []
                p["sizes"] = []
                p["total_stock"] = 0
                p["is_sold_out"] = True
        return products

    hq_map: dict[int, dict[str, Any]] = {}
    hq_conn = None
    try:
        hq_conn = sqlite3.connect(hq_path, timeout=5.0)
        hq_conn.row_factory = sqlite3.Row
        cur = hq_conn.cursor()
        placeholders = ", ".join("?" for _ in hq_ids)
        cur.execute(f"SELECT * FROM mall_products WHERE id IN ({placeholders})", hq_ids)
        for r in cur.fetchall():
            pid = int(r["id"])
            keys = set(r.keys())
            is_active = int(r["is_draft"] or 0) == 0 if "is_draft" in keys else True
            cur.execute(
                "SELECT color, size, stock FROM mall_product_options WHERE product_id = ? ORDER BY id ASC",
                (pid,),
            )
            opts = []
            colors = []
            sizes = []
            total_stock = 0
            for orow in cur.fetchall():
                c = str(orow["color"] or "-").strip() or "-"
                s = str(orow["size"] or "-").strip() or "-"
                stk = max(0, int(orow["stock"] or 0))
                opts.append({"color": c, "size": s, "stock": stk})
                total_stock += stk
                if c not in colors:
                    colors.append(c)
                if s not in sizes:
                    sizes.append(s)
            hq_price = int(r["price"] or 0)
            hq_live = int(r["live_price"] or 0) if "live_price" in keys and r["live_price"] else hq_price
            if hq_live <= 0:
                hq_live = hq_price
            raw_seller_sup = max(0, int(r["seller_supply_price"] or 0)) if "seller_supply_price" in keys and r["seller_supply_price"] else 0
            eff_seller_supply = _compute_supply_unit_price(hq_price, raw_seller_sup)
            hq_map[pid] = {
                "is_active": is_active,
                "num": int(r["num"] or 0),
                "name": str(r["name"] or ""),
                "image_url": str(r["image_url"] or "").strip(),
                "specs": str(r["specs"] or ""),
                "detail_content": str(r["detail_content"] or "") if "detail_content" in keys and r["detail_content"] is not None else "",
                "detail_images": _parse_json_list(r["detail_images"] if "detail_images" in keys else []),
                "shipping_info": str(r["shipping_info"] or "") if "shipping_info" in keys and r["shipping_info"] is not None else "",
                "exchange_return_info": str(r["exchange_return_info"] or "") if "exchange_return_info" in keys and r["exchange_return_info"] is not None else "",
                "non_returnable_info": str(r["non_returnable_info"] or "") if "non_returnable_info" in keys and r["non_returnable_info"] is not None else "",
                "as_info": str(r["as_info"] or "") if "as_info" in keys and r["as_info"] is not None else "",
                "hq_price": hq_price,
                "hq_live_price": hq_live,
                "seller_supply_price": eff_seller_supply,
                "hq_supply_price": eff_seller_supply,
                "options": opts,
                "colors": colors,
                "sizes": sizes,
                "total_stock": total_stock,
            }
    except Exception:
        return products
    finally:
        if hq_conn is not None:
            hq_conn.close()

    for p in products:
        if not isinstance(p, dict):
            continue
        hq_pid = int(p.get("source_hq_product_id") or 0)
        if hq_pid <= 0:
            continue
        p["is_hq_sourced"] = True
        hq_info = hq_map.get(hq_pid)
        if not hq_info or not hq_info["is_active"]:
            p["is_hq_discontinued"] = True
            p["options"] = []
            p["colors"] = []
            p["sizes"] = []
            p["total_stock"] = 0
            p["is_sold_out"] = True
            continue

        p["is_hq_discontinued"] = False
        p["source_hq_product_num"] = hq_info["num"]
        p["source_hq_price"] = hq_info["hq_price"]
        p["source_hq_live_price"] = hq_info["hq_live_price"]
        p["source_hq_cost_price"] = hq_info["seller_supply_price"]
        p["seller_supply_price"] = hq_info["seller_supply_price"]
        p["hq_supply_price"] = hq_info["hq_supply_price"]
        p["cost_price"] = hq_info["hq_supply_price"]
        p["name"] = hq_info["name"]
        p["specs"] = hq_info["specs"]
        p["detail_content"] = hq_info["detail_content"]
        p["shipping_info"] = hq_info["shipping_info"]
        p["exchange_return_info"] = hq_info["exchange_return_info"]
        p["non_returnable_info"] = hq_info["non_returnable_info"]
        p["as_info"] = hq_info["as_info"]
        p["image_url"] = copy_hq_media_to_tenant(hq_info["image_url"], slug)
        p["detail_images"] = [copy_hq_media_to_tenant(str(u or ""), slug) for u in hq_info["detail_images"] if str(u or "").strip()]
        p["options"] = hq_info["options"]
        p["colors"] = hq_info["colors"]
        p["sizes"] = hq_info["sizes"]
        p["total_stock"] = hq_info["total_stock"]
        p["is_sold_out"] = hq_info["total_stock"] <= 0

        # 셀러 가격 기준 할인율 재계산
        sell_p = int(p.get("price") or 0)
        live_p = int(p.get("live_price") or sell_p)
        if live_p <= 0:
            live_p = sell_p
        cons_p = max(sell_p, int(p.get("consumer_price") or sell_p))
        p["consumer_price"] = cons_p
        p["discount_rate"] = round((cons_p - sell_p) / cons_p * 100) if cons_p > sell_p and cons_p > 0 else 0
        p["live_discount_rate"] = round((cons_p - live_p) / cons_p * 100) if cons_p > live_p and cons_p > 0 else p["discount_rate"]

    return products


def reserve_hq_stock_for_tenant_order(hq_items: list[dict[str, Any]]) -> dict[str, Any]:
    """
    BEGIN IMMEDIATE 트랜잭션으로 본사 mall_product_options 재고를 원자적으로 검사·차감합니다.
    """
    if not hq_items:
        return {"ok": True, "reserved_items": []}
    now_str = _now_str()
    reserved: list[dict[str, Any]] = []
    with mall_database.mall_db_lock:
        hq_conn = _open_hq_conn(isolation_level=None)
        try:
            cur = hq_conn.cursor()
            cur.execute("BEGIN IMMEDIATE")
            for it in hq_items:
                hq_pid = int(it.get("source_hq_product_id") or 0)
                color = str(it.get("color") or "-").strip() or "-"
                size = str(it.get("size") or "-").strip() or "-"
                qty = max(1, int(it.get("quantity") or 1))
                p_name = str(it.get("product_name") or f"상품 #{hq_pid}")

                cur.execute("SELECT * FROM mall_products WHERE id = ? LIMIT 1", (hq_pid,))
                hq_row = cur.fetchone()
                if not hq_row or int(hq_row["is_draft"] or 0) != 0:
                    cur.execute("ROLLBACK")
                    return {
                        "ok": False,
                        "code": "HQ_DISCONTINUED",
                        "http_status": 400,
                        "message": f"[{p_name}] 본사 판매가 중지되었거나 품절된 상품입니다.",
                    }

                cur.execute(
                    "SELECT id, color, size, stock FROM mall_product_options WHERE product_id = ? AND color = ? AND size = ? LIMIT 1",
                    (hq_pid, color, size),
                )
                opt_row = cur.fetchone()
                if not opt_row and color in ("-", "") and size in ("-", ""):
                    cur.execute(
                        "SELECT id, color, size, stock FROM mall_product_options WHERE product_id = ? ORDER BY id ASC",
                        (hq_pid,),
                    )
                    all_opts = cur.fetchall()
                    if len(all_opts) == 1:
                        opt_row = all_opts[0]
                        color = str(opt_row["color"] or "-").strip() or "-"
                        size = str(opt_row["size"] or "-").strip() or "-"

                if not opt_row:
                    cur.execute("ROLLBACK")
                    return {
                        "ok": False,
                        "code": "OUT_OF_STOCK",
                        "http_status": 400,
                        "message": f"[{p_name} ({color}/{size})] 본사에 유효한 상품 옵션이 없습니다.",
                    }

                cur_stk = max(0, int(opt_row["stock"] or 0))
                if cur_stk < qty:
                    cur.execute("ROLLBACK")
                    return {
                        "ok": False,
                        "code": "OUT_OF_STOCK" if cur_stk <= 0 else "INSUFFICIENT_STOCK",
                        "http_status": 400,
                        "message": f"[{p_name} ({color}/{size})] 본사 재고가 부족합니다. (잔여: {cur_stk}개)",
                    }

                new_stk = cur_stk - qty
                cur.execute(
                    "UPDATE mall_product_options SET stock = ? WHERE id = ?",
                    (new_stk, int(opt_row["id"])),
                )

                h_keys = set(hq_row.keys())
                hq_price = int(hq_row["price"] or 0)
                raw_seller_sup = max(0, int(hq_row["seller_supply_price"] or 0)) if "seller_supply_price" in h_keys and hq_row["seller_supply_price"] else 0
                hq_cost = max(0, int(hq_row["cost_price"] or 0)) if "cost_price" in h_keys and hq_row["cost_price"] else 0
                supply_unit = _compute_supply_unit_price(hq_price, raw_seller_sup)
                seller_unit = max(0, int(it.get("seller_unit_price") or 0))

                reserved.append({
                    "hq_product_id": hq_pid,
                    "hq_product_num": int(hq_row["num"] or 0),
                    "tenant_product_num": int(it.get("product_num") or 0),
                    "hq_option_id": int(opt_row["id"]),
                    "product_name": str(hq_row["name"] or p_name),
                    "image_url": str(hq_row["image_url"] or ""),
                    "color": color,
                    "size": size,
                    "quantity": qty,
                    "remaining_stock": new_stk,
                    "hq_price": hq_price,
                    "hq_cost_price": hq_cost,
                    "hq_supply_unit_price": supply_unit,
                    "hq_supply_line_total": supply_unit * qty,
                    "seller_unit_price": seller_unit,
                    "seller_line_total": seller_unit * qty,
                })

            _bump_catalog_version_on_conn(hq_conn, now_str)
            cur.execute("COMMIT")
            return {"ok": True, "reserved_items": reserved}
        except Exception as exc:
            try:
                hq_conn.execute("ROLLBACK")
            except Exception:
                pass
            return {"ok": False, "http_status": 500, "message": f"본사 재고 차감 오류: {exc}"}
        finally:
            hq_conn.close()


def restore_hq_stock_for_items(items: list[dict[str, Any]]) -> int:
    """테넌트 주문 커밋 실패 시 보상 롤백용으로 본사 옵션 재고를 즉시 복구합니다."""
    if not items:
        return 0
    now_str = _now_str()
    restored = 0
    with mall_database.mall_db_lock:
        hq_conn = _open_hq_conn(isolation_level=None)
        try:
            cur = hq_conn.cursor()
            cur.execute("BEGIN IMMEDIATE")
            for it in items:
                hq_pid = int(it.get("hq_product_id") or it.get("source_hq_product_id") or 0)
                if hq_pid <= 0:
                    continue
                qty = max(1, int(it.get("quantity") or 1))
                opt_id = int(it.get("hq_option_id") or 0)
                if opt_id > 0:
                    cur.execute("UPDATE mall_product_options SET stock = stock + ? WHERE id = ?", (qty, opt_id))
                    restored += cur.rowcount
                else:
                    color = str(it.get("color") or "-").strip() or "-"
                    size = str(it.get("size") or "-").strip() or "-"
                    cur.execute(
                        "UPDATE mall_product_options SET stock = stock + ? WHERE product_id = ? AND color = ? AND size = ?",
                        (qty, hq_pid, color, size),
                    )
                    restored += cur.rowcount
            if restored > 0:
                _bump_catalog_version_on_conn(hq_conn, now_str)
            cur.execute("COMMIT")
            return restored
        except Exception:
            try:
                hq_conn.execute("ROLLBACK")
            except Exception:
                pass
            return restored
        finally:
            hq_conn.close()


def upsert_hq_dispatch_from_tenant_order(
    tenant_slug: str,
    tenant_brand_name: str,
    order_dict: dict[str, Any],
    reserved_hq_items: list[dict[str, Any]],
) -> Optional[dict[str, Any]]:
    """분양몰 본사 소싱 상품 주문을 본사 DB hq_tenant_dispatches에 자동 등록합니다."""
    slug = str(tenant_slug or "").strip().lower()
    if not slug or not reserved_hq_items:
        return None
    now_str = _now_str()
    order_code = str(order_dict.get("order_code") or "").strip()
    if not order_code:
        return None
    total_qty = sum(max(1, int(it.get("quantity") or 1)) for it in reserved_hq_items)
    total_supply = sum(max(0, int(it.get("hq_supply_line_total") or 0)) for it in reserved_hq_items)
    total_seller = sum(max(0, int(it.get("seller_line_total") or 0)) for it in reserved_hq_items)
    brand = str(tenant_brand_name or slug).strip() or slug

    with mall_database.mall_db_lock:
        hq_conn = _open_hq_conn()
        try:
            cur = hq_conn.cursor()
            cur.execute(
                """
                INSERT INTO hq_tenant_dispatches (
                    tenant_slug, tenant_brand_name, tenant_order_id, tenant_order_code,
                    buyer_name, buyer_phone, zipcode, address, address_detail, delivery_memo,
                    items_json, total_qty, total_supply_amount, total_seller_amount,
                    payment_status, order_status, settlement_status, remit_amount,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '미입금', ?, ?, ?)
                ON CONFLICT(tenant_slug, tenant_order_code) DO UPDATE SET
                    items_json = excluded.items_json,
                    total_qty = excluded.total_qty,
                    total_supply_amount = excluded.total_supply_amount,
                    total_seller_amount = excluded.total_seller_amount,
                    payment_status = excluded.payment_status,
                    order_status = excluded.order_status,
                    updated_at = excluded.updated_at
                """,
                (
                    slug,
                    brand,
                    int(order_dict.get("order_id") or order_dict.get("id") or 0),
                    order_code,
                    str(order_dict.get("buyer_name") or ""),
                    str(order_dict.get("buyer_phone") or ""),
                    str(order_dict.get("zipcode") or ""),
                    str(order_dict.get("address") or ""),
                    str(order_dict.get("address_detail") or ""),
                    str(order_dict.get("delivery_memo") or ""),
                    json.dumps(reserved_hq_items, ensure_ascii=False),
                    total_qty,
                    total_supply,
                    total_seller,
                    str(order_dict.get("payment_status") or "입금대기"),
                    str(order_dict.get("order_status") or "결제대기"),
                    total_supply,
                    str(order_dict.get("created_at") or now_str),
                    now_str,
                ),
            )
            hq_conn.commit()
            cur.execute(
                "SELECT * FROM hq_tenant_dispatches WHERE tenant_slug = ? AND tenant_order_code = ? LIMIT 1",
                (slug, order_code),
            )
            row = cur.fetchone()
            return _format_dispatch_row(row) if row else None
        finally:
            hq_conn.close()


def restore_hq_stock_for_tenant_order(
    tenant_slug: str,
    order_code: str,
    hq_items: list[dict[str, Any]],
    next_order_status: str = "주문취소",
) -> int:
    """
    테넌트 주문 취소/환불 시 본사 재고를 1회 원자적으로 복구하고 정산 상태를 '정산취소'로 전환합니다.
    """
    slug = str(tenant_slug or "").strip().lower()
    clean_code = str(order_code or "").strip()
    if not slug or not clean_code or not hq_items:
        return 0
    now_str = _now_str()
    restored = 0
    with mall_database.mall_db_lock:
        hq_conn = _open_hq_conn(isolation_level=None)
        try:
            cur = hq_conn.cursor()
            cur.execute("BEGIN IMMEDIATE")
            cur.execute(
                "SELECT id, stock_restored FROM hq_tenant_dispatches WHERE tenant_slug = ? AND tenant_order_code = ? LIMIT 1",
                (slug, clean_code),
            )
            disp_row = cur.fetchone()
            if disp_row and int(disp_row["stock_restored"] or 0) == 1:
                cur.execute("COMMIT")
                return 0

            for it in hq_items:
                hq_pid = int(it.get("source_hq_product_id") or it.get("hq_product_id") or 0)
                if hq_pid <= 0:
                    continue
                qty = max(1, int(it.get("quantity") or 1))
                color = str(it.get("color") or "-").strip() or "-"
                size = str(it.get("size") or "-").strip() or "-"
                cur.execute(
                    "UPDATE mall_product_options SET stock = stock + ? WHERE product_id = ? AND color = ? AND size = ?",
                    (qty, hq_pid, color, size),
                )
                if cur.rowcount == 0:
                    cur.execute(
                        "SELECT id FROM mall_product_options WHERE product_id = ? ORDER BY id ASC LIMIT 1",
                        (hq_pid,),
                    )
                    first_opt = cur.fetchone()
                    if first_opt:
                        cur.execute(
                            "UPDATE mall_product_options SET stock = stock + ? WHERE id = ?",
                            (qty, int(first_opt["id"])),
                        )
                restored += cur.rowcount

            if disp_row:
                cur.execute(
                    """
                    UPDATE hq_tenant_dispatches
                    SET stock_restored = 1,
                        settlement_status = '정산취소',
                        order_status = ?,
                        payment_status = CASE WHEN ? = '환불완료' THEN '환불완료' ELSE payment_status END,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (next_order_status, next_order_status, now_str, int(disp_row["id"])),
                )
            if restored > 0:
                _bump_catalog_version_on_conn(hq_conn, now_str)
            cur.execute("COMMIT")
            return restored
        except Exception:
            try:
                hq_conn.execute("ROLLBACK")
            except Exception:
                pass
            return restored
        finally:
            hq_conn.close()


def sync_hq_dispatch_status_from_tenant(
    tenant_slug: str,
    order_code: str,
    payment_status: str,
    order_status: str,
) -> bool:
    slug = str(tenant_slug or "").strip().lower()
    clean_code = str(order_code or "").strip()
    if not slug or not clean_code:
        return False
    now_str = _now_str()
    with mall_database.mall_db_lock:
        hq_conn = _open_hq_conn()
        try:
            cur = hq_conn.cursor()
            if order_status in _CANCEL_ORDER_STATUSES:
                cur.execute(
                    """
                    UPDATE hq_tenant_dispatches
                    SET payment_status = ?, order_status = ?, settlement_status = '정산취소', updated_at = ?
                    WHERE tenant_slug = ? AND tenant_order_code = ?
                    """,
                    (str(payment_status or ""), str(order_status or ""), now_str, slug, clean_code),
                )
            else:
                cur.execute(
                    """
                    UPDATE hq_tenant_dispatches
                    SET payment_status = ?, order_status = ?, updated_at = ?
                    WHERE tenant_slug = ? AND tenant_order_code = ?
                    """,
                    (str(payment_status or ""), str(order_status or ""), now_str, slug, clean_code),
                )
            hq_conn.commit()
            return cur.rowcount > 0
        finally:
            hq_conn.close()


def _format_dispatch_row(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    items = _parse_json_list(d.get("items_json"))
    d["items"] = items
    d["stock_restored"] = bool(int(d.get("stock_restored") or 0))
    d["total_qty"] = int(d.get("total_qty") or 0)
    d["total_supply_amount"] = int(d.get("total_supply_amount") or 0)
    d["total_seller_amount"] = int(d.get("total_seller_amount") or 0)
    d["remit_amount"] = int(d.get("remit_amount") or d["total_supply_amount"] or 0)
    d["margin_amount"] = d["total_seller_amount"] - d["total_supply_amount"]
    d["tracking_url"] = mall_shipping.get_carrier_tracking_url(
        str(d.get("carrier_code") or ""),
        str(d.get("tracking_number") or ""),
    )
    return d


def list_tenant_settlements(
    tenant_slug: str,
    settlement_status: str = "ALL",
    search: str = "",
) -> dict[str, Any]:
    """분양몰 셀러용 본사 입금 정산 내역 및 KPI 요약을 반환합니다."""
    slug = str(tenant_slug or "").strip().lower()
    st_filter = str(settlement_status or "ALL").strip()
    q = str(search or "").strip().lower()

    hq_bank = get_hq_bank_info()
    hq_conn = _open_hq_conn()
    try:
        cur = hq_conn.cursor()
        cur.execute(
            "SELECT * FROM hq_tenant_dispatches WHERE tenant_slug = ? ORDER BY id DESC",
            (slug,),
        )
        all_rows = [_format_dispatch_row(r) for r in cur.fetchall()]
    finally:
        hq_conn.close()

    unpaid_amount = 0
    unpaid_count = 0
    reported_amount = 0
    reported_count = 0
    confirmed_amount = 0
    confirmed_count = 0
    total_seller_active = 0
    total_supply_active = 0

    filtered = []
    for d in all_rows:
        sst = str(d.get("settlement_status") or "미입금")
        sup = int(d.get("total_supply_amount") or 0)
        sel = int(d.get("total_seller_amount") or 0)
        if sst == "미입금":
            unpaid_amount += sup
            unpaid_count += 1
            total_supply_active += sup
            total_seller_active += sel
        elif sst == "입금요청":
            reported_amount += sup
            reported_count += 1
            total_supply_active += sup
            total_seller_active += sel
        elif sst == "입금확인":
            confirmed_amount += int(d.get("remit_amount") or sup)
            confirmed_count += 1
            total_supply_active += sup
            total_seller_active += sel

        if st_filter not in ("ALL", "") and sst != st_filter:
            continue
        if q:
            item_names = " ".join(str(it.get("product_name") or "") for it in d.get("items") or [])
            hay = f"{d.get('tenant_order_code')} {d.get('buyer_name')} {d.get('remit_depositor')} {item_names}".lower()
            if q not in hay:
                continue
        filtered.append(d)

    return {
        "ok": True,
        "tenant_slug": slug,
        "hq_bank": hq_bank,
        "summary": {
            "unpaid_amount": unpaid_amount,
            "unpaid_count": unpaid_count,
            "reported_amount": reported_amount,
            "reported_count": reported_count,
            "confirmed_amount": confirmed_amount,
            "confirmed_count": confirmed_count,
            "payable_total": unpaid_amount + reported_amount,
            "total_supply_active": total_supply_active,
            "total_seller_active": total_seller_active,
            "total_margin_active": total_seller_active - total_supply_active,
        },
        "dispatches": filtered,
    }


def report_tenant_settlement(
    tenant_slug: str,
    dispatch_ids: list[int],
    depositor_name: str = "",
    remit_amount: Optional[int] = None,
    memo: str = "",
) -> dict[str, Any]:
    """셀러가 본사에 입금 완료(입금요청) 표시를 기록합니다."""
    slug = str(tenant_slug or "").strip().lower()
    if not slug:
        return {"ok": False, "http_status": 400, "message": "분양몰 컨텍스트가 필요합니다."}
    clean_ids = sorted({int(x) for x in (dispatch_ids or []) if mall_database.parse_strict_int64(x, min_val=1)})
    if not clean_ids:
        return {"ok": False, "http_status": 400, "message": "입금 표시할 정산 건을 1건 이상 선택해 주세요."}
    clean_depositor = str(depositor_name or "").strip()[:60]
    if not clean_depositor:
        return {"ok": False, "http_status": 400, "message": "입금자명을 입력해 주세요."}
    clean_memo = str(memo or "").strip()[:300]
    now_str = _now_str()

    updated = []
    with mall_database.mall_db_lock:
        hq_conn = _open_hq_conn()
        try:
            cur = hq_conn.cursor()
            placeholders = ", ".join("?" for _ in clean_ids)
            cur.execute(
                f"SELECT * FROM hq_tenant_dispatches WHERE id IN ({placeholders}) AND tenant_slug = ?",
                [*clean_ids, slug],
            )
            rows = cur.fetchall()
            if len(rows) != len(clean_ids):
                return {"ok": False, "http_status": 404, "message": "해당 분양몰의 정산 건을 찾을 수 없습니다."}
            for r in rows:
                if str(r["settlement_status"] or "") not in ("미입금", "입금요청"):
                    return {
                        "ok": False,
                        "http_status": 400,
                        "message": f"[{r['tenant_order_code']}] 이미 [{r['settlement_status']}] 처리된 건입니다.",
                    }
            for r in rows:
                did = int(r["id"])
                sup_amt = int(r["total_supply_amount"] or 0)
                eff_amt = sup_amt
                if len(rows) == 1 and remit_amount is not None:
                    parsed_amt = mall_database.parse_strict_int64(remit_amount, min_val=0)
                    if parsed_amt is None:
                        return {"ok": False, "http_status": 400, "message": "입금액은 0 이상의 정수여야 합니다."}
                    eff_amt = parsed_amt
                cur.execute(
                    """
                    UPDATE hq_tenant_dispatches
                    SET settlement_status = '입금요청',
                        remit_depositor = ?,
                        remit_amount = ?,
                        remit_memo = ?,
                        remit_reported_at = ?,
                        updated_at = ?
                    WHERE id = ? AND tenant_slug = ?
                    """,
                    (clean_depositor, eff_amt, clean_memo, now_str, now_str, did, slug),
                )
            hq_conn.commit()
            cur.execute(
                f"SELECT * FROM hq_tenant_dispatches WHERE id IN ({placeholders}) AND tenant_slug = ?",
                [*clean_ids, slug],
            )
            updated = [_format_dispatch_row(r) for r in cur.fetchall()]
            return {"ok": True, "updated": updated}
        finally:
            hq_conn.close()


def cancel_tenant_settlement_report(tenant_slug: str, dispatch_id: int) -> dict[str, Any]:
    """본사 입금 확인 전, 셀러가 '입금요청' 표시를 '미입금'으로 되돌립니다."""
    slug = str(tenant_slug or "").strip().lower()
    did = mall_database.parse_strict_int64(dispatch_id, min_val=1)
    if not slug or did is None:
        return {"ok": False, "http_status": 400, "message": "유효하지 않은 정산 건 ID입니다."}
    now_str = _now_str()
    with mall_database.mall_db_lock:
        hq_conn = _open_hq_conn()
        try:
            cur = hq_conn.cursor()
            cur.execute(
                "SELECT * FROM hq_tenant_dispatches WHERE id = ? AND tenant_slug = ? LIMIT 1",
                (did, slug),
            )
            row = cur.fetchone()
            if not row:
                return {"ok": False, "http_status": 404, "message": "정산 건을 찾을 수 없습니다."}
            if str(row["settlement_status"] or "") != "입금요청":
                return {"ok": False, "http_status": 400, "message": "입금요청(확인 대기) 상태의 건만 취소할 수 있습니다."}
            cur.execute(
                """
                UPDATE hq_tenant_dispatches
                SET settlement_status = '미입금',
                    remit_reported_at = '',
                    updated_at = ?
                WHERE id = ? AND tenant_slug = ?
                """,
                (now_str, did, slug),
            )
            hq_conn.commit()
            cur.execute("SELECT * FROM hq_tenant_dispatches WHERE id = ? LIMIT 1", (did,))
            updated = cur.fetchone()
            return {"ok": True, "dispatch": _format_dispatch_row(updated) if updated else None}
        finally:
            hq_conn.close()


def list_hq_dispatches(
    tenant_slug: str = "ALL",
    settlement_status: str = "ALL",
    order_status: str = "ALL",
    search: str = "",
) -> dict[str, Any]:
    """본사 관리자용 전체 분양몰 발주·정산 목록, 입금 받을 총액 KPI, 셀러별 미수금 요약을 반환합니다."""
    t_filter = str(tenant_slug or "ALL").strip().lower()
    st_filter = str(settlement_status or "ALL").strip()
    os_filter = str(order_status or "ALL").strip()
    q = str(search or "").strip().lower()

    hq_conn = _open_hq_conn()
    try:
        cur = hq_conn.cursor()
        cur.execute("SELECT * FROM hq_tenant_dispatches ORDER BY id DESC")
        all_rows = [_format_dispatch_row(r) for r in cur.fetchall()]
    finally:
        hq_conn.close()

    unpaid_amount = 0
    unpaid_count = 0
    reported_amount = 0
    reported_count = 0
    confirmed_amount = 0
    confirmed_count = 0
    unshipped_count = 0
    by_tenant_map: dict[str, dict[str, Any]] = {}
    filtered = []

    for d in all_rows:
        tslug = str(d.get("tenant_slug") or "")
        tbrand = str(d.get("tenant_brand_name") or tslug)
        sst = str(d.get("settlement_status") or "미입금")
        ost = str(d.get("order_status") or "결제대기")
        sup = int(d.get("total_supply_amount") or 0)

        bucket = by_tenant_map.setdefault(
            tslug,
            {
                "tenant_slug": tslug,
                "tenant_brand_name": tbrand,
                "dispatch_count": 0,
                "receivable_amount": 0,
                "unpaid_amount": 0,
                "reported_amount": 0,
                "confirmed_amount": 0,
                "unshipped_count": 0,
            },
        )
        bucket["dispatch_count"] += 1

        if sst == "미입금":
            unpaid_amount += sup
            unpaid_count += 1
            bucket["unpaid_amount"] += sup
            bucket["receivable_amount"] += sup
        elif sst == "입금요청":
            reported_amount += sup
            reported_count += 1
            bucket["reported_amount"] += sup
            bucket["receivable_amount"] += sup
        elif sst == "입금확인":
            confirmed_amount += int(d.get("remit_amount") or sup)
            confirmed_count += 1
            bucket["confirmed_amount"] += int(d.get("remit_amount") or sup)

        if ost not in (*_CANCEL_ORDER_STATUSES, "배송중", "배송완료"):
            unshipped_count += 1
            bucket["unshipped_count"] += 1

        if t_filter not in ("all", "") and tslug != t_filter:
            continue
        if st_filter not in ("ALL", "") and sst != st_filter:
            continue
        if os_filter not in ("ALL", ""):
            if os_filter == "UNSHIPPED":
                if ost in (*_CANCEL_ORDER_STATUSES, "배송중", "배송완료"):
                    continue
            elif ost != os_filter:
                continue
        if q:
            item_names = " ".join(str(it.get("product_name") or "") for it in d.get("items") or [])
            hay = f"{tslug} {tbrand} {d.get('tenant_order_code')} {d.get('buyer_name')} {d.get('remit_depositor')} {d.get('tracking_number')} {item_names}".lower()
            if q not in hay:
                continue
        filtered.append(d)

    by_tenant = sorted(
        by_tenant_map.values(),
        key=lambda x: (-int(x["receivable_amount"]), x["tenant_slug"]),
    )

    return {
        "ok": True,
        "summary": {
            "receivable_total": unpaid_amount + reported_amount,
            "receivable_count": unpaid_count + reported_count,
            "unpaid_amount": unpaid_amount,
            "unpaid_count": unpaid_count,
            "reported_amount": reported_amount,
            "reported_count": reported_count,
            "confirmed_amount": confirmed_amount,
            "confirmed_count": confirmed_count,
            "unshipped_count": unshipped_count,
            "total_count": len(all_rows),
        },
        "by_tenant": by_tenant,
        "dispatches": filtered,
    }


def update_hq_dispatch_settlement(dispatch_ids: list[int], settlement_status: str) -> dict[str, Any]:
    """본사 관리자가 셀러 입금 상태를 '입금확인' 또는 '미입금'(반려)으로 확정합니다."""
    target = str(settlement_status or "").strip()
    if target not in ("입금확인", "미입금"):
        return {"ok": False, "http_status": 400, "message": "유효하지 않은 정산 상태입니다. ('입금확인' 또는 '미입금')"}
    clean_ids = sorted({int(x) for x in (dispatch_ids or []) if mall_database.parse_strict_int64(x, min_val=1)})
    if not clean_ids:
        return {"ok": False, "http_status": 400, "message": "처리할 발주·정산 건을 1건 이상 선택해 주세요."}
    now_str = _now_str()

    with mall_database.mall_db_lock:
        hq_conn = _open_hq_conn()
        try:
            cur = hq_conn.cursor()
            placeholders = ", ".join("?" for _ in clean_ids)
            cur.execute(f"SELECT * FROM hq_tenant_dispatches WHERE id IN ({placeholders})", clean_ids)
            rows = cur.fetchall()
            if len(rows) != len(clean_ids):
                return {"ok": False, "http_status": 404, "message": "일부 발주·정산 건을 찾을 수 없습니다."}
            for r in rows:
                if str(r["settlement_status"] or "") == "정산취소":
                    return {
                        "ok": False,
                        "http_status": 400,
                        "message": f"[{r['tenant_order_code']}] 이미 정산취소된 건은 변경할 수 없습니다.",
                    }
            for r in rows:
                did = int(r["id"])
                sup_amt = int(r["total_supply_amount"] or 0)
                remit_amt = int(r["remit_amount"] or 0) or sup_amt
                if target == "입금확인":
                    cur.execute(
                        """
                        UPDATE hq_tenant_dispatches
                        SET settlement_status = '입금확인',
                            remit_amount = ?,
                            remit_confirmed_at = ?,
                            updated_at = ?
                        WHERE id = ?
                        """,
                        (remit_amt, now_str, now_str, did),
                    )
                else:
                    cur.execute(
                        """
                        UPDATE hq_tenant_dispatches
                        SET settlement_status = '미입금',
                            remit_confirmed_at = '',
                            remit_reported_at = '',
                            updated_at = ?
                        WHERE id = ?
                        """,
                        (now_str, did),
                    )
            hq_conn.commit()
            cur.execute(f"SELECT * FROM hq_tenant_dispatches WHERE id IN ({placeholders})", clean_ids)
            return {"ok": True, "updated": [_format_dispatch_row(r) for r in cur.fetchall()]}
        finally:
            hq_conn.close()


def update_hq_dispatch_tracking(
    dispatch_id: int,
    carrier_code: str = "",
    carrier_name: str = "",
    tracking_number: str = "",
    mark_shipped: bool = False,
    tenant_mall_db_resolver: Optional[Callable[[str], str]] = None,
) -> dict[str, Any]:
    """본사 관리자가 입력한 택배사·송장 번호를 발주 내역과 해당 분양몰 주문에 동시 반영합니다."""
    did = mall_database.parse_strict_int64(dispatch_id, min_val=1)
    if did is None:
        return {"ok": False, "http_status": 400, "message": "유효하지 않은 발주 ID입니다."}

    raw_tracking = str(tracking_number or "").strip()
    clean_tracking = mall_shipping.sanitize_tracking_number(raw_tracking) if raw_tracking else ""
    if raw_tracking and not clean_tracking:
        return {"ok": False, "http_status": 400, "message": "운송장 번호는 영문, 숫자, 하이픈(-)만 입력할 수 있습니다."}

    resolved_code, resolved_name = mall_shipping.resolve_carrier(carrier_code, carrier_name)
    if (str(carrier_code or "").strip() or str(carrier_name or "").strip()) and not resolved_code:
        return {"ok": False, "http_status": 400, "message": f"지원하지 않는 택배사입니다: {carrier_code or carrier_name}"}
    if clean_tracking and not resolved_code:
        return {"ok": False, "http_status": 400, "message": "택배사를 선택해 주세요."}
    if mark_shipped and not clean_tracking and resolved_code != "DIRECT":
        return {"ok": False, "http_status": 400, "message": "배송중 전환을 위해 운송장 번호를 입력해 주세요."}

    now_str = _now_str()
    with mall_database.mall_db_lock:
        hq_conn = _open_hq_conn()
        try:
            cur = hq_conn.cursor()
            cur.execute("SELECT * FROM hq_tenant_dispatches WHERE id = ? LIMIT 1", (did,))
            row = cur.fetchone()
            if not row:
                return {"ok": False, "http_status": 404, "message": "발주 내역을 찾을 수 없습니다."}
            cur_ord = str(row["order_status"] or "결제대기")
            if cur_ord in _CANCEL_ORDER_STATUSES:
                return {"ok": False, "http_status": 400, "message": f"[{cur_ord}] 상태의 발주에는 송장을 등록할 수 없습니다."}

            tslug = str(row["tenant_slug"] or "").strip().lower()
            order_code = str(row["tenant_order_code"] or "").strip()
            cur_shipped_at = str(row["shipped_at"] or "").strip()
            next_ord = "배송중" if (mark_shipped and cur_ord in ("결제대기", "상품준비중")) else cur_ord
            next_shipped_at = cur_shipped_at or now_str if next_ord == "배송중" else cur_shipped_at

            cur.execute(
                """
                UPDATE hq_tenant_dispatches
                SET carrier_code = ?,
                    carrier_name = ?,
                    tracking_number = ?,
                    shipped_at = ?,
                    order_status = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (resolved_code, resolved_name, clean_tracking, next_shipped_at, next_ord, now_str, did),
            )
            hq_conn.commit()
            cur.execute("SELECT * FROM hq_tenant_dispatches WHERE id = ? LIMIT 1", (did,))
            updated_disp = _format_dispatch_row(cur.fetchone())
        finally:
            hq_conn.close()

    # 분양몰 mall.db 주문에 송장·배송중 역동기화
    tenant_order = None
    became_shipped = False
    tenant_synced = False
    if tenant_mall_db_resolver and tslug and order_code:
        t_db_path = str(tenant_mall_db_resolver(tslug) or "").strip()
        if t_db_path and os.path.exists(t_db_path):
            with mall_database.tenant_mall_db_context(t_db_path, tenant_slug=tslug):
                t_res = mall_database.update_mall_order_tracking(
                    order_code=order_code,
                    carrier_code=resolved_code,
                    carrier_name=resolved_name,
                    tracking_number=clean_tracking,
                    mark_shipped=mark_shipped,
                )
                if t_res.get("ok"):
                    tenant_synced = True
                    tenant_order = t_res.get("order")
                    became_shipped = bool(t_res.get("became_shipped"))

    return {
        "ok": True,
        "dispatch": updated_disp,
        "tenant_synced": tenant_synced,
        "tenant_order": tenant_order,
        "became_shipped": became_shipped,
    }


def notify_tenants_of_hq_catalog_change(
    tenant_db_paths_resolver: Optional[Callable[[], list[tuple[str, str]]]] = None,
) -> int:
    """본사 상품 변경 시 소싱 중인 테넌트 mall.db의 catalog_version을 올려 실시간 반영합니다."""
    if not tenant_db_paths_resolver:
        return 0
    now_str = _now_str()
    bumped = 0
    for tslug, t_db_path in tenant_db_paths_resolver():
        if not t_db_path or not os.path.exists(t_db_path):
            continue
        conn = None
        try:
            conn = sqlite3.connect(t_db_path, timeout=3.0)
            conn.row_factory = sqlite3.Row
            cur = conn.cursor()
            cur.execute("PRAGMA table_info(mall_products)")
            cols = {str(r[1]) for r in cur.fetchall()}
            if "source_hq_product_id" not in cols:
                continue
            cur.execute("SELECT 1 FROM mall_products WHERE COALESCE(source_hq_product_id, 0) > 0 LIMIT 1")
            if not cur.fetchone():
                continue
            _bump_catalog_version_on_conn(conn, now_str)
            conn.commit()
            bumped += 1
        except Exception:
            pass
        finally:
            if conn is not None:
                conn.close()
    return bumped
