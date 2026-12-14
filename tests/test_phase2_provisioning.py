# -*- coding: utf-8 -*-
import os
import sqlite3
import sys

import pytest

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

import database
import tenant_core
import tenant_provisioning


@pytest.fixture()
def isolated_env(tmp_path, monkeypatch):
    """격리된 임시 DB 및 테넌트 저장소 경로를 구성합니다."""
    main_db = str(tmp_path / "live_commerce_test.db")
    monkeypatch.setattr(database, "DB_PATH", main_db)
    database.init_db(reset=True, db_path=main_db)

    # 기본 관리자 생성 (ADMIN)
    admin_res = database.create_studio_user_by_admin(
        username="platform_admin",
        email="admin@example.com",
        password="AdminPassword123!",
        display_name="플랫폼관리자",
        role="ADMIN",
        status="APPROVED",
    )
    assert admin_res["ok"]

    return {
        "tmp_path": tmp_path,
        "main_db": main_db,
        "admin_id": admin_res["user_id"],
    }


def test_validate_tenant_slug_rules(isolated_env):
    conn = database.get_connection()
    try:
        # 정상 슬러그
        for valid in ("gildong", "a1b", "my-live-shop-01", "a" * 32):
            ok, msg = tenant_core.validate_tenant_slug(valid, db=conn)
            assert ok, f"Expected valid for {valid}, got: {msg}"

        # 형식 오류
        for invalid in ("", "ab", "a" * 33, "MyShop", "my_shop", "-abc", "abc-", "my--shop", "한글슬러그"):
            ok, _ = tenant_core.validate_tenant_slug(invalid, db=conn)
            assert not ok, f"Expected invalid for {invalid}"

        # 시스템 예약어 차단
        for reserved in ("admin", "auth", "api", "static", "obs", "mall", "webhook", "chat", "download", "live", "hq", "www"):
            ok, _ = tenant_core.validate_tenant_slug(reserved, db=conn)
            assert not ok, f"Expected reserved slug blocked: {reserved}"

        # Windows 예약 장치명 차단
        for win_dev in ("con", "prn", "aux", "nul", "com1", "com9", "lpt1", "lpt9"):
            ok, _ = tenant_core.validate_tenant_slug(win_dev, db=conn)
            assert not ok, f"Expected Windows device name blocked: {win_dev}"
    finally:
        conn.close()


def test_atomic_provisioning_success_and_nonblocking_notify(isolated_env):
    tmp_path = isolated_env["tmp_path"]
    reg = database.create_studio_user(
        username="seller1",
        email="seller1@example.com",
        password="SellerPassword123!",
        display_name="길동라이브",
        phone="010-1234-5678",
        tenant_slug="gildong-shop",
        require_slug=True,
    )
    assert reg["ok"]
    assert reg["status"] == "PENDING"
    uid = reg["user_id"]

    # 중복 PENDING 슬러그 차단
    dup = database.create_studio_user(
        username="seller_dup",
        email="dup@example.com",
        password="SellerPassword123!",
        display_name="중복",
        tenant_slug="gildong-shop",
        require_slug=True,
    )
    assert not dup["ok"]

    # 알림 함수가 예외를 던져도 분양 커밋은 유지되어야 함
    def _failing_notify(_tenant, _user):
        raise RuntimeError("SMTP server down")

    res = tenant_provisioning.provision_tenant_for_user(
        user_id=uid,
        base_dir=str(tmp_path),
        notify_fn=_failing_notify,
    )
    assert res["ok"]
    tenant = res["tenant"]
    assert tenant["tenant_slug"] == "gildong-shop"
    assert tenant["status"] == "APPROVED"

    # 6종 시크릿 발급 확인
    for sec_key in ("cam_secret", "ov_secret", "live_order_secret", "sync_secret", "webhook_secret", "agent_secret"):
        assert tenant[sec_key] and len(tenant[sec_key]) >= 20

    # 독립 디렉토리 5종 생성 확인
    for rel_dir in (
        "static/uploads/tenants/gildong-shop/products",
        "static/uploads/tenants/gildong-shop/overlays",
        "static/uploads/tenants/gildong-shop/reviews",
        "data/tenants/gildong-shop/archives",
        "data/tenants/gildong-shop/backups",
    ):
        assert (tmp_path / rel_dir).is_dir()

    # 독립 OBS DB 검증 (상품/주문 0건 + 초기 9:16 오버레이/티커/계좌 템플릿)
    obs_conn = sqlite3.connect(tenant["obs_db_path"])
    obs_conn.row_factory = sqlite3.Row
    try:
        assert obs_conn.execute("SELECT COUNT(*) FROM products").fetchone()[0] == 0
        assert obs_conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 0
        ov_cfg = obs_conn.execute("SELECT value FROM overlay_state WHERE key='overlay_config'").fetchone()[0]
        assert '"9:16"' in ov_cfg
        assert "길동라이브" in ov_cfg
        assert obs_conn.execute("SELECT value FROM overlay_state WHERE key='payment_template'").fetchone() is not None
    finally:
        obs_conn.close()

    # 독립 Mall DB 검증 (상품/주문 0건 + 기본 카테고리 + store_info 브랜드명)
    mall_conn = sqlite3.connect(tenant["mall_db_path"])
    mall_conn.row_factory = sqlite3.Row
    try:
        assert mall_conn.execute("SELECT COUNT(*) FROM mall_products").fetchone()[0] == 0
        assert mall_conn.execute("SELECT COUNT(*) FROM mall_orders").fetchone()[0] == 0
        assert mall_conn.execute("SELECT COUNT(*) FROM mall_categories").fetchone()[0] >= 1
        st_val = mall_conn.execute("SELECT value FROM mall_live_state WHERE key='store_info'").fetchone()[0]
        assert "길동라이브" in st_val
    finally:
        mall_conn.close()

    user_after = database.get_studio_user_by_id(uid)
    assert user_after["status"] == "APPROVED"
    assert user_after["provisioned_at"]


def test_atomic_provisioning_rollback_on_failure_and_invite_code(isolated_env, monkeypatch):
    tmp_path = isolated_env["tmp_path"]
    inv = database.create_studio_invite_code(code="INV-ROLLBACK", memo="test", max_uses=5)
    assert inv["ok"]

    # 프로비저닝 중간 단계(mall_database.init_mall_db)에서 의도적 예외 발생
    import mall_database
    def _boom(*args, **kwargs):
        raise RuntimeError("Simulated disk failure")

    monkeypatch.setattr(mall_database, "init_mall_db", _boom)

    # 초대코드 즉시 승인 시 실패하면 used_count 롤백 & PENDING 유지 & 디렉토리 정리
    orig_provision = tenant_provisioning.provision_tenant_for_user
    monkeypatch.setattr(
        tenant_provisioning,
        "provision_tenant_for_user",
        lambda user_id, **kw: orig_provision(user_id, **{**kw, "base_dir": str(tmp_path)}),
    )

    reg = database.create_studio_user(
        username="rollback_user",
        email="rb@example.com",
        password="Password123!",
        display_name="롤백테스트",
        invite_code="INV-ROLLBACK",
        tenant_slug="rb-shop",
        require_slug=True,
    )
    assert reg["ok"]
    assert reg["status"] == "PENDING"
    assert "provisioning_warning" in reg

    # 초대코드 used_count 0으로 복구 확인
    codes = [c for c in database.list_studio_invite_codes() if c["code"] == "INV-ROLLBACK"]
    assert codes[0]["used_count"] == 0

    # tenants 미생성 및 디렉토리 보상 삭제 확인
    assert database.get_tenant_by_slug("rb-shop") is None
    assert not (tmp_path / "data" / "tenants" / "rb-shop").exists()
    assert not (tmp_path / "static" / "uploads" / "tenants" / "rb-shop").exists()


def test_lifecycle_reject_suspend_terminate_and_slug_lock(isolated_env):
    tmp_path = isolated_env["tmp_path"]

    # 1) 일반 반려 vs 차단 반려
    u1 = database.create_studio_user("user1", "u1@example.com", "Password123!", "유저1", tenant_slug="u1-shop", require_slug=True)
    rej1 = database.reject_studio_user(u1["user_id"], reject_reason="서류 미비", reapply_blocked=False)
    assert rej1["ok"]
    # 일반 반려는 동일 슬러그 재신청 가능
    conn = database.get_connection()
    ok_reuse, _ = tenant_core.validate_tenant_slug("u1-shop", db=conn)
    conn.close()
    assert ok_reuse

    u2 = database.create_studio_user("user2", "u2@example.com", "Password123!", "유저2", tenant_slug="spam-shop", require_slug=True)
    rej2 = database.reject_studio_user(u2["user_id"], reject_reason="스팸", reapply_blocked=True)
    assert rej2["ok"]
    conn = database.get_connection()
    ok_blocked, _ = tenant_core.validate_tenant_slug("spam-shop", db=conn)
    conn.close()
    assert not ok_blocked

    # 2) 승인 -> 정지 -> 정지해제 -> 해지(영구 잠금)
    u3 = database.create_studio_user("user3", "u3@example.com", "Password123!", "유저3", tenant_slug="live-3", require_slug=True)
    prov = tenant_provisioning.provision_tenant_for_user(u3["user_id"], base_dir=str(tmp_path))
    assert prov["ok"]

    susp = database.suspend_studio_user(u3["user_id"], suspended_reason="약관 점검")
    assert susp["ok"]
    assert database.get_studio_user_by_id(u3["user_id"])["status"] == "SUSPENDED"
    assert database.get_tenant_by_slug("live-3")["status"] == "SUSPENDED"

    unsusp = database.unsuspend_studio_user(u3["user_id"])
    assert unsusp["ok"]
    assert database.get_studio_user_by_id(u3["user_id"])["status"] == "APPROVED"
    assert database.get_tenant_by_slug("live-3")["status"] == "APPROVED"

    term = database.terminate_studio_user(u3["user_id"], reason="계약 만료")
    assert term["ok"]
    assert database.get_studio_user_by_id(u3["user_id"])["status"] == "TERMINATED"
    assert database.get_tenant_by_slug("live-3")["status"] == "TERMINATED"

    # 해지된 슬러그 영구 재사용 금지
    conn = database.get_connection()
    ok_term, _ = tenant_core.validate_tenant_slug("live-3", db=conn)
    conn.close()
    assert not ok_term


def test_admin_cookie_isolation_and_auth_endpoints(isolated_env, monkeypatch):
    import live_commerce_server

    app = live_commerce_server.app
    app.config["TESTING"] = True
    tmp_path = isolated_env["tmp_path"]

    orig_provision = tenant_provisioning.provision_tenant_for_user
    monkeypatch.setattr(
        tenant_provisioning,
        "provision_tenant_for_user",
        lambda user_id, **kw: orig_provision(user_id, **{**kw, "base_dir": str(tmp_path)}),
    )

    client = app.test_client()

    # 1) 슬러그 체크 API
    r_bad = client.get("/auth/api/check-slug?slug=admin")
    assert r_bad.status_code == 400
    assert r_bad.get_json()["ok"] is False

    r_ok = client.get("/auth/api/check-slug?slug=good-brand")
    assert r_ok.status_code == 200
    assert r_ok.get_json()["ok"] is True

    # 2) 일반 회원가입 (studio_sid 발급) - 먼저 GET /auth/register로 CSRF 토큰 획득
    import re as _re
    r_reg_page = client.get("/auth/register")
    assert r_reg_page.status_code == 200
    reg_html = r_reg_page.get_data(as_text=True)
    assert "/admin/login" not in reg_html
    assert 'name="password_confirm"' in reg_html
    assert 'id="passwordConfirm"' in reg_html

    r_login_page = client.get("/auth/login")
    assert r_login_page.status_code == 200
    assert "/admin/login" not in r_login_page.get_data(as_text=True)

    m_csrf = _re.search(r'name="csrf_token"\s+value="([^"]+)"', reg_html)
    assert m_csrf
    pub_csrf = m_csrf.group(1)

    # 비밀번호 != 비밀번호 확인 시 가입 차단(400)
    r_reg_mismatch = client.post(
        "/auth/register",
        json={
            "username": "normal_seller",
            "email": "ns@example.com",
            "password": "Password123!",
            "password_confirm": "Different123!",
            "display_name": "정상셀러",
            "tenant_slug": "normal-seller",
        },
        headers={"X-CSRF-Token": pub_csrf},
    )
    assert r_reg_mismatch.status_code == 400
    assert "일치하지 않습니다" in (r_reg_mismatch.get_json() or {}).get("message", "")

    r_reg = client.post(
        "/auth/register",
        json={
            "username": "normal_seller",
            "email": "ns@example.com",
            "password": "Password123!",
            "password_confirm": "Password123!",
            "display_name": "정상셀러",
            "tenant_slug": "normal-seller",
        },
        headers={"X-CSRF-Token": pub_csrf},
    )
    assert r_reg.status_code == 200
    assert r_reg.get_json()["user_status"] == "PENDING"

    r_pending_page = client.get("/auth/pending")
    assert r_pending_page.status_code == 200
    assert "/admin/login" not in r_pending_page.get_data(as_text=True)

    # 일반 회원 세션만으로는 /admin 접근 불가
    r_admin_deny = client.get("/admin/api/tenants")
    assert r_admin_deny.status_code == 401

    # 3) 플랫폼 관리자 로그인 -> platform_admin_sid (Path=/admin) 쿠키 발급
    rotated_csrf = r_reg.get_json()["csrf_token"]
    r_adm = client.post(
        "/admin/login",
        json={
            "login_id": "platform_admin",
            "password": "AdminPassword123!",
        },
        headers={"X-CSRF-Token": rotated_csrf},
    )
    assert r_adm.status_code == 200
    set_cookies = r_adm.headers.getlist("Set-Cookie")
    assert any("platform_admin_sid=" in c and "Path=/admin" in c for c in set_cookies)
    adm_csrf = r_adm.get_json()["csrf_token"]

    # PENDING 회원 슬러그 수정
    uid = database.list_studio_users()[0]["id"]
    r_slug = client.post(
        f"/admin/api/users/{uid}/slug",
        json={"tenant_slug": "edited-seller"},
        headers={"X-CSRF-Token": adm_csrf},
    )
    assert r_slug.status_code == 200
    assert r_slug.get_json()["tenant_slug"] == "edited-seller"

    # 승인 및 자동 분양
    r_app = client.post(
        f"/admin/api/users/{uid}/approve",
        json={},
        headers={"X-CSRF-Token": adm_csrf},
    )
    assert r_app.status_code == 200
    assert r_app.get_json()["tenant"]["tenant_slug"] == "edited-seller"

    # 테넌트 요약 API 확인
    r_ten = client.get("/admin/api/tenants")
    assert r_ten.status_code == 200
    assert r_ten.get_json()["summary"]["approved"] == 1

    # 관리자 로그아웃 시 platform_admin_sid만 제거되고 studio_sid는 유지
    r_logout = client.post("/admin/logout", json={}, headers={"X-CSRF-Token": adm_csrf})
    assert r_logout.status_code == 200
    assert client.get("/admin/api/tenants").status_code == 401


def test_legacy_migration_cli_script(isolated_env):
    from scripts.migrate_legacy_tenant import migrate_legacy_user

    tmp_path = isolated_env["tmp_path"]
    main_db = isolated_env["main_db"]

    # 기존 레거시 상품 1건 삽입 및 슬러그 없는 활성 사용자 생성
    conn = database.get_connection(db_path=main_db)
    conn.execute(
        "INSERT INTO products (num, name, price, live_price, consumer_price, image_url, specs, created_at) VALUES (1, '레거시상품', 10000, 9000, 12000, '', '', '2026-01-01')"
    )
    conn.commit()
    conn.close()

    legacy_u = database.create_studio_user_by_admin(
        username="legacy_host",
        email="legacy@example.com",
        password="Password123!",
        display_name="레거시스튜디오",
        role="BROADCASTER",
        status="APPROVED",
    )
    assert legacy_u["ok"]

    dry = migrate_legacy_user(
        slug="legacy-host",
        username="legacy_host",
        source_obs_db=main_db,
        base_dir=str(tmp_path),
        copy_obs_data=True,
        dry_run=True,
    )
    assert dry["ok"] and dry["dry_run"] is True

    res = migrate_legacy_user(
        slug="legacy-host",
        username="legacy_host",
        source_obs_db=main_db,
        base_dir=str(tmp_path),
        copy_obs_data=True,
        dry_run=False,
    )
    assert res["ok"]
    assert os.path.exists(res["snapshot_path"])
    assert res["copied_counts"]["products"] == 1
