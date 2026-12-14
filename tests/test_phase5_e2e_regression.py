# -*- coding: utf-8 -*-
"""
Phase 5 E2E 회귀 검증 테스트:
1. 홍보 홈(/) 비로그인 · 로그인(APPROVED / PENDING / SUSPENDED) 상태별 렌더링 및 링크 확인
   - 기존 공용 /portal, /overlay/studio 직접 링크 제거 확인
2. 구 중복 경로(/studio/admin/users -> 302 /admin, /api/studio/admin/* -> 410 Gone) 및
   루트 POST / 레거시 웹훅 폴백 폐지(410 Gone + /<tenant_slug>/obs/webhook 안내) 확인
3. 전체 흐름 E2E:
   홍보 가입(/auth/register) -> 관리자 로그인(/admin/login, platform_admin_sid) ->
   승인 및 자동 분양(/admin/api/users/<id>/approve) ->
   회원 전용 /<slug>/obs 및 /<slug>/mall 접속, 상품/주문 독립 동작 ->
   본사 6001 몰 무영향 확인
"""

import os
import shutil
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
def isolated_env(monkeypatch):
    tmp_dir = tempfile.mkdtemp(prefix="phase5_e2e_")
    obs_db_path = os.path.join(tmp_dir, "live_commerce.db")
    mall_db_path = os.path.join(tmp_dir, "shopping_mall.db")

    monkeypatch.setattr(database, "DB_PATH", obs_db_path)
    database.init_db(reset=True, db_path=obs_db_path)
    database.ensure_default_studio_admin()

    # 기본 관리자 비밀번호를 테스트용으로 고정 생성/확인
    admin_res = database.create_studio_user_by_admin(
        username="e2e_platform_admin",
        email="e2e_admin@example.com",
        password="AdminPassword123!",
        display_name="E2E플랫폼관리자",
        role="ADMIN",
        status="APPROVED",
    )
    assert admin_res.get("ok"), admin_res

    monkeypatch.setattr(mall_database, "MALL_DB_PATH", mall_db_path)
    mall_database.init_mall_db(db_path=mall_db_path, create_default_admin=True)

    monkeypatch.setattr(tenant_provisioning, "PROJECT_ROOT", tmp_dir)
    monkeypatch.setenv("MALL_PUBLIC_URL", "https://shop.hq-example.com")

    tenant_runtime._tenant_token_epochs.clear()
    tenant_runtime._tenant_stream_stopped.clear()
    tenant_runtime._tenant_runtime_states.clear()
    live_commerce_server._cached_tenant_cam_tokens.clear()
    live_commerce_server._cached_tenant_ov_tokens.clear()
    security_core.rate_limiter._hits.clear()

    live_commerce_server.app.config["TESTING"] = True
    mall_app_mod.app.config["TESTING"] = True
    try:
        yield tmp_dir
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _get_session_csrf(client, get_path: str) -> str:
    r = client.get(get_path)
    assert r.status_code == 200
    with client.session_transaction() as sess:
        tok = sess.get("_csrf_token") or ""
        if not tok:
            tok = security_core.get_csrf_token(sess)
    return tok


def _login_studio_user(client, username: str, password: str = "SellerPass123!"):
    csrf_tok = _get_session_csrf(client, "/auth/login")
    return client.post(
        "/auth/login",
        json={"login_id": username, "password": password, "csrf_token": csrf_tok},
        headers={"X-CSRF-Token": csrf_tok},
        follow_redirects=False,
    )


def test_promo_landing_hub_states_and_no_legacy_links(isolated_env):
    client = live_commerce_server.app.test_client()

    # 1) 비로그인 방문자: 서비스 소개 + /auth/register + /auth/login + mall_public_url, /portal 및 /overlay/studio 제거
    r_anon = client.get("/")
    assert r_anon.status_code == 200
    html_anon = r_anon.get_data(as_text=True)
    assert "/auth/register" in html_anon
    assert "/auth/login" in html_anon
    assert "https://shop.hq-example.com" in html_anon
    assert 'href="/portal"' not in html_anon
    assert 'href="/overlay/studio"' not in html_anon
    assert "/auth/login?next=/portal" not in html_anon

    # 테스트용 회원 생성 (PENDING -> APPROVED -> SUSPENDED 상태별 렌더링 검증)
    reg = database.create_studio_user(
        username="hubseller",
        email="hubseller@example.com",
        password="SellerPass123!",
        display_name="허브셀러",
        phone="010-2222-3333",
        tenant_slug="hub-shop",
        require_slug=True,
    )
    assert reg.get("ok"), reg
    uid = reg["user_id"]

    # 2) 로그인한 PENDING 회원
    r_login = _login_studio_user(client, "hubseller")
    assert r_login.status_code == 200
    r_pending = client.get("/")
    assert r_pending.status_code == 200
    html_pending = r_pending.get_data(as_text=True)
    assert "PENDING" in html_pending
    assert "/auth/pending" in html_pending
    assert "/hub-shop/obs" not in html_pending
    assert "/hub-shop/mall" not in html_pending

    # 3) 로그인한 APPROVED 회원
    prov = tenant_provisioning.approve_and_provision_user(uid, actor_id="e2e_platform_admin", base_dir=isolated_env)
    assert prov.get("ok"), prov
    r_approved = client.get("/")
    assert r_approved.status_code == 200
    html_approved = r_approved.get_data(as_text=True)
    assert "/hub-shop/obs" in html_approved
    assert "/hub-shop/mall" in html_approved
    assert 'href="/portal"' not in html_approved
    assert 'href="/overlay/studio"' not in html_approved

    # 4) 로그인한 SUSPENDED 회원
    susp = database.suspend_studio_user(user_id=uid, suspended_reason="운영 점검", actor_id="e2e_platform_admin")
    assert susp.get("ok"), susp
    r_susp = client.get("/")
    assert r_susp.status_code == 200
    html_susp = r_susp.get_data(as_text=True)
    assert "SUSPENDED" in html_susp
    assert "/auth/pending" in html_susp
    assert "/hub-shop/obs" not in html_susp
    assert "/hub-shop/mall" not in html_susp


def test_promo_landing_mobile_shell_and_no_dummy_alerts(isolated_env):
    client = live_commerce_server.app.test_client()

    # 1) 비로그인 상태 모바일 셸(.lb-mobile-shell) 검증
    r_anon = client.get("/")
    assert r_anon.status_code == 200
    html_anon = r_anon.get_data(as_text=True)
    assert 'class="ax-promo-desktop-shell"' in html_anon
    assert 'class="lb-mobile-shell"' in html_anon
    assert "alert(" not in html_anon

    mobile_anon = html_anon.split('class="lb-mobile-shell"', 1)[1]
    for expected in (
        "쉬운 라이브 쇼핑 시작하기",
        "1. 3곳 동시 방송",
        "2. 스마트폰 2대 연결",
        "3. AI 댓글 주문 정리",
        "4. 쇼핑몰 즉시 구매",
        "1. 가입 신청 및 승인",
        "2. 판매 상품·옵션 등록",
        "3. QR 카메라 연결 후 방송 시작",
        "별도의 방송 장비나 프로그램이 필요한가요?",
        "가입하면 바로 방송을 시작할 수 있나요?",
        "내 가게 상품과 고객 정보가 다른 곳과 섞이지 않나요?",
        "/auth/register",
        "/auth/login",
        "https://shop.hq-example.com",
    ):
        assert expected in mobile_anon, f"Missing in mobile shell: {expected}"

    # 2) APPROVED 회원 로그인 시 모바일 셸에 /<slug>/obs, /<slug>/mall, /auth/logout 노출
    reg = database.create_studio_user(
        username="mobileseller",
        email="mobileseller@example.com",
        password="SellerPass123!",
        display_name="모바일셀러",
        phone="010-3333-4444",
        tenant_slug="mobile-shop",
        require_slug=True,
    )
    assert reg.get("ok"), reg
    prov = tenant_provisioning.approve_and_provision_user(
        reg["user_id"], actor_id="e2e_platform_admin", base_dir=isolated_env
    )
    assert prov.get("ok"), prov

    r_login = _login_studio_user(client, "mobileseller")
    assert r_login.status_code == 200
    r_approved = client.get("/")
    assert r_approved.status_code == 200
    mobile_approved = r_approved.get_data(as_text=True).split('class="lb-mobile-shell"', 1)[1]
    assert "/mobile-shop/obs" in mobile_approved
    assert "/mobile-shop/mall" in mobile_approved
    assert "/auth/logout" in mobile_approved

    # 3) ADMIN 로그인 시 모바일 메뉴 바텀시트에 /admin 및 /auth/logout 노출
    admin_client = live_commerce_server.app.test_client()
    r_admin_login = _login_studio_user(admin_client, "e2e_platform_admin", password="AdminPassword123!")
    assert r_admin_login.status_code == 200
    r_admin_home = admin_client.get("/")
    assert r_admin_home.status_code == 200
    mobile_admin = r_admin_home.get_data(as_text=True).split('class="lb-mobile-shell"', 1)[1]
    assert 'href="/admin"' in mobile_admin
    assert "/auth/logout" in mobile_admin


def test_deprecated_routes_and_legacy_root_webhook_gone(isolated_env):
    client = live_commerce_server.app.test_client()

    # 1) 구 /studio/admin/users (GET) -> /admin 리다이렉트(302)
    r_old_admin = client.get("/studio/admin/users", follow_redirects=False)
    assert r_old_admin.status_code == 302
    assert r_old_admin.headers.get("Location", "").endswith("/admin")

    # 2) 구 /api/studio/admin/* -> 410 Gone
    for ep in (
        "/api/studio/admin/user-status",
        "/api/studio/admin/invite-code",
        "/api/studio/admin/invite-toggle",
    ):
        r_api = client.post(ep, json={"user_id": 1})
        assert r_api.status_code == 410, f"Expected 410 for {ep}, got {r_api.status_code}"
        body = r_api.get_json() or {}
        assert body.get("code") == "DEPRECATED_ENDPOINT"

    # 3) 루트 POST / 레거시 웹훅 폴백 폐지 -> 410 Gone + /<tenant_slug>/obs/webhook 안내
    r_root_post = client.post("/", json={"chatname": "test", "chatmessage": "hello"})
    assert r_root_post.status_code == 410
    body_post = r_root_post.get_json() or {}
    assert body_post.get("code") == "LEGACY_ROOT_WEBHOOK_DEPRECATED"
    assert "/<tenant_slug>/obs/webhook" in (body_post.get("message") or "")


def test_full_e2e_register_approve_tenant_isolation_and_hq_untouched(isolated_env):
    # 본사 6001 몰에 초기 상품 1건 등록 (분양 흐름 후 무영향 확인용)
    hq_prod = mall_database.create_mall_product({
        "num": 901,
        "name": "본사 공식 대표 상품",
        "price": 59000,
        "options": [{"color": "White", "size": "Free", "stock": 20}],
    })
    assert hq_prod.get("ok"), hq_prod

    seller_client = live_commerce_server.app.test_client()
    admin_client = live_commerce_server.app.test_client()
    buyer_client = live_commerce_server.app.test_client()
    hq_client = mall_app_mod.app.test_client()

    # 1) 홍보 가입 신청 (/auth/register)
    reg_csrf = _get_session_csrf(seller_client, "/auth/register")
    r_reg = seller_client.post(
        "/auth/register",
        json={
            "username": "e2eseller",
            "email": "e2eseller@example.com",
            "password": "SellerPassword123!",
            "password_confirm": "SellerPassword123!",
            "display_name": "이투이스토어",
            "phone": "010-5555-6666",
            "tenant_slug": "e2e-store",
            "csrf_token": reg_csrf,
        },
        headers={"X-CSRF-Token": reg_csrf},
    )
    assert r_reg.status_code == 200
    reg_json = r_reg.get_json() or {}
    assert reg_json.get("status") == "ok"
    assert reg_json.get("user_status") == "PENDING"
    seller_user = next((u for u in database.list_studio_users() if u.get("username") == "e2eseller"), None)
    assert seller_user is not None
    seller_uid = seller_user["id"]

    # 승인 전에는 분양 공간 미공개(비회원 404)
    assert buyer_client.get("/e2e-store/mall").status_code == 404
    assert buyer_client.get("/e2e-store/obs").status_code == 404

    # 2) 플랫폼 관리자 로그인 (/admin/login, platform_admin_sid 쿠키 발급)
    admin_login_csrf = _get_session_csrf(admin_client, "/admin/login")
    r_admin_login = admin_client.post(
        "/admin/login",
        json={"login_id": "e2e_platform_admin", "password": "AdminPassword123!"},
        headers={"X-CSRF-Token": admin_login_csrf},
    )
    assert r_admin_login.status_code == 200
    admin_login_json = r_admin_login.get_json() or {}
    assert admin_login_json.get("status") == "ok"
    admin_csrf = admin_login_json["csrf_token"]

    set_cookies = "\n".join(r_admin_login.headers.getlist("Set-Cookie"))
    assert "platform_admin_sid=" in set_cookies

    # 3) 관리자 승인 및 자동 분양 (/admin/api/users/<id>/approve)
    r_approve = admin_client.post(
        f"/admin/api/users/{seller_uid}/approve",
        json={},
        headers={"X-CSRF-Token": admin_csrf},
    )
    assert r_approve.status_code == 200, r_approve.get_data(as_text=True)
    app_json = r_approve.get_json() or {}
    assert app_json.get("ok") is True
    tenant_row = database.get_tenant_by_slug("e2e-store")
    assert tenant_row and tenant_row.get("status") == "APPROVED"

    # 4) 분양주 로그아웃 후 재로그인 -> 전용 /e2e-store/obs 및 /e2e-store/mall 접속 확인
    seller_client.get("/auth/logout")
    r_seller_login = _login_studio_user(seller_client, "e2eseller", "SellerPassword123!")
    assert r_seller_login.status_code == 200
    assert r_seller_login.get_json().get("redirect") == "/e2e-store/obs"

    r_obs = seller_client.get("/e2e-store/obs")
    assert r_obs.status_code == 200
    obs_html = r_obs.get_data(as_text=True)
    assert 'href="/e2e-store/mall"' in obs_html
    assert 'href="/e2e-store/mall/admin"' in obs_html
    r_mall = buyer_client.get("/e2e-store/mall")
    assert r_mall.status_code == 200

    # 5) 회원 전용 몰 상품 등록 및 주문 독립 동작 확인
    with mall_database.tenant_mall_db_context(tenant_row["mall_db_path"], tenant_slug="e2e-store"):
        t_prod = mall_database.create_mall_product({
            "num": 101,
            "name": "이투이 분양 전용 상품",
            "price": 29000,
            "options": [{"color": "Navy", "size": "M", "stock": 5}],
        })
        assert t_prod.get("ok"), t_prod

    r_t_catalog = buyer_client.get("/e2e-store/mall/api/catalog")
    assert r_t_catalog.status_code == 200
    t_names = [p["name"] for p in (r_t_catalog.get_json() or {}).get("products", [])]
    assert "이투이 분양 전용 상품" in t_names
    assert "본사 공식 대표 상품" not in t_names

    # 구매자가 분양 몰에서 주문 생성 (CSRF 토큰 포함)
    r_checkout_page = buyer_client.get("/e2e-store/mall/checkout")
    assert r_checkout_page.status_code == 200
    with buyer_client.session_transaction() as bsess:
        b_csrf = bsess.get("_csrf_token") or security_core.get_csrf_token(bsess)

    r_order = buyer_client.post(
        "/e2e-store/mall/api/orders/create",
        json={
            "buyer_name": "김구매",
            "buyer_phone": "010-7777-8888",
            "buyer_email": "buyer@example.com",
            "zipcode": "06234",
            "address": "서울시 강남구 테헤란로 1",
            "address_detail": "101호",
            "lookup_password": "OrderPass123!",
            "payment_method": "BANK_TRANSFER",
            "source_page": "CART_CHECKOUT",
            "items": [{"num": 101, "color": "Navy", "size": "M", "quantity": 1}],
        },
        headers={"X-CSRF-Token": b_csrf},
    )
    assert r_order.status_code in (200, 201), r_order.get_data(as_text=True)
    order_json = r_order.get_json() or {}
    assert order_json.get("status") == "ok"
    created_order_code = (order_json.get("order") or {}).get("order_code") or order_json.get("order_code")
    assert created_order_code

    # 6) 본사 6001 몰 무영향 확인 (본사 몰 카탈로그·주문 원장에 분양 데이터 미유입)
    r_hq_catalog = hq_client.get("/api/catalog")
    assert r_hq_catalog.status_code == 200
    hq_names = [p["name"] for p in (r_hq_catalog.get_json() or {}).get("products", [])]
    assert "본사 공식 대표 상품" in hq_names
    assert "이투이 분양 전용 상품" not in hq_names

    assert not mall_database.get_mall_order_by_code(created_order_code)
    with mall_database.tenant_mall_db_context(tenant_row["mall_db_path"], tenant_slug="e2e-store"):
        assert len(mall_database.get_mall_order_by_code(created_order_code)) > 0


def test_approved_tenant_legacy_obs_redirects_and_studio_mall_link(isolated_env):
    """승인된 분양 회원이 구 스튜디오 경로로 접속 시 본인 /<slug>/obs*로 302 리다이렉트되고,
    /<slug>/obs/studio의 #studioCloudMallLink가 /<slug>/mall/live로 연결되는지 검증한다."""
    seller_client = live_commerce_server.app.test_client()
    admin_client = live_commerce_server.app.test_client()

    reg = database.create_studio_user(
        username="obslinkseller",
        email="obslinkseller@example.com",
        password="SellerPassword123!",
        display_name="링크셀러",
        phone="010-5555-6666",
        tenant_slug="link-store",
    )
    assert reg.get("ok"), reg
    uid = reg["user_id"]

    admin_login_csrf = _get_session_csrf(admin_client, "/admin/login")
    r_admin_login = admin_client.post(
        "/admin/login",
        json={"login_id": "e2e_platform_admin", "password": "AdminPassword123!"},
        headers={"X-CSRF-Token": admin_login_csrf},
    )
    assert r_admin_login.status_code == 200
    admin_csrf = r_admin_login.get_json()["csrf_token"]
    r_approve = admin_client.post(
        f"/admin/api/users/{uid}/approve",
        json={},
        headers={"X-CSRF-Token": admin_csrf},
    )
    assert r_approve.status_code == 200, r_approve.get_data(as_text=True)

    r_login = _login_studio_user(seller_client, "obslinkseller", "SellerPassword123!")
    assert r_login.status_code == 200
    assert r_login.get_json().get("redirect") == "/link-store/obs"

    # 구 스튜디오 경로 접근 시 본인 /link-store/obs*로 302 리다이렉트(쿼리스트링 보존)
    r_portal = seller_client.get("/portal?from=legacy", follow_redirects=False)
    assert r_portal.status_code == 302
    assert r_portal.headers["Location"].endswith("/link-store/obs?from=legacy")

    r_overlay_studio = seller_client.get("/overlay/studio?tab=products", follow_redirects=False)
    assert r_overlay_studio.status_code == 302
    assert r_overlay_studio.headers["Location"].endswith("/link-store/obs/studio?tab=products")

    r_broadcast = seller_client.get("/broadcast", follow_redirects=False)
    assert r_broadcast.status_code == 302
    assert r_broadcast.headers["Location"].endswith("/link-store/obs/broadcast")

    # /link-store/obs/studio 렌더링 HTML의 #studioCloudMallLink 검증
    r_studio = seller_client.get("/link-store/obs/studio")
    assert r_studio.status_code == 200
    studio_html = r_studio.get_data(as_text=True)
    assert 'id="studioCloudMallLink" href="/link-store/mall/live"' in studio_html
    assert 'id="studioCloudMallLink" href="http://127.0.0.1:6001/live"' not in studio_html
    assert 'id="studioCloudMallLink" href="https://shop.hq-example.com/live"' not in studio_html
    assert '<meta name="mall-base-url" content="/link-store/mall">' in studio_html
    assert 'var m="/link-store/mall"' in studio_html
    assert 'window.__MALL_BASE_URL__=m' in studio_html

