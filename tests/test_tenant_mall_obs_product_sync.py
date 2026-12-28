# -*- coding: utf-8 -*-
"""
분양 테넌트 쇼핑몰 관리자(mall.db) ↔ 동일 테넌트 OBS 재고 DB(obs.db) 상품 동기화 회귀 테스트
1. /<slug>/mall/api/admin/products/add 등록 → /<slug>/obs/api/products 즉시 노출 (이미지 경로 정규화 + 옵션/재고 + obs_product_id 저장)
2. 수정 / 임시저장(is_draft=True) 전환 / 삭제 → /<slug>/obs/api/products 동기화 반영
3. 기존 미동기화 상품(obs_product_id=0) 자동 백필(guest1 재현) + OBS 삭제 후 재부활 방지
4. 테넌트 간 및 본사 DB(live_commerce.db) 엄격 격리
5. /<slug>/mall/api/sync/pull-now 호출 시 테넌트 mall.db → obs.db 동기화
6. 본사(HQ) 단독 모드(g.tenant_slug 없음)는 Phase 1 격리 유지
"""

import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile

import pytest

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)
MALL_DIR = os.path.join(ROOT_DIR, "shopping_mall")
if MALL_DIR not in sys.path:
    sys.path.insert(0, MALL_DIR)

import database
import live_commerce_server
import mall_database
import security_core
import tenant_provisioning
import tenant_runtime
from shopping_mall import app as mall_app_mod


@pytest.fixture
def isolated_sync_env(monkeypatch):
    tmp_dir = tempfile.mkdtemp(prefix="tenant_mall_obs_sync_")
    obs_db = os.path.join(tmp_dir, "live_commerce.db")
    mall_db = os.path.join(tmp_dir, "shopping_mall.db")
    monkeypatch.setattr(database, "DB_PATH", obs_db)
    database.init_db(reset=True, db_path=obs_db)
    database.ensure_default_studio_admin()
    monkeypatch.setattr(mall_database, "MALL_DB_PATH", mall_db)
    mall_database.init_mall_db(db_path=mall_db, create_default_admin=True)
    monkeypatch.setattr(tenant_provisioning, "PROJECT_ROOT", tmp_dir)

    tenant_runtime._tenant_token_epochs.clear()
    tenant_runtime._tenant_stream_stopped.clear()
    tenant_runtime._tenant_runtime_states.clear()
    security_core.rate_limiter._hits.clear()
    live_commerce_server.app.config["TESTING"] = True
    mall_app_mod.app.config["TESTING"] = True
    try:
        yield tmp_dir
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _create_tenant(slug: str, username: str, base_dir: str) -> tuple[dict, dict]:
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
    uid = res["user_id"]
    prov = tenant_provisioning.provision_tenant_for_user(uid, base_dir=base_dir)
    assert prov.get("ok"), prov
    return database.get_studio_user_by_id(uid), database.get_tenant_by_slug(slug)


def _login_tenant_mall_admin(client, user: dict, slug: str) -> str:
    with client.session_transaction() as sess:
        sess["studio_user_id"] = user["id"]
        sess["studio_role"] = "BROADCASTER"
        sess["studio_username"] = user["username"]
        sess["studio_tenant_slug"] = slug
        sess["_csrf_token"] = f"csrf-studio-{slug}"
    rv = client.get(f"/{slug}/mall/admin")
    assert rv.status_code == 200, rv.get_data(as_text=True)
    html = rv.get_data(as_text=True)
    m = (
        re.search(r'name="csrf-token"\s+content="([^"]+)"', html)
        or re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
        or re.search(r'data-csrf-token="([^"]+)"', html)
    )
    assert m, f"mall admin CSRF token not found for {slug}"
    return m.group(1)


def test_tenant_mall_add_update_draft_delete_syncs_to_obs_and_isolates(isolated_sync_env):
    u_a, t_a = _create_tenant("synca", "owner_synca", isolated_sync_env)
    u_b, t_b = _create_tenant("syncb", "owner_syncb", isolated_sync_env)

    client_a = live_commerce_server.app.test_client()
    client_b = live_commerce_server.app.test_client()
    csrf_a = _login_tenant_mall_admin(client_a, u_a, "synca")
    _login_tenant_mall_admin(client_b, u_b, "syncb")

    # 1) Add product in A mall admin -> immediately visible in A OBS /api/products
    rv_add = client_a.post(
        "/synca/mall/api/admin/products/add",
        json={
            "name": "테스트 아우터",
            "category": "OUTER",
            "price": 90000,
            "live_price": 80000,
            "consumer_price": 90000,
            "cost_price": 4997,
            "image_url": "/static/uploads/products/prod_sample.png",
            "detail_images": [
                "/static/uploads/products/detail_1.png",
                "https://cdn.example.com/ext.jpg",
            ],
            "options": [{"color": "블랙", "size": "FREE", "stock": 15}],
        },
        headers={"X-CSRF-Token": csrf_a},
    )
    assert rv_add.status_code == 200, rv_add.get_data(as_text=True)
    added = rv_add.get_json()["product"]
    assert int(added.get("obs_product_id") or 0) > 0

    rv_obs_a = client_a.get("/synca/obs/api/products")
    assert rv_obs_a.status_code == 200
    obs_a_prods = rv_obs_a.get_json()["products"]
    assert len(obs_a_prods) == 1
    p_obs = obs_a_prods[0]
    assert p_obs["name"] == "테스트 아우터"
    assert p_obs["price"] == 90000
    assert p_obs["live_price"] == 80000
    assert p_obs["cost_price"] == 4997
    assert p_obs["total_stock"] == 15
    assert p_obs["image_url"] == "/static/uploads/tenants/synca/products/prod_sample.png"
    assert p_obs["detail_images"] == [
        "/static/uploads/tenants/synca/products/detail_1.png",
        "https://cdn.example.com/ext.jpg",
    ]

    # Strict isolation: B OBS and HQ DB must NOT see A's product
    rv_obs_b = client_b.get("/syncb/obs/api/products")
    assert rv_obs_b.status_code == 200
    assert rv_obs_b.get_json()["products"] == []
    assert database.get_all_products() == []

    # 2) Update product -> synced to OBS
    rv_upd = client_a.post(
        "/synca/mall/api/admin/products/update",
        json={
            "id": added["id"],
            "name": "테스트 아우터 수정본",
            "price": 85000,
            "options": [{"color": "블랙", "size": "M", "stock": 7}],
        },
        headers={"X-CSRF-Token": csrf_a},
    )
    assert rv_upd.status_code == 200, rv_upd.get_data(as_text=True)
    obs_a_after_upd = client_a.get("/synca/obs/api/products").get_json()["products"]
    assert len(obs_a_after_upd) == 1
    assert obs_a_after_upd[0]["name"] == "테스트 아우터 수정본"
    assert obs_a_after_upd[0]["price"] == 85000
    assert obs_a_after_upd[0]["total_stock"] == 7

    # 3) Switch product to draft -> removed from OBS and obs_product_id cleared
    rv_draft = client_a.post(
        "/synca/mall/api/admin/products/update",
        json={"id": added["id"], "is_draft": True},
        headers={"X-CSRF-Token": csrf_a},
    )
    assert rv_draft.status_code == 200, rv_draft.get_data(as_text=True)
    assert int(rv_draft.get_json()["product"].get("obs_product_id") or 0) == 0
    assert client_a.get("/synca/obs/api/products").get_json()["products"] == []

    # 4) Publish again -> restored in OBS, then delete -> removed from OBS
    rv_pub = client_a.post(
        "/synca/mall/api/admin/products/update",
        json={"id": added["id"], "is_draft": False},
        headers={"X-CSRF-Token": csrf_a},
    )
    assert rv_pub.status_code == 200
    assert int(rv_pub.get_json()["product"].get("obs_product_id") or 0) > 0
    assert len(client_a.get("/synca/obs/api/products").get_json()["products"]) == 1

    rv_del = client_a.post(
        "/synca/mall/api/admin/products/delete",
        json={"id": added["id"]},
        headers={"X-CSRF-Token": csrf_a},
    )
    assert rv_del.status_code == 200
    assert client_a.get("/synca/obs/api/products").get_json()["products"] == []


def test_legacy_unsynced_mall_product_backfills_once_and_no_resurrection(isolated_sync_env):
    u_g, t_g = _create_tenant("guestx", "owner_guestx", isolated_sync_env)
    client = live_commerce_server.app.test_client()
    csrf = _login_tenant_mall_admin(client, u_g, "guestx")

    # Simulate legacy guest1 state: product in mall.db with obs_product_id=0, obs.db empty
    with mall_database.tenant_mall_db_context(t_g["mall_db_path"], tenant_slug="guestx"):
        res = mall_database.create_mall_product({
            "num": 1,
            "name": "test",
            "category": "OUTER",
            "price": 90000,
            "live_price": 80000,
            "consumer_price": 90000,
            "cost_price": 4997,
            "image_url": "/static/uploads/products/prod_1798431895_32dfd3f0.png",
            "detail_images": ["/static/uploads/products/detail_legacy.png"],
            "options": [{"color": "블랙", "size": "FREE", "stock": 15}],
        })
        assert res.get("ok"), res
        mall_pid = int(res["product"]["id"])

    # Verify obs.db starts empty
    obs_conn = sqlite3.connect(t_g["obs_db_path"])
    assert obs_conn.execute("SELECT COUNT(*) FROM products").fetchone()[0] == 0
    obs_conn.close()

    # GET /<slug>/obs/api/products triggers one-time backfill
    rv_prods = client.get("/guestx/obs/api/products")
    assert rv_prods.status_code == 200
    prods = rv_prods.get_json()["products"]
    assert len(prods) == 1
    assert prods[0]["name"] == "test"
    assert prods[0]["total_stock"] == 15
    assert prods[0]["image_url"] == "/static/uploads/tenants/guestx/products/prod_1798431895_32dfd3f0.png"
    assert prods[0]["detail_images"] == ["/static/uploads/tenants/guestx/products/detail_legacy.png"]
    obs_id = int(prods[0]["db_id"])
    assert obs_id > 0

    # Verify obs_product_id is now linked in mall.db
    mall_conn = sqlite3.connect(t_g["mall_db_path"])
    linked_id = mall_conn.execute("SELECT obs_product_id FROM mall_products WHERE id = ?", (mall_pid,)).fetchone()[0]
    mall_conn.close()
    assert int(linked_id) == obs_id

    # Delete intentionally from OBS -> subsequent GET must NOT resurrect it
    rv_del = client.post(
        "/guestx/obs/api/inventory/product/delete",
        json={"id": obs_id},
        headers={"X-CSRF-Token": f"csrf-studio-guestx"},
    )
    assert rv_del.status_code == 200, rv_del.get_data(as_text=True)
    rv_after_del = client.get("/guestx/obs/api/products")
    assert rv_after_del.status_code == 200
    assert rv_after_del.get_json()["products"] == []

    # Manual pull-now in tenant mall admin re-syncs remaining mall products into OBS
    rv_pull = client.post(
        "/guestx/mall/api/sync/pull-now",
        json={},
        headers={"X-CSRF-Token": csrf},
    )
    assert rv_pull.status_code == 200, rv_pull.get_data(as_text=True)
    pull_data = rv_pull.get_json()
    assert pull_data["pulled"] is True
    assert pull_data["obs_synced"] == 1
    assert len(client.get("/guestx/obs/api/products").get_json()["products"]) == 1


def test_hq_mode_remains_isolated_from_obs_db_path(isolated_sync_env, monkeypatch):
    obs_db = os.path.join(isolated_sync_env, "hq_mock_obs.db")
    conn = sqlite3.connect(obs_db)
    conn.execute("CREATE TABLE products (id INTEGER PRIMARY KEY, num INTEGER UNIQUE, name TEXT, price INTEGER)")
    conn.commit()
    conn.close()

    monkeypatch.setenv("OBS_DB_PATH", obs_db)
    with mall_app_mod.app.test_request_context("/api/admin/products/add"):
        assert mall_app_mod._get_obs_db_path() == ""
        assert (
            mall_app_mod._sync_mall_product_to_obs_db(
                "upsert",
                product={"id": 1, "num": 99, "name": "HQ격리상품", "price": 1000},
            )
            is False
        )
    conn2 = sqlite3.connect(obs_db)
    assert conn2.execute("SELECT COUNT(*) FROM products").fetchone()[0] == 0
    conn2.close()
