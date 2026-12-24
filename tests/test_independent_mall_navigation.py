# -*- coding: utf-8 -*-
"""
독립 분양 쇼핑몰 네비게이션 및 분양주 관리자 자동 생성 검증 테스트:
1. /<slug>/mall 주요 페이지 렌더링 시 루트 이탈 링크(href="/live", action="/auth/login" 등) 부재 및 /<slug>/mall/... 프리픽스 검증
2. 3xx 리다이렉트 응답의 Location 헤더가 /<slug>/mall/... 프리픽스를 유지하는지 검증
3. 분양주 계정(이메일+비밀번호) 자동 생성 및 /<slug>/mall/admin 로그인 → 상품 등록 → /<slug>/mall 노출 및 본사 DB 미노출 검증
"""

import os
import re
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
import tenant_provisioning
import tenant_runtime


_ROOT_ATTR_RE = re.compile(r"""(?:href|action)=["'](/[^"']*)["']""", re.IGNORECASE)


def _extract_csrf_token(html: str) -> str:
    m = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
    if m:
        return m.group(1)
    m2 = re.search(r'<meta\s+name="csrf-token"\s+content="([^"]+)"', html)
    return m2.group(1) if m2 else ""


def _find_root_escaping_attrs(html: str, mall_base: str) -> list[str]:
    bad: list[str] = []
    for m in _ROOT_ATTR_RE.finditer(html):
        val = m.group(1)
        if val.startswith("//"):
            continue
        if val == "/static" or val.startswith("/static/"):
            continue
        if val == mall_base or val.startswith(mall_base + "/") or val.startswith(mall_base + "?"):
            continue
        bad.append(m.group(0))
    return bad


@pytest.fixture
def isolated_env(monkeypatch):
    tmp_dir = tempfile.mkdtemp(prefix="indep_mall_nav_")
    obs_db_path = os.path.join(tmp_dir, "live_commerce.db")
    mall_db_path = os.path.join(tmp_dir, "shopping_mall.db")

    monkeypatch.setattr(database, "DB_PATH", obs_db_path)
    database.init_db(reset=True, db_path=obs_db_path)
    database.ensure_default_studio_admin()

    monkeypatch.setattr(mall_database, "MALL_DB_PATH", mall_db_path)
    mall_database.init_mall_db(db_path=mall_db_path, create_default_admin=True)

    tenant_runtime._tenant_token_epochs.clear()
    tenant_runtime._tenant_stream_stopped.clear()
    live_commerce_server._cached_tenant_cam_tokens.clear()
    live_commerce_server._cached_tenant_ov_tokens.clear()

    live_commerce_server.app.config["TESTING"] = True
    try:
        yield tmp_dir
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _provision_owner(slug: str, username: str, email: str, password: str, base_dir: str) -> dict:
    res = database.create_studio_user(
        username=username,
        email=email,
        password=password,
        display_name=f"브랜드 {slug}",
        phone="010-2222-3333",
        tenant_slug=slug,
        require_slug=True,
    )
    assert res.get("ok"), res
    uid = res.get("user_id") or (res.get("user") or {}).get("id")
    prov = tenant_provisioning.provision_tenant_for_user(uid, base_dir=base_dir)
    assert prov.get("ok"), prov
    return prov


def test_tenant_mall_pages_preserve_mall_base_url_and_have_no_root_leaks(isolated_env):
    slug = "sukman"
    mall_base = f"/{slug}/mall"
    owner_email = "sukman@naver.com"
    owner_pw = "SukmanPass123!"
    _provision_owner(slug, "sukman", owner_email, owner_pw, isolated_env)

    client = live_commerce_server.app.test_client()

    # 1. 비로그인 상태에서 접근 가능한 주요 페이지 검증
    public_pages = [
        f"{mall_base}",
        f"{mall_base}/",
        f"{mall_base}/cart",
        f"{mall_base}/orders",
        f"{mall_base}/cs",
        f"{mall_base}/wishlist",
        f"{mall_base}/auth/login",
        f"{mall_base}/auth/register",
        f"{mall_base}/auth/forgot-password",
        f"{mall_base}/auth/reset-password",
        f"{mall_base}/policy/terms",
    ]
    for url in public_pages:
        resp = client.get(url)
        assert resp.status_code == 200, f"{url} returned {resp.status_code}"
        html = resp.get_data(as_text=True)
        leaks = _find_root_escaping_attrs(html, mall_base)
        assert not leaks, f"{url} has root-escaping attrs: {leaks}"
        assert f'href="{mall_base}' in html, f"{url} missing prefixed nav links"

    # 1-b. /live 비방송 시 3xx 리다이렉트가 /<slug>/mall/ 로 유지되는지 검증 후, 방송중 상태에서 /live 200 검증
    live_off_resp = client.get(f"{mall_base}/live", follow_redirects=False)
    assert 300 <= live_off_resp.status_code < 400
    assert live_off_resp.headers.get("Location", "").startswith(mall_base)

    prov = database.get_tenant_by_slug(slug)
    conn = mall_database.get_connection(db_path=prov["mall_db_path"])
    try:
        conn.execute(
            "INSERT OR REPLACE INTO mall_live_state (key, value, updated_at) VALUES ('is_live', 'true', '2026-12-14 00:00:00')"
        )
        conn.commit()
    finally:
        conn.close()
    live_on_resp = client.get(f"{mall_base}/live")
    assert live_on_resp.status_code == 200
    live_leaks = _find_root_escaping_attrs(live_on_resp.get_data(as_text=True), mall_base)
    assert not live_leaks, f"{mall_base}/live has root-escaping attrs: {live_leaks}"

    # 2. 비로그인 상태에서 보호 페이지 접근 시 3xx 리다이렉트 Location 프리픽스 검증
    for protected_path in ("/admin", "/mypage"):
        resp = client.get(f"{mall_base}{protected_path}", follow_redirects=False)
        assert 300 <= resp.status_code < 400, f"{protected_path} did not redirect: {resp.status_code}"
        loc = resp.headers.get("Location", "")
        assert loc.startswith(f"{mall_base}/auth/login"), f"Unexpected redirect Location: {loc}"


def test_tenant_owner_auto_admin_login_and_product_isolation(isolated_env):
    slug = "sukman"
    mall_base = f"/{slug}/mall"
    owner_email = "sukman@naver.com"
    owner_pw = "SukmanPass123!"
    prov = _provision_owner(slug, "sukman", owner_email, owner_pw, isolated_env)
    tenant_mall_db = prov["tenant"]["mall_db_path"]

    # 1. 테넌트 mall.db에 분양주 ADMIN 계정이 자동 생성되었는지 확인
    conn = mall_database.get_connection(db_path=tenant_mall_db)
    try:
        row = conn.execute("SELECT email, role, is_active FROM mall_users WHERE email = ?", (owner_email,)).fetchone()
        assert row is not None, "Tenant owner mall_users row was not created"
        assert row["role"] == "ADMIN"
        assert row["is_active"] == 1
    finally:
        conn.close()

    client = live_commerce_server.app.test_client()

    # 2. 분양주 이메일 + 비밀번호로 /<slug>/mall/auth/login 로그인
    login_page = client.get(f"{mall_base}/auth/login?next={mall_base}/admin")
    assert login_page.status_code == 200
    csrf_tok = _extract_csrf_token(login_page.get_data(as_text=True))
    assert csrf_tok

    login_resp = client.post(
        f"{mall_base}/auth/login",
        data={
            "csrf_token": csrf_tok,
            "email": owner_email,
            "password": owner_pw,
            "next": f"{mall_base}/admin",
        },
        follow_redirects=False,
    )
    assert 300 <= login_resp.status_code < 400
    assert login_resp.headers.get("Location", "").startswith(f"{mall_base}/admin")

    # 3. /<slug>/mall/admin 페이지 정상 렌더링 및 루트 이탈 링크 부재 검증
    admin_resp = client.get(f"{mall_base}/admin")
    assert admin_resp.status_code == 200
    admin_html = admin_resp.get_data(as_text=True)
    leaks = _find_root_escaping_attrs(admin_html, mall_base)
    assert not leaks, f"/admin has root-escaping attrs: {leaks}"

    # 4. /<slug>/mall/api/admin/products/add 로 상품 등록
    admin_csrf = _extract_csrf_token(admin_html) or csrf_tok
    prod_name = "석만 전용 독립 몰 특가 상품"
    add_resp = client.post(
        f"{mall_base}/api/admin/products/add",
        json={
            "name": prod_name,
            "category": "FASHION",
            "consumer_price": 50000,
            "price": 39000,
            "live_price": 35000,
            "options": [{"color": "블랙", "size": "FREE", "stock": 20}],
        },
        headers={"X-CSRF-Token": admin_csrf},
    )
    assert add_resp.status_code == 200, add_resp.get_data(as_text=True)
    add_data = add_resp.get_json()
    assert add_data.get("status") == "ok", add_data

    # 5. /<slug>/mall 홈에는 노출되고, 본사 shopping_mall.db에는 미노출 검증
    tenant_home = client.get(f"{mall_base}/")
    assert tenant_home.status_code == 200
    assert prod_name in tenant_home.get_data(as_text=True)

    hq_prods = mall_database.get_all_mall_products()
    assert all(p.get("name") != prod_name for p in hq_prods), "Tenant product leaked into HQ DB"


def test_studio_session_auto_enters_tenant_mall_admin_with_isolation_and_logout(isolated_env):
    """스튜디오 로그인된 분양주(및 플랫폼 ADMIN)는 별도 로그인 없이 /<slug>/mall/admin 자동 진입,
    타 테넌트·비로그인·로그아웃 후에는 즉시 차단되는지 검증합니다."""
    client = live_commerce_server.app.test_client()
    slug_a = "sso-shop-a"
    slug_b = "sso-shop-b"

    _provision_owner(slug_a, "sso_owner_a", "sso_owner_a@example.com", "OwnerAPass123!", isolated_env)
    _provision_owner(slug_b, "sso_owner_b", "sso_owner_b@example.com", "OwnerBPass123!", isolated_env)

    # 1. 비로그인 상태에서는 /<slug>/mall/admin -> 302 로그인 리다이렉트
    unauth = client.get(f"/{slug_a}/mall/admin", follow_redirects=False)
    assert unauth.status_code == 302
    assert f"/{slug_a}/mall/auth/login" in (unauth.headers.get("Location") or "")

    # 2. 분양주 A 스튜디오 로그인 (/auth/login) -> 별도 몰 로그인 없이 /{slug_a}/mall/admin 즉시 200 진입
    login_page = client.get("/auth/login")
    studio_csrf = _extract_csrf_token(login_page.get_data(as_text=True))
    studio_login = client.post(
        "/auth/login",
        json={"login_id": "sso_owner_a", "password": "OwnerAPass123!", "csrf_token": studio_csrf},
        headers={"X-CSRF-Token": studio_csrf},
    )
    assert studio_login.status_code == 200, studio_login.get_data(as_text=True)

    admin_a = client.get(f"/{slug_a}/mall/admin", follow_redirects=False)
    assert admin_a.status_code == 200, admin_a.get_data(as_text=True)
    admin_a_html = admin_a.get_data(as_text=True)
    assert "스토어 설정" in admin_a_html

    # 3. 자동 발급된 테넌트 몰 관리자 세션 + CSRF로 상품 등록 성공
    mall_csrf = _extract_csrf_token(admin_a_html)
    assert mall_csrf
    add_resp = client.post(
        f"/{slug_a}/mall/api/admin/products/add",
        json={
            "name": "SSO 자동 진입 등록 상품",
            "category": "FASHION",
            "consumer_price": 30000,
            "price": 25000,
            "live_price": 22000,
            "options": [{"color": "화이트", "size": "FREE", "stock": 10}],
        },
        headers={"X-CSRF-Token": mall_csrf},
    )
    assert add_resp.status_code == 200, add_resp.get_data(as_text=True)

    # 4. 분양주 A 세션으로 타 테넌트 B(/{slug_b}/mall/admin) 접근 시 차단 (302)
    cross_b = client.get(f"/{slug_b}/mall/admin", follow_redirects=False)
    assert cross_b.status_code == 302
    assert f"/{slug_b}/mall/auth/login" in (cross_b.headers.get("Location") or "")

    # 5. 스튜디오 로그아웃 후에는 /{slug_a}/mall/admin 세션도 즉시 해제 (302)
    client.get("/auth/logout", follow_redirects=False)
    after_logout = client.get(f"/{slug_a}/mall/admin", follow_redirects=False)
    assert after_logout.status_code == 302
    assert f"/{slug_a}/mall/auth/login" in (after_logout.headers.get("Location") or "")

    # 6. 플랫폼 ADMIN 스튜디오 로그인 시 분양주 A 몰 관리자 자동 진입 허용 (200)
    admin_reg = database.create_studio_user_by_admin(
        username="sso_platform_admin",
        email="sso_platform_admin@example.com",
        password="PlatformAdminPass123!",
        display_name="플랫폼관리자",
        role="ADMIN",
        status="APPROVED",
    )
    assert admin_reg.get("ok"), admin_reg
    login_page2 = client.get("/auth/login")
    studio_csrf2 = _extract_csrf_token(login_page2.get_data(as_text=True))
    admin_login = client.post(
        "/auth/login",
        json={"login_id": "sso_platform_admin", "password": "PlatformAdminPass123!", "csrf_token": studio_csrf2},
        headers={"X-CSRF-Token": studio_csrf2},
    )
    assert admin_login.status_code == 200
    admin_via_platform = client.get(f"/{slug_a}/mall/admin", follow_redirects=False)
    assert admin_via_platform.status_code == 200
