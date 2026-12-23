# -*- coding: utf-8 -*-
"""
홍보 홈페이지(/) 공개 접근, 비로그인 접근 차단(/portal 302),
통합 GNB 헤더(📡 OBS 스튜디오 6개 중심 메뉴, 우측 유틸리티 분리, 모바일 드로어, #4f46e5 active) 검증 테스트.
"""

import os
import re
import shutil
import sys
import tempfile

import database
import live_commerce_server
import mall_database
import tenant_provisioning
import tenant_runtime

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass


TEST_PAGES = [
    ("/inventory", "inventory", "📦 재고 관리"),
    ("/cs", "cs", "💬 CS 관리"),
    ("/analytics", "analytics", "📊 판매량 분석"),
]

MENU_ITEMS = [
    "📡 OBS 스튜디오",
    "📱 쇼호스트 뷰",
    "📲 모바일 호스트",
    "📦 재고 관리",
    "💬 CS 관리",
    "📊 판매량 분석",
]


def _extract_gnb_nav(html: str) -> str:
    m = re.search(r'<nav\b[^>]*class="[^"]*\bgnb\b[^"]*"[^>]*>.*?</nav>', html, re.S)
    assert m, "<nav class='gnb'> 블록을 찾을 수 없음"
    return m.group(0)


def _setup_isolated_admin():
    tmp_dir = tempfile.mkdtemp(prefix="test_gnb_")
    orig_obs_db = database.DB_PATH
    orig_mall_db = mall_database.MALL_DB_PATH
    orig_proj_root = tenant_provisioning.PROJECT_ROOT
    orig_testing = live_commerce_server.app.config.get("TESTING", False)

    obs_db_path = os.path.join(tmp_dir, "live_commerce.db")
    mall_db_path = os.path.join(tmp_dir, "shopping_mall.db")
    database.DB_PATH = obs_db_path
    database.init_db(reset=True, db_path=obs_db_path)
    database.ensure_default_studio_admin()
    res = database.create_studio_user_by_admin(
        username="gnb_test_admin",
        email="gnb_test_admin@example.com",
        password="AdminPassword123!",
        display_name="GNB관리자",
        role="ADMIN",
        status="APPROVED",
    )
    assert res.get("ok"), res

    # 관리자 배지 카운트 검증용 PENDING 회원 1명 생성
    pending_res = database.create_studio_user(
        username="gnb_pending_user",
        email="gnb_pending_user@example.com",
        password="PendingPassword123!",
        display_name="대기회원",
        phone="010-9999-8888",
        tenant_slug="gnb-pending-shop",
        require_slug=True,
    )
    assert pending_res.get("ok"), pending_res

    mall_database.MALL_DB_PATH = mall_db_path
    mall_database.init_mall_db(db_path=mall_db_path, create_default_admin=True)
    tenant_provisioning.PROJECT_ROOT = tmp_dir
    tenant_runtime._tenant_token_epochs.clear()
    tenant_runtime._tenant_stream_stopped.clear()
    live_commerce_server.app.config["TESTING"] = True

    def cleanup():
        database.DB_PATH = orig_obs_db
        mall_database.MALL_DB_PATH = orig_mall_db
        tenant_provisioning.PROJECT_ROOT = orig_proj_root
        live_commerce_server.app.config["TESTING"] = orig_testing
        shutil.rmtree(tmp_dir, ignore_errors=True)

    return database.get_studio_user_by_id(res["user_id"]), tmp_dir, cleanup


def test_public_home_and_unauthenticated_portal_redirect():
    _, _, cleanup = _setup_isolated_admin()
    try:
        with live_commerce_server.app.test_client() as client:
            promo_resp = client.get("/")
            promo_html = promo_resp.get_data(as_text=True)
            assert promo_resp.status_code == 200
            assert "Live" in promo_html and "Bridge" in promo_html
            assert "① 서비스 소개" in promo_html
            assert "② 쇼핑몰 구경하기" in promo_html
            assert "③ 내 방송실" in promo_html

            unauth_portal = client.get("/portal", follow_redirects=False)
            assert unauth_portal.status_code == 302
            assert "/auth/login" in (unauth_portal.headers.get("Location") or "")
    finally:
        cleanup()


def test_consolidated_gnb_menu_and_active_tabs():
    admin_user, tmp_dir, cleanup = _setup_isolated_admin()
    try:
        with live_commerce_server.app.test_client() as client:
            with client.session_transaction() as sess:
                sess["studio_user_id"] = admin_user["id"]
                sess["studio_role"] = admin_user["role"]
                sess["studio_username"] = admin_user["username"]
                sess["studio_tenant_slug"] = ""

            # 1) /portal GNB 계약 검증 (로고 -> /portal, 홍보홈/메인포털 제거, 6개 메뉴 + 우측 유틸 + 드로어 + Astryx #4f46e5)
            portal_resp = client.get("/portal")
            assert portal_resp.status_code == 200, f"[/portal] status={portal_resp.status_code}"
            portal_html = portal_resp.get_data(as_text=True)
            portal_nav = _extract_gnb_nav(portal_html)

            assert '<a href="/portal" class="brand-logo"' in portal_nav
            assert "🌐 홍보 홈" not in portal_nav
            assert "🏢 메인 포털" not in portal_nav
            assert "📡 통합 방송·OBS 스튜디오" not in portal_nav

            missing_portal_menus = [m for m in MENU_ITEMS if m not in portal_nav]
            assert not missing_portal_menus, f"[/portal] 누락된 GNB 메뉴: {missing_portal_menus}"

            for marker in (
                'id="gnbMobileHostLink"',
                'id="gnbMobileMenuBtn"',
                'id="gnbMobileDrawer"',
                'class="gnb-utils"',
                "🛍️ 쇼핑몰",
                "🛡️ 관리자",
                "로그아웃",
            ):
                assert marker in portal_nav, f"[/portal] GNB 필수 마커 누락: {marker}"

            # ADMIN 승인 대기 회원 배지(1명) 표시 확인
            assert re.search(r'href="/admin"[^>]*>.*?🛡️ 관리자.*?\b1\b', portal_nav, re.S), (
                "[/portal] 관리자 승인 대기 배지(1) 누락"
            )

            # Astryx Indigo 활성 스타일(#4f46e5) 및 .gnb overflow-x: auto 제거 확인
            assert "#4f46e5" in portal_html, "[/portal] Astryx Indigo(#4f46e5) active 규칙 누락"
            assert not re.search(r'\.gnb\s*\{[^}]*overflow-x\s*:\s*auto', portal_html, re.I), (
                "[/portal] .gnb CSS에 overflow-x: auto 가 남아 있음"
            )

            # 2) 서브페이지(/inventory, /cs, /analytics) GNB 및 활성 탭 매칭 검증
            for url, _expected_tab, tab_label in TEST_PAGES:
                resp = client.get(url)
                assert resp.status_code == 200, f"[{url}] status={resp.status_code}"
                html = resp.get_data(as_text=True)
                nav_html = _extract_gnb_nav(html)

                assert "🌐 홍보 홈" not in nav_html, f"[{url}] 홍보 홈 메뉴 잔존"
                assert "🏢 메인 포털" not in nav_html, f"[{url}] 메인 포털 메뉴 잔존"

                missing_menus = [m for m in MENU_ITEMS if m not in nav_html]
                assert not missing_menus, f"[{url}] 누락된 메뉴: {missing_menus}"

                # 중복 분리 메뉴 제거 및 단일 /live-studio 링크 확인
                assert 'href="/live-studio"' in nav_html, f"[{url}] 통합 스튜디오 링크 누락"
                assert "🖥️ OBS 오버레이" not in nav_html, f"[{url}] 구 분리 OBS 메뉴 잔존"
                assert "📡 웹방송 관제탑" not in nav_html, f"[{url}] 구 분리 관제탑 메뉴 잔존"

                pattern = rf'class="nav-item active"[^>]*>\s*{re.escape(tab_label)}'
                assert re.search(pattern, nav_html), f"[{url}] 활성 탭 매칭 실패 (기대: {tab_label})"

        # 3) 테넌트 세션: 로고 /<slug>/obs, 유틸 내 쇼핑몰·몰 관리자·로그아웃 (관리자 버튼 미노출)
        t_res = database.create_studio_user(
            username="gnb_tenant_owner",
            email="gnb_tenant_owner@example.com",
            password="SellerPassword123!",
            display_name="GNB분양주",
            phone="010-1111-2222",
            tenant_slug="gnb-shop",
            require_slug=True,
        )
        assert t_res.get("ok"), t_res
        prov = tenant_provisioning.provision_tenant_for_user(t_res["user_id"], base_dir=tmp_dir)
        assert prov.get("ok"), prov
        tenant_user = database.get_studio_user_by_id(t_res["user_id"])

        with live_commerce_server.app.test_client() as t_client:
            with t_client.session_transaction() as sess:
                sess["studio_user_id"] = tenant_user["id"]
                sess["studio_role"] = tenant_user["role"]
                sess["studio_username"] = tenant_user["username"]
                sess["studio_tenant_slug"] = tenant_user["tenant_slug"]

            t_resp = t_client.get("/gnb-shop/obs/portal")
            assert t_resp.status_code == 200
            t_nav = _extract_gnb_nav(t_resp.get_data(as_text=True))
            assert '<a href="/gnb-shop/obs" class="brand-logo"' in t_nav
            assert 'href="/gnb-shop/obs/live-studio"' in t_nav
            assert "🛍️ 내 쇼핑몰" in t_nav
            assert "⚙️ 몰 관리자" in t_nav
            assert "로그아웃" in t_nav
            assert "🛡️ 관리자" not in t_nav
    finally:
        cleanup()


if __name__ == "__main__":
    test_public_home_and_unauthenticated_portal_redirect()
    print("✅ [/] 공개 홍보 홈 및 [/portal] 비로그인 차단 검증 완료")
    test_consolidated_gnb_menu_and_active_tabs()
    print("🎉 통합 GNB 헤더(📡 OBS 스튜디오 · 우측 유틸 · 모바일 드로어 · #4f46e5) 검증 100% 완료!")
