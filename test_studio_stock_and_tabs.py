# -*- coding: utf-8 -*-
"""
통합 OBS 스튜디오 메뉴 한줄 정렬 & 실시간 재고 연동 상품 핀 검증 테스트:
1. /api/products API 200 OK 및 total_stock / options 반환 검증
2. /overlay/studio 및 unified_studio.css 탭 메뉴 한줄 정렬(white-space: nowrap !important, repeat(4, 1fr)) 및 재고 상세 카드 마크업 검증
3. /api/overlay/pin-product 연동 및 /api/overlay/data 실시간 반영 검증
"""

import os
import re
import shutil
import sys
import tempfile
import threading
from contextlib import contextmanager

import pytest
import requests
from werkzeug.serving import make_server

import database
import live_commerce_server
import mall_database
import security_core
import tenant_runtime

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass


@contextmanager
def _managed_studio_client():
    env_url = (os.environ.get("TEST_BASE_URL") or "").strip().rstrip("/")
    tmp_dir = None
    server = None
    orig_obs_db = database.DB_PATH
    orig_mall_db = mall_database.MALL_DB_PATH
    orig_testing = live_commerce_server.app.config.get("TESTING", False)

    username = os.environ.get("TEST_STUDIO_USERNAME") or "stock_tabs_admin"
    password = os.environ.get("TEST_STUDIO_PASSWORD") or "AdminPassword123!"

    if not env_url:
        tmp_dir = tempfile.mkdtemp(prefix="stock_tabs_test_")
        obs_db_path = os.path.join(tmp_dir, "live_commerce.db")
        mall_db_path = os.path.join(tmp_dir, "shopping_mall.db")
        database.DB_PATH = obs_db_path
        database.init_db(reset=True, db_path=obs_db_path)
        database.ensure_default_studio_admin()
        res = database.create_studio_user_by_admin(
            username=username,
            email=f"{username}@example.com",
            password=password,
            display_name="재고탭테스터",
            role="ADMIN",
            status="APPROVED",
        )
        assert res.get("ok"), res
        database.add_product({
            "num": 1,
            "name": "테스트 라운드 니트",
            "price": 39000,
            "consumer_price": 49000,
            "options": [
                {"color": "아이보리", "size": "FREE", "stock": 18},
                {"color": "네이비", "size": "FREE", "stock": 12},
            ],
            "specs": "아크릴 혼방 / FREE",
        })

        mall_database.MALL_DB_PATH = mall_db_path
        mall_database.init_mall_db(db_path=mall_db_path, create_default_admin=True)
        tenant_runtime._tenant_token_epochs.clear()
        tenant_runtime._tenant_stream_stopped.clear()
        security_core.rate_limiter._hits.clear()
        live_commerce_server.app.config["TESTING"] = True

        server = make_server("127.0.0.1", 0, live_commerce_server.app, threaded=True)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base_url = f"http://127.0.0.1:{server.server_port}"
    else:
        base_url = env_url

    session = requests.Session()
    try:
        login_page = session.get(f"{base_url}/auth/login", timeout=5)
        m = re.search(r'<meta\s+name=["\']csrf-token["\']\s+content=["\']([^"\']*)["\']', login_page.text)
        csrf_tok = m.group(1) if m else ""
        login_resp = session.post(
            f"{base_url}/auth/login",
            json={"login_id": username, "password": password, "csrf_token": csrf_tok},
            headers={"X-CSRF-Token": csrf_tok},
            timeout=5,
        )
        assert login_resp.status_code in (200, 302), f"로그인 실패: {login_resp.status_code}"

        portal_page = session.get(f"{base_url}/portal", timeout=5)
        m2 = re.search(r'<meta\s+name=["\']csrf-token["\']\s+content=["\']([^"\']*)["\']', portal_page.text)
        api_csrf = m2.group(1) if m2 else csrf_tok

        yield base_url, session, api_csrf
    finally:
        session.close()
        if server is not None:
            server.shutdown()
            server.server_close()
        if tmp_dir is not None:
            database.DB_PATH = orig_obs_db
            mall_database.MALL_DB_PATH = orig_mall_db
            live_commerce_server.app.config["TESTING"] = orig_testing
            shutil.rmtree(tmp_dir, ignore_errors=True)


@pytest.fixture(scope="module")
def studio_ctx():
    with _managed_studio_client() as ctx:
        yield ctx


def test_api_products(studio_ctx):
    base_url, session, _ = studio_ctx
    res = session.get(f"{base_url}/api/products", timeout=5)
    assert res.status_code == 200, f"Expected 200, got {res.status_code}"
    data = res.json()
    assert data["status"] == "ok", "FAIL: status not ok"
    products = data.get("products", [])
    assert len(products) > 0, "FAIL: 등록된 상품이 0개입니다."
    p = products[0]
    for field in ("num", "name", "price", "total_stock", "options"):
        assert field in p, f"FAIL: 상품 필드({field}) 누락"


def test_studio_tabs_and_stock_markup(studio_ctx):
    base_url, session, _ = studio_ctx
    res = session.get(f"{base_url}/overlay/studio", timeout=5)
    assert res.status_code == 200, f"Expected 200, got {res.status_code}"
    html = res.text

    assert "/static/css/unified_studio.css" in html, "FAIL: unified_studio.css 링크 누락"
    assert "studio-tabs" in html, "FAIL: .studio-tabs 마크업 누락"
    assert "selectedProductStockCard" in html, "FAIL: selectedProductStockCard 누락"
    assert "stockCardTotalTag" in html, "FAIL: stockCardTotalTag 누락"
    assert "stockCardOptionsList" in html, "FAIL: stockCardOptionsList 누락"
    assert "onProductSelectChange" in html, "FAIL: onProductSelectChange 핸들러 누락"

    css_res = session.get(f"{base_url}/static/css/unified_studio.css", timeout=5)
    assert css_res.status_code == 200, f"unified_studio.css GET failed: {css_res.status_code}"
    css_text = css_res.text
    assert "white-space: nowrap !important" in css_text, "FAIL: tab-btn에 white-space: nowrap !important 누락"
    assert "repeat(4, 1fr)" in css_text, "FAIL: studio-tabs에 repeat(4, 1fr) 누락"


def test_pin_product_integration(studio_ctx):
    base_url, session, csrf_tok = studio_ctx
    pin_res = session.post(
        f"{base_url}/api/overlay/pin-product",
        json={"product_num": 1},
        headers={"X-CSRF-Token": csrf_tok},
        timeout=5,
    )
    assert pin_res.status_code == 200
    pin_data = pin_res.json()
    assert pin_data["pinned_product_num"] == 1

    data_res = session.get(f"{base_url}/api/overlay/data", timeout=5)
    assert data_res.status_code == 200
    overlay_data = data_res.json()
    p = overlay_data.get("pinned_product")
    assert p is not None, "FAIL: pinned_product가 None입니다."
    assert p.get("num") == 1, "FAIL: 핀 상품 번호 불일치"


if __name__ == "__main__":
    with _managed_studio_client() as ctx:
        test_api_products(ctx)
        test_studio_tabs_and_stock_markup(ctx)
        test_pin_product_integration(ctx)
    print("\n========================================================")
    print("🎉 ALL UNIFIED STUDIO STOCK & SINGLE-LINE TABS TESTS PASSED 100%!")
    print("========================================================")
