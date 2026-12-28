# -*- coding: utf-8 -*-
"""
본사 통합 관리자(/admin) · 포털(/portal) · 스튜디오(/live-studio) → 본사 쇼핑몰 관리자(6001 /admin)
1회용 서명 토큰 SSO 자동 로그인 & 보안(재사용/위변조/비관리자/오픈리다이렉트/테넌트격리) 테스트
"""

import os
import re
import shutil
import sys
import tempfile
import urllib.parse

import pytest
from itsdangerous import URLSafeTimedSerializer

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
MALL_DIR = os.path.join(ROOT_DIR, "shopping_mall")
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)
if MALL_DIR not in sys.path:
    sys.path.insert(0, MALL_DIR)

import admin.routes as admin_routes
import database as obs_database
import live_commerce_server
import mall_database
import security_core
import tenant_provisioning
import tenant_runtime
import app as mall_app_mod


@pytest.fixture
def sso_env(monkeypatch):
    tmp_dir = tempfile.mkdtemp(prefix="hq_sso_")
    obs_db = os.path.join(tmp_dir, "live_commerce.db")
    hq_mall_db = os.path.join(tmp_dir, "hq_shopping_mall.db")
    shared_secret = "test-shared-studio-sso-secret-key-0123456789"

    monkeypatch.setattr(obs_database, "DB_PATH", obs_db)
    monkeypatch.setattr(mall_database, "MALL_DB_PATH", hq_mall_db)
    monkeypatch.setenv("MALL_DB_PATH", hq_mall_db)
    monkeypatch.setattr(live_commerce_server.app, "secret_key", shared_secret)
    monkeypatch.setitem(mall_app_mod.app.config, "STUDIO_SSO_SECRET", shared_secret)
    mall_app_mod._USED_SSO_JTIS.clear()

    obs_database.init_db(reset=True, db_path=obs_db)
    obs_database.ensure_default_studio_admin()
    mall_database.init_mall_db()

    # HQ ADMIN user
    hq_admin = obs_database.create_studio_user_by_admin(
        username="hq_sso_admin",
        email="hq_sso_admin@example.com",
        password="HqAdminPassword123!",
        display_name="본사관리자",
        role="ADMIN",
        status="APPROVED",
    )
    assert hq_admin.get("ok"), hq_admin

    # Non-admin seller tenant
    seller = obs_database.create_studio_user(
        username="sso_seller",
        email="sso_seller@example.com",
        password="SellerPassword123!",
        display_name="일반셀러",
        phone="010-1234-5678",
        tenant_slug="ssoshop",
        require_slug=True,
    )
    assert seller.get("ok"), seller
    prov = tenant_provisioning.provision_tenant_for_user(seller["user_id"], base_dir=tmp_dir)
    assert prov.get("ok"), prov

    tenant_runtime._tenant_token_epochs.clear()
    tenant_runtime._tenant_stream_stopped.clear()
    tenant_runtime._tenant_runtime_states.clear()
    security_core.rate_limiter._hits.clear()
    live_commerce_server.app.config["TESTING"] = True
    mall_app_mod.app.config["TESTING"] = True

    try:
        yield {
            "shared_secret": shared_secret,
            "hq_admin": hq_admin,
            "seller": seller,
        }
    finally:
        mall_app_mod._USED_SSO_JTIS.clear()
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _extract_sso_token(location: str) -> tuple[str, str]:
    parsed = urllib.parse.urlparse(location)
    qs = urllib.parse.parse_qs(parsed.query)
    tok = (qs.get("token") or [""])[0]
    nxt = (qs.get("next") or [""])[0]
    return tok, nxt


def test_hq_mall_admin_sso_flow_and_security(sso_env):
    p5000 = live_commerce_server.app.test_client()
    p6001 = mall_app_mod.app.test_client()

    # 1) 비로그인 상태에서 /admin/mall-sso 호출 차단 -> /admin/login 리다이렉트
    rv_anon = p5000.get("/admin/mall-sso?next=/admin", follow_redirects=False)
    assert rv_anon.status_code == 302
    assert "/admin/login" in (rv_anon.headers.get("Location") or "")

    # 2) 일반 셀러(BROADCASTER) 세션에서 /admin/mall-sso 호출 차단
    with p5000.session_transaction() as sess:
        sess["studio_user_id"] = sso_env["seller"]["user_id"]
        sess["studio_role"] = "BROADCASTER"
        sess["studio_username"] = "sso_seller"
        sess["studio_tenant_slug"] = "ssoshop"
    rv_seller = p5000.get("/admin/mall-sso?next=/admin", follow_redirects=False)
    assert rv_seller.status_code == 302
    assert "/admin/login" in (rv_seller.headers.get("Location") or "")

    # 3) 플랫폼 /admin 전용 쿠키(platform_admin_sid) 로그인된 ADMIN -> 토큰 발급 -> 6001 /auth/sso 교환 -> /admin 200
    admin_client = live_commerce_server.app.test_client()
    login_page = admin_client.get("/admin/login")
    m_csrf = re.search(r'name="csrf_token"\s+value="([^"]+)"', login_page.get_data(as_text=True))
    assert m_csrf
    rv_login = admin_client.post(
        "/admin/login",
        data={"login_id": "hq_sso_admin", "password": "HqAdminPassword123!", "csrf_token": m_csrf.group(1)},
        follow_redirects=False,
    )
    assert rv_login.status_code == 302

    # 템플릿 내 /admin/mall-sso 링크 및 사이드바 메뉴 확인
    dash_html = admin_client.get("/admin").get_data(as_text=True)
    assert "/admin/mall-sso?next=/admin" in dash_html
    assert 'id="sideBtn_hq_mall"' in dash_html
    assert '본사 쇼핑몰 관리' in dash_html

    rv_issue = admin_client.get("/admin/mall-sso?next=/admin", follow_redirects=False)
    assert rv_issue.status_code == 302
    loc = rv_issue.headers.get("Location") or ""
    assert "/auth/sso?token=" in loc
    token, nxt = _extract_sso_token(loc)
    assert token and nxt == "/admin"

    # 6001 쇼핑몰 /auth/sso 교환 -> /admin 즉시 진입 (재로그인 없음)
    rv_exchange = p6001.get(f"/auth/sso?token={urllib.parse.quote(token, safe='')}&next=/admin", follow_redirects=False)
    assert rv_exchange.status_code == 302
    assert rv_exchange.headers.get("Location") == "/admin"

    rv_mall_admin = p6001.get("/admin", follow_redirects=False)
    assert rv_mall_admin.status_code == 200
    assert 'id="adminTabHqDispatches"' in rv_mall_admin.get_data(as_text=True)

    # 4) Replay 공격 차단: 동일 SSO 토큰 재사용 시 로그인 페이지로 거절
    fresh_6001 = mall_app_mod.app.test_client()
    rv_replay = fresh_6001.get(f"/auth/sso?token={urllib.parse.quote(token, safe='')}&next=/admin", follow_redirects=False)
    assert rv_replay.status_code == 302
    assert "/auth/login" in (rv_replay.headers.get("Location") or "")
    assert fresh_6001.get("/admin", follow_redirects=False).status_code == 302

    # 5) 위변조/누락 토큰 거부
    rv_bad = fresh_6001.get("/auth/sso?token=tampered.bad.token&next=/admin", follow_redirects=False)
    assert rv_bad.status_code == 302
    assert "/auth/login" in (rv_bad.headers.get("Location") or "")

    # 6) 오픈 리다이렉트 방지 (//evil.com, https://evil.com -> /admin)
    rv_evil = admin_client.get("/admin/mall-sso?next=//evil.com", follow_redirects=False)
    assert rv_evil.status_code == 302
    _, evil_nxt = _extract_sso_token(rv_evil.headers.get("Location") or "")
    assert evil_nxt == "/admin"

    # 7) 스튜디오 세션(studio_sid만 있는 ADMIN)도 /admin/mall-sso 정상 발급 & /portal, /live-studio 링크 노출
    studio_client = live_commerce_server.app.test_client()
    with studio_client.session_transaction() as sess:
        sess["studio_user_id"] = sso_env["hq_admin"]["user_id"]
        sess["studio_role"] = "ADMIN"
        sess["studio_username"] = "hq_sso_admin"
    assert "/admin/mall-sso?next=/admin" in studio_client.get("/portal").get_data(as_text=True)
    assert "/admin/mall-sso?next=/admin" in studio_client.get("/live-studio").get_data(as_text=True)

    rv_studio_sso = studio_client.get("/admin/mall-sso?next=/admin", follow_redirects=False)
    assert rv_studio_sso.status_code == 302
    st_tok, _ = _extract_sso_token(rv_studio_sso.headers.get("Location") or "")
    assert st_tok

    # 8) 테넌트 격리: 분양몰 /<slug>/mall/auth/sso 에서는 본사 SSO 토큰 거부
    rv_tenant_sso = studio_client.get(
        f"/ssoshop/mall/auth/sso?token={urllib.parse.quote(st_tok, safe='')}&next=/admin",
        follow_redirects=False,
    )
    assert rv_tenant_sso.status_code == 302
    assert "/ssoshop/mall/auth/login" in (rv_tenant_sso.headers.get("Location") or "")

    # 9) 잘못된 역할(role=MEMBER)로 서명된 토큰 거부
    ser = URLSafeTimedSerializer(sso_env["shared_secret"], salt="hq_mall_admin_sso_v1")
    member_tok = ser.dumps({"jti": "jti-member-1", "studio_user_id": 999, "username": "m", "role": "MEMBER", "next": "/admin"})
    rv_mem = fresh_6001.get(f"/auth/sso?token={urllib.parse.quote(member_tok, safe='')}&next=/admin", follow_redirects=False)
    assert rv_mem.status_code == 302
    assert "/auth/login" in (rv_mem.headers.get("Location") or "")
