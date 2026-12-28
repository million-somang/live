# -*- coding: utf-8 -*-
"""
독립 분양몰 ↔ 본사 메인 쇼핑몰 상품 소싱 · 실시간 공유 재고 · 발주/송장 역동기화 · 본사 입금 정산 통합 테스트
"""

import os
import shutil
import sys
import tempfile

import pytest

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
MALL_DIR = os.path.join(ROOT_DIR, "shopping_mall")
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)
if MALL_DIR not in sys.path:
    sys.path.insert(0, MALL_DIR)

import database as obs_database
import live_commerce_server
import mall_database
import mall_sourcing
import security_core
import tenant_provisioning
import tenant_runtime
from app import app as mall_app


@pytest.fixture
def sourcing_env(monkeypatch):
    tmp_dir = tempfile.mkdtemp(prefix="hq_sourcing_")
    obs_db = os.path.join(tmp_dir, "live_commerce.db")
    hq_mall_db = os.path.join(tmp_dir, "hq_shopping_mall.db")
    monkeypatch.setattr(obs_database, "DB_PATH", obs_db)
    monkeypatch.setattr(mall_database, "MALL_DB_PATH", hq_mall_db)
    monkeypatch.setenv("MALL_DB_PATH", hq_mall_db)

    obs_database.init_db(reset=True, db_path=obs_db)
    obs_database.ensure_default_studio_admin()
    mall_database.init_mall_db()
    mall_database.ensure_default_mall_admin() if hasattr(mall_database, "ensure_default_mall_admin") else None
    mall_database.set_mall_store_info({
        "brand_name": "본사 골라방",
        "bank_name": "국민은행",
        "bank_account": "111-222-333444",
        "bank_holder": "본사주식회사",
    })

    # 테스트용 본사 상품 2건 등록 (#1 셀러 배급가 별도 지정 35,000, #2 미입력 0원 -> 본사 판매가 120,000 폴백)
    p1 = mall_database.create_mall_product({
        "num": 1,
        "name": "본사 캐시미어 니트",
        "category": "TOP",
        "price": 50000,
        "live_price": 45000,
        "consumer_price": 79000,
        "cost_price": 20000,
        "seller_supply_price": 35000,
        "specs": "울 30% 캐시미어 10%",
        "options": [
            {"color": "블랙", "size": "M", "stock": 5},
            {"color": "아이보리", "size": "L", "stock": 2},
        ],
    })
    assert p1.get("ok"), p1
    p2 = mall_database.create_mall_product({
        "num": 2,
        "name": "본사 미선택 패딩",
        "category": "OUTER",
        "price": 120000,
        "live_price": 99000,
        "consumer_price": 159000,
        "cost_price": 70000,
        "seller_supply_price": 0,
        "options": [{"color": "네이비", "size": "FREE", "stock": 10}],
    })
    assert p2.get("ok"), p2

    # 분양몰 테넌트 2개 생성 (seller1, seller2)
    tenants = {}
    for slug in ("seller1", "seller2"):
        reg = obs_database.create_studio_user(
            username=f"{slug}_owner",
            email=f"{slug}@example.com",
            password="SellerPassword123!",
            display_name=f"셀러 {slug}",
            phone="010-1111-2222",
            tenant_slug=slug,
            require_slug=True,
        )
        assert reg.get("ok"), reg
        prov = tenant_provisioning.provision_tenant_for_user(reg["user_id"], base_dir=tmp_dir)
        assert prov.get("ok"), prov
        t_row = obs_database.get_tenant_by_slug(slug)
        tenants[slug] = {"user": reg, "tenant": t_row}

    tenant_runtime._tenant_token_epochs.clear()
    tenant_runtime._tenant_stream_stopped.clear()
    tenant_runtime._tenant_runtime_states.clear()
    security_core.rate_limiter._hits.clear()
    live_commerce_server.app.config["TESTING"] = True
    mall_app.config["TESTING"] = True

    try:
        yield {
            "tmp_dir": tmp_dir,
            "hq_prod_1": p1["product"],
            "hq_prod_2": p2["product"],
            "tenants": tenants,
        }
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _login_hq_admin(client):
    admin = mall_database.get_primary_mall_admin_user()
    csrf = "csrf-hq-admin"
    with client.session_transaction() as sess:
        sess["mall_user_id"] = admin["id"]
        sess["mall_role"] = "ADMIN"
        sess["mall_tenant_slug"] = "__hq__"
        sess["_csrf_token"] = csrf
    return csrf


def _login_tenant_studio(client, slug, user_dict):
    csrf = f"csrf-{slug}"
    with client.session_transaction() as sess:
        sess["studio_user_id"] = user_dict["user_id"]
        sess["studio_role"] = "BROADCASTER"
        sess["studio_username"] = f"{slug}_owner"
        sess["studio_tenant_slug"] = slug
        sess["_csrf_token"] = csrf
    return csrf


def _make_mall_csrf_for_tenant(client, slug):
    import re
    rv = client.get(f"/{slug}/mall/admin")
    assert rv.status_code == 200, rv.get_data(as_text=True)[:300]
    html = rv.get_data(as_text=True)
    m = re.search(r'<meta\s+name="csrf-token"\s+content="([^"]+)"', html)
    assert m, "missing csrf-token meta tag in mall admin"
    return m.group(1)


def test_full_hq_sourcing_stock_visibility_dispatch_and_settlement(sourcing_env):
    hq_p1 = sourcing_env["hq_prod_1"]
    hq_p2 = sourcing_env["hq_prod_2"]
    s1 = sourcing_env["tenants"]["seller1"]
    s2 = sourcing_env["tenants"]["seller2"]

    hq_client = mall_app.test_client()
    hq_csrf = _login_hq_admin(hq_client)

    s1_client = live_commerce_server.app.test_client()
    _login_tenant_studio(s1_client, "seller1", s1["user"])
    s1_csrf = _make_mall_csrf_for_tenant(s1_client, "seller1")

    s2_client = live_commerce_server.app.test_client()
    _login_tenant_studio(s2_client, "seller2", s2["user"])
    s2_csrf = _make_mall_csrf_for_tenant(s2_client, "seller2")

    # 1) 권한 분리: 본사는 테넌트 소싱 API 불가(400), 테넌트는 본사 발주 API 불가(403)
    assert hq_client.get("/api/admin/hq-catalog").status_code == 400
    assert hq_client.get("/api/admin/hq-settlements").status_code == 400
    assert s1_client.get("/seller1/mall/api/admin/hq-dispatches").status_code == 403
    assert s1_client.post(
        "/seller1/mall/api/admin/hq-dispatches/settlement",
        json={"dispatch_ids": [1], "settlement_status": "입금확인"},
        headers={"X-CSRF-Token": s1_csrf},
    ).status_code == 403

    # 2) 본사/분양몰 관리자 페이지 렌더링 200
    import re
    hq_admin_html = hq_client.get("/admin").get_data(as_text=True)
    m_hq = re.search(r'<meta\s+name="csrf-token"\s+content="([^"]+)"', hq_admin_html)
    if m_hq:
        hq_csrf = m_hq.group(1)
    assert 'id="adminTabHqDispatches"' in hq_admin_html
    assert 'id="adminPanelHqDispatches"' in hq_admin_html
    assert 'id="apSellerSupplyPrice"' in hq_admin_html
    # 본사 일반 공개 API에 seller_supply_price 노출 차단
    hq_pub_prods = hq_client.get("/api/catalog").get_json()["products"]
    assert all("seller_supply_price" not in p for p in hq_pub_prods)
    s1_admin_html = s1_client.get("/seller1/mall/admin").get_data(as_text=True)
    assert 'id="btnOpenHqCatalogModal"' in s1_admin_html
    assert 'id="adminTabTenantSettlements"' in s1_admin_html
    assert 'id="hqCatalogModal"' in s1_admin_html
    assert 'id="apSellerSupplyPrice"' not in s1_admin_html

    # 3) 본사 카탈로그 조회 — 셀러에게는 seller_supply_price만 표시, 본사 판매가/라이브가/원가 미노출
    rv_cat = s1_client.get("/seller1/mall/api/admin/hq-catalog")
    assert rv_cat.status_code == 200
    cat_prods = rv_cat.get_json()["products"]
    assert len(cat_prods) == 2
    assert all(p["already_imported"] is False for p in cat_prods)
    c1 = next(p for p in cat_prods if p["hq_product_id"] == hq_p1["id"])
    c2 = next(p for p in cat_prods if p["hq_product_id"] == hq_p2["id"])
    assert c1["seller_supply_price"] == 35000
    assert c2["seller_supply_price"] == 120000  # 0원 미입력 -> 본사 일반 판매가 폴백
    for cp in (c1, c2):
        for forbidden_key in ("hq_price", "hq_live_price", "hq_cost_price", "hq_consumer_price"):
            assert forbidden_key not in cp, f"{forbidden_key} must NOT be exposed to tenant catalog"

    # 3-1) 독립쇼핑몰 판매가·라이브 특가 중 하나라도 누락되면 가져오기 차단(400)
    assert s1_client.post(
        "/seller1/mall/api/admin/hq-catalog/import",
        json={"items": [{"hq_product_id": hq_p1["id"], "price": 65000}]},
        headers={"X-CSRF-Token": s1_csrf},
    ).status_code == 400
    assert s1_client.post(
        "/seller1/mall/api/admin/hq-catalog/import",
        json={"items": [{"hq_product_id": hq_p1["id"], "live_price": 55000}]},
        headers={"X-CSRF-Token": s1_csrf},
    ).status_code == 400

    # 4) 셀러1이 본사 상품 #1만 셀러 자유 가격(판매가 65,000 / 라이브가 55,000)으로 가져오기
    rv_imp = s1_client.post(
        "/seller1/mall/api/admin/hq-catalog/import",
        json={
            "items": [
                {
                    "hq_product_id": hq_p1["id"],
                    "price": 65000,
                    "live_price": 55000,
                    "category": "TOP",
                    "is_visible": True,
                }
            ]
        },
        headers={"X-CSRF-Token": s1_csrf},
    )
    assert rv_imp.status_code == 200, rv_imp.get_data(as_text=True)
    imported_prod = rv_imp.get_json()["imported"][0]
    assert imported_prod["price"] == 65000
    assert imported_prod["live_price"] == 55000
    assert imported_prod["is_hq_sourced"] is True
    assert imported_prod["seller_supply_price"] == 35000
    assert imported_prod["hq_supply_price"] == 35000
    assert imported_prod["total_stock"] == 7

    # 중복 가져오기 차단
    rv_dup = s1_client.post(
        "/seller1/mall/api/admin/hq-catalog/import",
        json={"items": [{"hq_product_id": hq_p1["id"], "price": 65000, "live_price": 55000}]},
        headers={"X-CSRF-Token": s1_csrf},
    )
    assert rv_dup.status_code == 400

    # 5) 선택 상품만 쇼핑몰/라이브몰/OBS에 노출 (#2 미선택 패딩은 절대 미노출!)
    rv_api_cat = s1_client.get("/seller1/mall/api/catalog")
    assert rv_api_cat.status_code == 200
    visible_names = [p["name"] for p in rv_api_cat.get_json()["products"]]
    assert visible_names == ["본사 캐시미어 니트"]
    assert "본사 미선택 패딩" not in s1_client.get("/seller1/mall/").get_data(as_text=True)
    assert "본사 미선택 패딩" not in s1_client.get("/seller1/mall/live").get_data(as_text=True)
    # 공개 API에 본사 공급가/원가 노출 차단
    pub_prod = rv_api_cat.get_json()["products"][0]
    assert "hq_supply_price" not in pub_prod
    assert "source_hq_cost_price" not in pub_prod

    rv_obs_prods = s1_client.get("/seller1/obs/api/products")
    assert rv_obs_prods.status_code == 200
    obs_names = [p["name"] for p in rv_obs_prods.get_json()["products"]]
    assert obs_names == ["본사 캐시미어 니트"]

    # 6) 본사 소싱 상품 편집 잠금: 가격·카테고리는 수정되고, 상품명·옵션/재고 변조는 무시
    rv_upd = s1_client.post(
        "/seller1/mall/api/admin/products/update",
        json={
            "id": imported_prod["id"],
            "name": "해킹된 상품명",
            "price": 70000,
            "live_price": 60000,
            "category": "OUTER",
            "options": [{"color": "레드", "size": "XL", "stock": 999}],
        },
        headers={"X-CSRF-Token": s1_csrf},
    )
    assert rv_upd.status_code == 200
    upd_p = rv_upd.get_json()["product"]
    assert upd_p["name"] == "본사 캐시미어 니트"
    assert upd_p["price"] == 70000
    assert upd_p["live_price"] == 60000
    assert upd_p["category"] == "OUTER"
    assert upd_p["total_stock"] == 7

    # 7) 진열 ON/OFF 토글 -> 숨김 시 쇼핑몰/라이브몰/OBS 모두 비노출
    rv_hide = s1_client.post(
        "/seller1/mall/api/admin/products/toggle-visibility",
        json={"id": imported_prod["id"], "is_visible": False},
        headers={"X-CSRF-Token": s1_csrf},
    )
    assert rv_hide.status_code == 200
    assert s1_client.get("/seller1/mall/api/catalog").get_json()["products"] == []
    assert s1_client.get("/seller1/obs/api/products").get_json()["products"] == []

    rv_show = s1_client.post(
        "/seller1/mall/api/admin/products/toggle-visibility",
        json={"id": imported_prod["id"], "is_visible": True},
        headers={"X-CSRF-Token": s1_csrf},
    )
    assert rv_show.status_code == 200
    assert len(s1_client.get("/seller1/mall/api/catalog").get_json()["products"]) == 1
    assert len(s1_client.get("/seller1/obs/api/products").get_json()["products"]) == 1

    # 8) 분양몰 주문 -> 본사 재고 원자적 차감 + 초과 주문 차단 + 본사 발주 자동 집계
    t1_db = s1["tenant"]["mall_db_path"]
    with mall_database.tenant_mall_db_context(t1_db, tenant_slug="seller1"):
        oversell = mall_database.create_mall_order({
            "buyer_name": "김초과",
            "buyer_phone": "010-9999-0000",
            "address": "서울시 강남구",
            "source_page": "MALL",
            "items": [{"num": imported_prod["num"], "color": "블랙", "size": "M", "quantity": 9}],
        })
        assert oversell["ok"] is False
        assert oversell["code"] in ("INSUFFICIENT_STOCK", "OUT_OF_STOCK")

        ord_res = mall_database.create_mall_order({
            "buyer_name": "홍길동",
            "buyer_phone": "010-3333-4444",
            "address": "서울시 서초구 테스트로 1",
            "source_page": "LIVE",
            "items": [{"num": imported_prod["num"], "color": "블랙", "size": "M", "quantity": 2}],
        })
        assert ord_res["ok"] is True, ord_res
        order_code = ord_res["order_code"]
        assert ord_res["subtotal_amount"] == 120000  # live_price 60,000 * 2

    # 본사 DB 실시간 재고 확인 (5 - 2 = 3)
    hq_after = mall_database.get_mall_product_by_num(1)
    black_opt = next(o for o in hq_after["options"] if o["color"] == "블랙" and o["size"] == "M")
    assert black_opt["stock"] == 3
    # 분양몰 조회 & OBS API에서도 즉시 5개(3+2)로 반영됨
    assert s1_client.get("/seller1/mall/api/catalog").get_json()["products"][0]["total_stock"] == 5
    assert s1_client.get("/seller1/obs/api/products").get_json()["products"][0]["total_stock"] == 5

    # 9) 셀러 정산·입금 조회 (본사 입금액 = 셀러 배급가 35,000 * 2 = 70,000원, 본사 원가 20,000 아님!)
    rv_s1_settle = s1_client.get("/seller1/mall/api/admin/hq-settlements")
    assert rv_s1_settle.status_code == 200
    s1_settle = rv_s1_settle.get_json()
    assert s1_settle["hq_bank"]["bank_name"] == "국민은행"
    assert s1_settle["summary"]["unpaid_amount"] == 70000
    assert s1_settle["summary"]["unpaid_count"] == 1
    dispatch_id = s1_settle["dispatches"][0]["id"]

    # 테넌트 격리: seller2는 seller1 정산 건에 입금 표시/취소 불가(404)
    rv_cross = s2_client.post(
        "/seller2/mall/api/admin/hq-settlements/report",
        json={"dispatch_ids": [dispatch_id], "depositor_name": "해커"},
        headers={"X-CSRF-Token": s2_csrf},
    )
    assert rv_cross.status_code == 404

    # 10) 본사 관리자 발주·정산 조회 (입금 받아야 할 총액 = 70,000원)
    rv_hq_disp = hq_client.get("/api/admin/hq-dispatches")
    assert rv_hq_disp.status_code == 200
    hq_disp = rv_hq_disp.get_json()
    assert hq_disp["summary"]["receivable_total"] == 70000
    assert hq_disp["summary"]["unpaid_amount"] == 70000
    assert hq_disp["by_tenant"][0]["tenant_slug"] == "seller1"
    assert hq_disp["by_tenant"][0]["receivable_amount"] == 70000

    # 11) 셀러가 입금 완료 표시 ('입금요청') -> 본사 확인 대기 집계
    rv_rep = s1_client.post(
        "/seller1/mall/api/admin/hq-settlements/report",
        json={"dispatch_ids": [dispatch_id], "depositor_name": "셀러1홍길동", "memo": "국민은행 이체"},
        headers={"X-CSRF-Token": s1_csrf},
    )
    assert rv_rep.status_code == 200
    hq_disp_rep = hq_client.get("/api/admin/hq-dispatches").get_json()
    assert hq_disp_rep["summary"]["reported_amount"] == 70000
    assert hq_disp_rep["summary"]["unpaid_amount"] == 0
    assert hq_disp_rep["summary"]["receivable_total"] == 70000

    # 12) 본사 입금 확인 완료 ('입금확인') -> 미수금 0원, 확인 완료 70,000원
    rv_conf = hq_client.post(
        "/api/admin/hq-dispatches/settlement",
        json={"dispatch_ids": [dispatch_id], "settlement_status": "입금확인"},
        headers={"X-CSRF-Token": hq_csrf},
    )
    assert rv_conf.status_code == 200
    hq_disp_conf = hq_client.get("/api/admin/hq-dispatches").get_json()
    assert hq_disp_conf["summary"]["receivable_total"] == 0
    assert hq_disp_conf["summary"]["confirmed_amount"] == 70000

    # 13) 본사 송장 입력 -> 분양몰 주문 자동 역동기화 ('배송중' + 송장번호)
    rv_trk = hq_client.post(
        "/api/admin/hq-dispatches/tracking",
        json={
            "dispatch_id": dispatch_id,
            "carrier_code": "CJ",
            "tracking_number": "123456789012",
            "mark_shipped": True,
        },
        headers={"X-CSRF-Token": hq_csrf},
    )
    assert rv_trk.status_code == 200, rv_trk.get_data(as_text=True)
    assert rv_trk.get_json()["tenant_synced"] is True
    with mall_database.tenant_mall_db_context(t1_db, tenant_slug="seller1"):
        synced_order = mall_database.get_mall_order_raw_by_code_or_id(order_code=order_code)
        assert synced_order["order_status"] == "배송중"
        assert synced_order["tracking_number"] == "123456789012"

    # 14) 두 번째 주문 생성 후 고객 취소 -> 본사 재고 자동 복구 & '정산취소' 처리
    with mall_database.tenant_mall_db_context(t1_db, tenant_slug="seller1"):
        ord2 = mall_database.create_mall_order({
            "buyer_name": "이취소",
            "buyer_phone": "010-5555-6666",
            "address": "부산시 해운대구",
            "source_page": "MALL",
            "items": [{"num": imported_prod["num"], "color": "블랙", "size": "M", "quantity": 1}],
        })
        assert ord2["ok"] is True
        assert mall_database.get_mall_product_by_num(1)["total_stock"] == 4
        # cancel via customer
        c_res = mall_database.cancel_mall_order_by_customer(order_code=ord2["order_code"], claim_reason="단순변심")
        assert c_res["ok"] is True

    hq_after_cancel = mall_database.get_mall_product_by_num(1)
    assert next(o for o in hq_after_cancel["options"] if o["color"] == "블랙")["stock"] == 3
    # (3 - 1 + 1 = 3)
    # Wait: check exact stock before ord2: 3 (black M), 2 (ivory L) -> after ord2: 2 (black M) -> after cancel: 3 (black M)
    assert mall_database.get_mall_product_by_num(1)["total_stock"] == 5

    # 정산취소 건은 미수금 총액에서 제외됨
    hq_final = hq_client.get("/api/admin/hq-dispatches").get_json()
    assert hq_final["summary"]["receivable_total"] == 0
    cancelled_disp = next(d for d in hq_final["dispatches"] if d["tenant_order_code"] == ord2["order_code"])
    assert cancelled_disp["settlement_status"] == "정산취소"

    # 15) 본사 원본 상품을 임시저장(비공개) 처리 -> 분양몰에서 판매중지/품절로 즉시 표시
    rv_hq_draft = hq_client.post(
        "/api/admin/products/update",
        json={"id": hq_p1["id"], "is_draft": True},
        headers={"X-CSRF-Token": hq_csrf},
    )
    assert rv_hq_draft.status_code == 200
    t1_prod_after = s1_client.get("/seller1/mall/api/catalog").get_json()["products"][0]
    assert t1_prod_after["is_hq_discontinued"] is True
    assert t1_prod_after["total_stock"] == 0
    assert t1_prod_after["is_sold_out"] is True


def test_hq_catalog_20_per_page_pagination_and_top_action_bar(sourcing_env):
    for num in range(3, 46):
        res = mall_database.create_mall_product({
            "num": num,
            "name": f"본사 페이징 상품 {num}",
            "category": "TOP",
            "price": 10000 + num * 100,
            "live_price": 9000 + num * 100,
            "cost_price": 5000,
            "options": [{"color": "블랙", "size": "FREE", "stock": 5}],
        })
        assert res.get("ok"), res

    s1 = sourcing_env["tenants"]["seller1"]
    s1_client = live_commerce_server.app.test_client()
    _login_tenant_studio(s1_client, "seller1", s1["user"])
    s1_csrf = _make_mall_csrf_for_tenant(s1_client, "seller1")

    # 1) HTML 구조 검증: 상단 액션 바가 리스트(#hqCatalogList)보다 앞에 있고 센티넬은 뒤에 위치
    s1_html = s1_client.get("/seller1/mall/admin").get_data(as_text=True)
    idx_bar = s1_html.index('id="hqCatalogActionBar"')
    idx_btn = s1_html.index('id="btnImportSelectedHqProducts"')
    idx_list = s1_html.index('id="hqCatalogList"')
    idx_sentinel = s1_html.index('id="hqCatalogScrollSentinel"')
    assert idx_bar < idx_btn < idx_list < idx_sentinel

    # 2) 20개 단위 페이지네이션 (총 45건: 20 -> 20 -> 5)
    p1 = s1_client.get("/seller1/mall/api/admin/hq-catalog?page=1&per_page=20").get_json()
    assert p1["total_count"] == 45
    assert p1["page"] == 1
    assert p1["per_page"] == 20
    assert len(p1["products"]) == 20
    assert p1["has_more"] is True
    assert p1["next_page"] == 2

    p2 = s1_client.get("/seller1/mall/api/admin/hq-catalog?page=2&per_page=20").get_json()
    assert len(p2["products"]) == 20
    assert p2["has_more"] is True
    assert p2["next_page"] == 3
    ids1 = {x["hq_product_id"] for x in p1["products"]}
    ids2 = {x["hq_product_id"] for x in p2["products"]}
    assert ids1.isdisjoint(ids2)

    p3 = s1_client.get("/seller1/mall/api/admin/hq-catalog?page=3&per_page=20").get_json()
    assert len(p3["products"]) == 5
    assert p3["has_more"] is False
    assert p3["next_page"] is None
    ids3 = {x["hq_product_id"] for x in p3["products"]}
    assert ids3.isdisjoint(ids1 | ids2)

    # 3) 1건 가져온 후 only_unimported=1 필터가 total_count에 정확히 반영됨
    first_hq_id = p1["products"][0]["hq_product_id"]
    rv_imp = s1_client.post(
        "/seller1/mall/api/admin/hq-catalog/import",
        json={"items": [{"hq_product_id": first_hq_id, "price": 25000, "live_price": 22000}]},
        headers={"X-CSRF-Token": s1_csrf},
    )
    assert rv_imp.status_code == 200
    p1_un = s1_client.get("/seller1/mall/api/admin/hq-catalog?page=1&per_page=20&only_unimported=1").get_json()
    assert p1_un["total_count"] == 44
    assert len(p1_un["products"]) == 20
    assert first_hq_id not in {x["hq_product_id"] for x in p1_un["products"]}


def test_legacy_tenant_db_without_sourcing_columns_auto_migrates(sourcing_env):
    import sqlite3

    s1 = sourcing_env["tenants"]["seller1"]
    t1_db = s1["tenant"]["mall_db_path"]
    hq_p1 = sourcing_env["hq_prod_1"]

    drop_map = {
        "mall_products": {
            "seller_supply_price",
            "source_hq_product_id",
            "source_hq_product_num",
            "source_hq_price",
            "source_hq_cost_price",
        },
        "mall_order_items": {"source_hq_product_id"},
    }

    conn = sqlite3.connect(t1_db)
    try:
        conn.execute("PRAGMA foreign_keys = OFF")
        for tbl, drop_cols in drop_map.items():
            cols_info = conn.execute(f"PRAGMA table_info({tbl})").fetchall()
            keep_info = [c for c in cols_info if c[1] not in drop_cols]
            assert len(keep_info) < len(cols_info)
            col_defs = []
            for cid, name, ctype, notnull, dflt, pk in keep_info:
                parts = [f'"{name}"', ctype or "TEXT"]
                if pk:
                    parts.append("PRIMARY KEY")
                    if (ctype or "").upper() == "INTEGER":
                        parts.append("AUTOINCREMENT")
                if notnull and not pk:
                    parts.append("NOT NULL")
                if dflt is not None:
                    parts.append(f"DEFAULT {dflt}")
                col_defs.append(" ".join(parts))
            keep_names = ", ".join(f'"{c[1]}"' for c in keep_info)
            conn.execute(f"CREATE TABLE {tbl}__legacy ({', '.join(col_defs)})")
            conn.execute(f"INSERT INTO {tbl}__legacy ({keep_names}) SELECT {keep_names} FROM {tbl}")
            conn.execute(f"DROP TABLE {tbl}")
            conn.execute(f"ALTER TABLE {tbl}__legacy RENAME TO {tbl}")
        conn.commit()
    finally:
        conn.close()

    # 확인: 실제 레거시 스키마에는 신규 소싱 컬럼이 없음
    chk = sqlite3.connect(t1_db)
    try:
        p_cols = {r[1] for r in chk.execute("PRAGMA table_info(mall_products)").fetchall()}
        oi_cols = {r[1] for r in chk.execute("PRAGMA table_info(mall_order_items)").fetchall()}
        assert "source_hq_product_id" not in p_cols
        assert "seller_supply_price" not in p_cols
        assert "source_hq_product_id" not in oi_cols
    finally:
        chk.close()

    # 경로 캐시 초기화 후 실제 API 가져오기 & 주문 생성 시 자동 지연 마이그레이션 검증
    with mall_database._sourcing_schema_lock:
        mall_database._ENSURED_SOURCING_SCHEMA_PATHS.discard(os.path.abspath(t1_db))

    s1_client = live_commerce_server.app.test_client()
    _login_tenant_studio(s1_client, "seller1", s1["user"])
    s1_csrf = _make_mall_csrf_for_tenant(s1_client, "seller1")

    rv_imp = s1_client.post(
        "/seller1/mall/api/admin/hq-catalog/import",
        json={
            "items": [
                {
                    "hq_product_id": hq_p1["id"],
                    "price": 65000,
                    "live_price": 55000,
                    "category": "TOP",
                    "is_visible": True,
                }
            ]
        },
        headers={"X-CSRF-Token": s1_csrf},
    )
    assert rv_imp.status_code == 200, rv_imp.get_data(as_text=True)
    imported_prod = rv_imp.get_json()["imported"][0]

    with mall_database.tenant_mall_db_context(t1_db, tenant_slug="seller1"):
        ord_res = mall_database.create_mall_order({
            "buyer_name": "레거시테스트",
            "buyer_phone": "010-1234-5678",
            "address": "서울시 중구 테스트로 2",
            "source_page": "LIVE",
            "items": [{"num": imported_prod["num"], "color": "블랙", "size": "M", "quantity": 1}],
        })
        assert ord_res["ok"] is True, ord_res

    hq_dispatches = mall_sourcing.list_hq_dispatches(tenant_slug="seller1")
    assert len(hq_dispatches["dispatches"]) == 1
    assert hq_dispatches["dispatches"][0]["total_supply_amount"] == 35000

    # 마이그레이션 결과 컬럼 존재 재확인
    chk2 = sqlite3.connect(t1_db)
    try:
        p_cols2 = {r[1] for r in chk2.execute("PRAGMA table_info(mall_products)").fetchall()}
        oi_cols2 = {r[1] for r in chk2.execute("PRAGMA table_info(mall_order_items)").fetchall()}
        assert drop_map["mall_products"].issubset(p_cols2)
        assert drop_map["mall_order_items"].issubset(oi_cols2)
    finally:
        chk2.close()


def _assert_admin_discount_ui(html: str, expected_input_value: str, expected_applied_pct):
    import re

    assert "astryx_mall.css?v=20261228s4" in html
    assert "mall_admin.js?v=20261228s4" in html

    m_inp = re.search(r'<input\b[^>]*\bid=["\']adminDiscountPctInput["\'][^>]*>', html)
    assert m_inp, "missing #adminDiscountPctInput in admin HTML"
    assert re.search(
        rf'\bvalue=["\']{re.escape(str(expected_input_value))}["\']',
        m_inp.group(0),
    ), f"expected value={expected_input_value!r} in {m_inp.group(0)}"

    m_badge = re.search(
        r'(<span\b[^>]*\bid=["\']adminAppliedDiscountBadge["\'][^>]*>)(.*?)</span>',
        html,
        re.DOTALL,
    )
    assert m_badge, "missing #adminAppliedDiscountBadge in admin HTML"
    open_tag, inner_text = m_badge.group(1), m_badge.group(2)
    has_hidden = bool(re.search(r'\bhidden(?:\s*=\s*["\'][^"\']*["\'])?(?=[\s>])', open_tag))
    if expected_applied_pct is None:
        assert has_hidden, f"expected #adminAppliedDiscountBadge to have hidden: {open_tag}"
    else:
        assert not has_hidden, f"expected #adminAppliedDiscountBadge to be visible: {open_tag}"
        assert f"적용중 {expected_applied_pct}%" in inner_text, (
            f"expected '적용중 {expected_applied_pct}%' in badge text, got {inner_text!r}"
        )


def test_p1_2_tenant_self_product_obs_sync_stock_updates_and_sold_out(sourcing_env):
    s1 = sourcing_env["tenants"]["seller1"]
    s1_client = live_commerce_server.app.test_client()
    _login_tenant_studio(s1_client, "seller1", s1["user"])
    s1_csrf = _make_mall_csrf_for_tenant(s1_client, "seller1")

    # 1) 테넌트 자체 등록 상품 생성 (source_hq_product_id == 0)
    rv_add = s1_client.post(
        "/seller1/mall/api/admin/products/add",
        json={
            "name": "셀러 자체 데님 자켓",
            "category": "OUTER",
            "price": 59000,
            "live_price": 49000,
            "consumer_price": 79000,
            "specs": "초기 스펙",
            "options": [{"color": "인디고", "size": "M", "stock": 12}],
        },
        headers={"X-CSRF-Token": s1_csrf},
    )
    assert rv_add.status_code == 200, rv_add.get_data(as_text=True)
    added = rv_add.get_json()["product"]
    assert int(added.get("source_hq_product_id") or 0) == 0
    prod_num = int(added["num"])
    obs_pid = int(added.get("obs_product_id") or 0)
    assert obs_pid > 0

    sync_headers = {"X-Mall-Sync-Secret": s1["tenant"]["sync_secret"]}

    # 2) OBS -> 쇼핑몰 동기화로 옵션 재고 5 -> 3 -> 0(품절) 순차 갱신 검증
    cases = [
        ([{"color": "인디고", "size": "M", "stock": 5}], 5, False),
        (
            [
                {"color": "인디고", "size": "M", "stock": 3},
                {"color": "블랙", "size": "L", "stock": 0},
            ],
            3,
            False,
        ),
        (
            [
                {"color": "인디고", "size": "M", "stock": 0},
                {"color": "블랙", "size": "L", "stock": 0},
            ],
            0,
            True,
        ),
    ]
    for opts, exp_stock, exp_sold_out in cases:
        rv_sync = s1_client.post(
            "/seller1/mall/api/sync/from-obs",
            json={
                "action": "upsert_product",
                "product": {
                    "obs_product_id": obs_pid,
                    "num": prod_num,
                    "name": "셀러 자체 데님 자켓",
                    "category": "OUTER",
                    "price": 59000,
                    "live_price": 49000,
                    "consumer_price": 79000,
                    "specs": "재고 갱신 스펙",
                    "options": opts,
                },
            },
            headers=sync_headers,
        )
        assert rv_sync.status_code == 200, rv_sync.get_data(as_text=True)
        body = rv_sync.get_json()
        assert body["status"] == "ok"
        synced_prod = body["product"]
        assert synced_prod["total_stock"] == exp_stock
        assert synced_prod["is_sold_out"] is exp_sold_out

        cat_prods = s1_client.get("/seller1/mall/api/catalog").get_json()["products"]
        cat_match = next(p for p in cat_prods if p["num"] == prod_num)
        assert cat_match["total_stock"] == exp_stock
        assert cat_match["is_sold_out"] is exp_sold_out


def test_p1_2_hq_sourced_locked_product_obs_sync_protection(sourcing_env):
    hq_p1 = sourcing_env["hq_prod_1"]
    s1 = sourcing_env["tenants"]["seller1"]
    t1_db = s1["tenant"]["mall_db_path"]

    s1_client = live_commerce_server.app.test_client()
    _login_tenant_studio(s1_client, "seller1", s1["user"])
    s1_csrf = _make_mall_csrf_for_tenant(s1_client, "seller1")

    rv_imp = s1_client.post(
        "/seller1/mall/api/admin/hq-catalog/import",
        json={
            "items": [
                {
                    "hq_product_id": hq_p1["id"],
                    "price": 65000,
                    "live_price": 55000,
                    "category": "TOP",
                    "is_visible": True,
                }
            ]
        },
        headers={"X-CSRF-Token": s1_csrf},
    )
    assert rv_imp.status_code == 200, rv_imp.get_data(as_text=True)
    imported = rv_imp.get_json()["imported"][0]
    assert int(imported["source_hq_product_id"]) == int(hq_p1["id"])
    prod_num = int(imported["num"])
    orig_name = imported["name"]
    orig_image = imported["image_url"]
    orig_specs = imported["specs"]
    orig_options = imported["options"]
    assert orig_name == "본사 캐시미어 니트"
    assert imported["total_stock"] == 7

    # 테넌트 컨텍스트에서 upsert_product_from_obs 직접 호출: NameError 없이 본사 필드/재고 보호 & 셀러 필드 갱신
    with mall_database.tenant_mall_db_context(t1_db, tenant_slug="seller1"):
        saved = mall_database.upsert_product_from_obs({
            "db_id": 9101,
            "num": prod_num,
            "name": "OBS 변조 상품명",
            "category": "OUTER",
            "price": 77000,
            "live_price": 66000,
            "consumer_price": 88000,
            "image_url": "https://evil.example.com/hacked.png",
            "specs": "변조된 스펙",
            "options": [{"color": "레드", "size": "XL", "stock": 999}],
        })
        assert saved is not None
        assert saved["name"] == orig_name
        assert saved["image_url"] == orig_image
        assert saved["specs"] == orig_specs
        assert saved["options"] == orig_options
        assert saved["total_stock"] == 7
        assert saved["price"] == 77000
        assert saved["live_price"] == 66000
        assert saved["consumer_price"] == 88000
        assert saved["category"] == "OUTER"
        assert int(saved["obs_product_id"]) == 9101


def test_p1_5_admin_bulk_discount_persistence_and_badge_hq_and_tenant(sourcing_env):
    import re

    s1 = sourcing_env["tenants"]["seller1"]
    s2 = sourcing_env["tenants"]["seller2"]

    hq_client = mall_app.test_client()
    hq_csrf = _login_hq_admin(hq_client)
    hq_init_html = hq_client.get("/admin").get_data(as_text=True)
    m_hq = re.search(r'<meta\s+name="csrf-token"\s+content="([^"]+)"', hq_init_html)
    if m_hq:
        hq_csrf = m_hq.group(1)

    s1_client = live_commerce_server.app.test_client()
    _login_tenant_studio(s1_client, "seller1", s1["user"])
    s1_csrf = _make_mall_csrf_for_tenant(s1_client, "seller1")

    s2_client = live_commerce_server.app.test_client()
    _login_tenant_studio(s2_client, "seller2", s2["user"])
    _make_mall_csrf_for_tenant(s2_client, "seller2")

    # 1) 미적용 초기 상태: 본사 & 테넌트 모두 value="30", 배지 hidden
    _assert_admin_discount_ui(hq_init_html, "30", None)
    s1_init_html = s1_client.get("/seller1/mall/admin").get_data(as_text=True)
    _assert_admin_discount_ui(s1_init_html, "30", None)

    # 2) 테넌트 상품 0건 상태에서도 20% 일괄 할인 적용 시 DB에 last_bulk_discount_pct=20 영구 저장
    rv_s1_disc = s1_client.post(
        "/seller1/mall/api/admin/apply-discount",
        json={"discount_pct": 20},
        headers={"X-CSRF-Token": s1_csrf},
    )
    assert rv_s1_disc.status_code == 200, rv_s1_disc.get_data(as_text=True)
    s1_disc_json = rv_s1_disc.get_json()
    assert s1_disc_json["discount_pct"] == 20
    assert s1_disc_json["updated"] == 0

    with mall_database.tenant_mall_db_context(s1["tenant"]["mall_db_path"], tenant_slug="seller1"):
        assert mall_database.get_last_bulk_discount_pct() == 20

    s1_after_html = s1_client.get("/seller1/mall/admin").get_data(as_text=True)
    _assert_admin_discount_ui(s1_after_html, "20", 20)

    # 타 테넌트(seller2)와 본사는 아직 미적용 상태(30, hidden) 격리 유지
    s2_html = s2_client.get("/seller2/mall/admin").get_data(as_text=True)
    _assert_admin_discount_ui(s2_html, "30", None)
    _assert_admin_discount_ui(hq_client.get("/admin").get_data(as_text=True), "30", None)

    # 3) 본사 20% 일괄 할인 적용 -> DB 저장 및 GET /admin 재조회 시 유지
    rv_hq_disc = hq_client.post(
        "/api/admin/apply-discount",
        json={"discount_pct": 20},
        headers={"X-CSRF-Token": hq_csrf},
    )
    assert rv_hq_disc.status_code == 200, rv_hq_disc.get_data(as_text=True)
    assert rv_hq_disc.get_json()["discount_pct"] == 20
    assert mall_database.get_last_bulk_discount_pct() == 20

    hq_after_html = hq_client.get("/admin").get_data(as_text=True)
    _assert_admin_discount_ui(hq_after_html, "20", 20)
