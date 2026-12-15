# -*- coding: utf-8 -*-
"""
홍보 홈페이지(/) 공개 접근, 비로그인 접근 차단(/portal 302),
통합 GNB 헤더(📡 통합 방송·OBS 스튜디오 단일 메뉴 및 active 상태) 검증 테스트.
"""

import os
import re
import shutil
import sys
import tempfile

import database
import live_commerce_server
import mall_database
import tenant_runtime

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass


TEST_PAGES = [
    ("/portal", "portal", "🏢 메인 포털"),
    ("/inventory", "inventory", "📦 재고 관리"),
    ("/cs", "cs", "💬 CS 관리"),
    ("/analytics", "analytics", "📊 판매량 분석"),
]

MENU_ITEMS = [
    "🌐 홍보 홈",
    "🏢 메인 포털",
    "📡 통합 방송·OBS 스튜디오",
    "📱 쇼호스트 뷰",
    "📦 재고 관리",
    "💬 CS 관리",
    "📊 판매량 분석",
]


def _setup_isolated_admin():
    tmp_dir = tempfile.mkdtemp(prefix="test_gnb_")
    orig_obs_db = database.DB_PATH
    orig_mall_db = mall_database.MALL_DB_PATH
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

    mall_database.MALL_DB_PATH = mall_db_path
    mall_database.init_mall_db(db_path=mall_db_path, create_default_admin=True)
    tenant_runtime._tenant_token_epochs.clear()
    tenant_runtime._tenant_stream_stopped.clear()
    live_commerce_server.app.config["TESTING"] = True

    def cleanup():
        database.DB_PATH = orig_obs_db
        mall_database.MALL_DB_PATH = orig_mall_db
        live_commerce_server.app.config["TESTING"] = orig_testing
        shutil.rmtree(tmp_dir, ignore_errors=True)

    return database.get_studio_user_by_id(res["user_id"]), cleanup


def test_public_home_and_unauthenticated_portal_redirect():
    _, cleanup = _setup_isolated_admin()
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
    admin_user, cleanup = _setup_isolated_admin()
    try:
        with live_commerce_server.app.test_client() as client:
            with client.session_transaction() as sess:
                sess["studio_user_id"] = admin_user["id"]
                sess["studio_role"] = admin_user["role"]
                sess["studio_username"] = admin_user["username"]
                sess["studio_tenant_slug"] = ""

            for url, _expected_tab, tab_label in TEST_PAGES:
                resp = client.get(url)
                assert resp.status_code == 200, f"[{url}] status={resp.status_code}"
                html = resp.get_data(as_text=True)

                missing_menus = [m for m in MENU_ITEMS if m not in html]
                assert not missing_menus, f"[{url}] 누락된 메뉴: {missing_menus}"

                # 중복 분리 메뉴 제거 및 단일 /live-studio 링크 확인
                assert 'href="/live-studio"' in html, f"[{url}] 통합 스튜디오 링크 누락"
                assert "🖥️ OBS 오버레이" not in html, f"[{url}] 구 분리 OBS 메뉴 잔존"
                assert "📡 웹방송 관제탑" not in html, f"[{url}] 구 분리 관제탑 메뉴 잔존"

                pattern = rf'class="nav-item active"[^>]*>\s*{re.escape(tab_label)}'
                assert re.search(pattern, html), f"[{url}] 활성 탭 매칭 실패 (기대: {tab_label})"
    finally:
        cleanup()


if __name__ == "__main__":
    test_public_home_and_unauthenticated_portal_redirect()
    print("✅ [/] 공개 홍보 홈 및 [/portal] 비로그인 차단 검증 완료")
    test_consolidated_gnb_menu_and_active_tabs()
    print("🎉 통합 GNB 헤더(📡 통합 방송·OBS 스튜디오) · 활성 탭 · 인증 보호 검증 100% 완료!")
