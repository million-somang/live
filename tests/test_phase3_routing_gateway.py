# -*- coding: utf-8 -*-
"""
Phase 3 검증 테스트:
- 시스템 예약어 우선 라우팅
- /<tenant_slug>/obs 및 /<tenant_slug>/mall 동적 프리픽스 라우팅
- 상태별 게이트웨이 (PENDING/REJECTED 404 & /auth/pending, SUSPENDED 403/503 + 소비자 보호 예외 + In-flight PG 경계, TERMINATED 410)
- cam_token 서명 우회 제거 및 APPROVED 재검증
- admin 상태 전환 시 teardown_tenant_runtime 호출 및 리소스 종료
- /auth/login 성공 시 /<tenant_slug>/obs 리다이렉트
"""

import base64
import hashlib
import hmac
import json
import os
import sys
import time
import tempfile
import shutil

import pytest

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)
MALL_DIR = os.path.join(ROOT_DIR, "shopping_mall")
if MALL_DIR not in sys.path:
    sys.path.insert(0, MALL_DIR)

import database
import security_core
import tenant_provisioning
import tenant_runtime
import live_commerce_server
import mall_database
import mall_payment


@pytest.fixture
def isolated_env(monkeypatch):
    tmp_dir = tempfile.mkdtemp(prefix="phase3_test_")
    obs_db_path = os.path.join(tmp_dir, "live_commerce.db")
    mall_db_path = os.path.join(tmp_dir, "shopping_mall.db")

    monkeypatch.setattr(database, "DB_PATH", obs_db_path)
    database.init_db(reset=True, db_path=obs_db_path)
    database.ensure_default_studio_admin()

    monkeypatch.setattr(mall_database, "MALL_DB_PATH", mall_db_path)
    mall_database.init_mall_db(db_path=mall_db_path, create_default_admin=True)

    # Clear runtime state
    tenant_runtime._tenant_token_epochs.clear()
    tenant_runtime._tenant_stream_stopped.clear()
    live_commerce_server._cached_tenant_cam_tokens.clear()
    live_commerce_server._cached_tenant_ov_tokens.clear()

    live_commerce_server.app.config["TESTING"] = True
    try:
        yield tmp_dir
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _create_user_and_provision(slug: str, username: str, base_dir: str, approve: bool = True) -> dict:
    res = database.create_studio_user(
        username=username,
        email=f"{username}@example.com",
        password="Password123!",
        display_name=f"스토어 {slug}",
        phone="010-1111-2222",
        tenant_slug=slug,
        require_slug=True,
    )
    assert res.get("ok"), res
    uid = res.get("user_id") or (res.get("user") or {}).get("id")
    if approve:
        prov = tenant_provisioning.provision_tenant_for_user(uid, base_dir=base_dir)
        assert prov.get("ok"), prov
    return database.get_studio_user_by_id(uid)


def test_reserved_slugs_route_to_public_area(isolated_env):
    client = live_commerce_server.app.test_client()
    for path in ("/status", "/auth/login", "/admin/login"):
        resp = client.get(path)
        assert resp.status_code == 200, f"{path} returned {resp.status_code}"

    # /admin/obs must NOT be interpreted as tenant_slug='admin'
    resp_admin_obs = client.get("/admin/obs")
    assert resp_admin_obs.status_code in (302, 401, 404)


def test_login_redirects_approved_user_to_tenant_obs(isolated_env):
    _create_user_and_provision("alpha-shop", "alpha_user", isolated_env, approve=True)
    client = live_commerce_server.app.test_client()

    login_page = client.get("/auth/login")
    assert login_page.status_code == 200
    with client.session_transaction() as sess:
        csrf_tok = security_core.get_csrf_token(sess)

    resp = client.post(
        "/auth/login",
        data={
            "login_id": "alpha_user",
            "password": "Password123!",
            "next": "/portal",
            "csrf_token": csrf_tok,
        },
        follow_redirects=False,
    )
    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("/alpha-shop/obs")


def test_approved_tenant_obs_and_mall_routing_and_cross_tenant_isolation(isolated_env):
    user_a = _create_user_and_provision("shop-a", "owner_a", isolated_env, approve=True)
    user_b = _create_user_and_provision("shop-b", "owner_b", isolated_env, approve=True)

    client = live_commerce_server.app.test_client()
    with client.session_transaction() as sess:
        sess["studio_user_id"] = user_a["id"]
        security_core.get_csrf_token(sess)

    # Owner A accesses /shop-a/obs
    r_obs = client.get("/shop-a/obs")
    assert r_obs.status_code == 200
    html_obs = r_obs.get_data(as_text=True)
    assert "/shop-a/obs" in html_obs
    assert "/shop-a/mall" in html_obs

    # Owner A accesses /shop-a/obs/broadcast
    r_bc = client.get("/shop-a/obs/broadcast")
    assert r_bc.status_code == 200

    # Owner A tries to access Owner B's OBS -> 403
    r_cross = client.get("/shop-b/obs")
    assert r_cross.status_code == 403

    # Visitor accesses /shop-a/mall
    anon = live_commerce_server.app.test_client()
    r_mall = anon.get("/shop-a/mall")
    assert r_mall.status_code == 200
    html_mall = r_mall.get_data(as_text=True)
    assert '<meta name="mall-base-url" content="/shop-a/mall">' in html_mall
    assert 'href="/shop-a/mall/orders"' in html_mall


def test_pending_rejected_and_unknown_slug_gateway(isolated_env):
    pending_u = _create_user_and_provision("pending-co", "pend_u", isolated_env, approve=False)

    anon = live_commerce_server.app.test_client()
    assert anon.get("/unknown-xyz/obs").status_code == 404
    assert anon.get("/unknown-xyz/mall").status_code == 404
    assert anon.get("/pending-co/obs").status_code == 404
    assert anon.get("/pending-co/mall").status_code == 404

    # Logged-in pending owner accessing own OBS -> /auth/pending or 403 API
    owner_client = live_commerce_server.app.test_client()
    with owner_client.session_transaction() as sess:
        sess["studio_user_id"] = pending_u["id"]
    r_own = owner_client.get("/pending-co/obs", follow_redirects=False)
    assert r_own.status_code == 302
    assert "/auth/pending" in r_own.headers["Location"]
    assert owner_client.get("/pending-co/obs/api/overlay/data").status_code == 403


def test_suspended_gateway_consumer_exceptions_and_inflight_pg(isolated_env, monkeypatch):
    user_s = _create_user_and_provision("susp-shop", "susp_owner", isolated_env, approve=True)
    t_s = database.get_tenant_by_slug("susp-shop")

    # Create a PG order in susp-shop's isolated mall.db for in-flight PG tests
    with mall_database.tenant_mall_db_context(t_s["mall_db_path"], tenant_slug="susp-shop"):
        prod = mall_database.upsert_product_from_obs(
            {
                "num": 901,
                "name": "테스트 상품",
                "price": 15000,
                "stock": 10,
                "is_live": 1,
                "options": [{"color": "기본", "size": "FREE", "stock": 10}],
            }
        )
        assert prod
        order_res = mall_database.create_mall_order({
            "buyer_name": "홍길동",
            "buyer_phone": "010-9999-8888",
            "address": "서울시 강남구",
            "items": [{"num": 901, "color": "기본", "size": "FREE", "quantity": 1}],
            "guest_password": "pass1234",
            "payment_method": "PORTONE_V2",
        })
        assert order_res.get("ok"), order_res
        order_code = order_res.get("order_code") or (order_res.get("order") or {}).get("order_code")

    # Suspend user_s
    susp_res = database.suspend_studio_user(user_s["id"], suspended_reason="정산 보류")
    assert susp_res.get("ok")

    client = live_commerce_server.app.test_client()
    # Owner OBS & Mall Admin blocked (403)
    with client.session_transaction() as sess:
        sess["studio_user_id"] = user_s["id"]
    assert client.get("/susp-shop/obs").status_code == 403
    assert client.get("/susp-shop/mall/admin").status_code == 403

    # Visitor new shopping / checkout / live blocked (503)
    anon = live_commerce_server.app.test_client()
    assert anon.get("/susp-shop/mall").status_code == 503
    assert anon.get("/susp-shop/mall/live").status_code == 503
    assert anon.get("/susp-shop/mall/cart").status_code == 503
    assert anon.get("/susp-shop/mall/checkout").status_code == 503
    assert anon.post("/susp-shop/mall/api/orders/create", json={}).status_code == 503

    # Consumer protection exceptions ALLOWED
    assert anon.get("/susp-shop/mall/orders").status_code == 200
    r_lookup = anon.post(
        "/susp-shop/mall/api/orders/lookup",
        json={"order_code": order_code, "buyer_phone": "010-9999-8888", "guest_password": "pass1234"},
    )
    assert r_lookup.status_code == 200
    assert r_lookup.get_json()["orders"][0]["order_code"] == order_code

    # In-flight PG confirm MUST be rejected (403)
    r_confirm = anon.post(
        "/susp-shop/mall/api/payments/confirm",
        json={"order_code": order_code, "buyer_phone": "010-9999-8888", "guest_password": "pass1234"},
    )
    assert r_confirm.status_code in (403, 409)

    # In-flight PG webhook MUST NOT lose payment -> queues refund/settlement and returns 200
    monkeypatch.setenv("PORTONE_WEBHOOK_SECRET", "test-wh-sec")
    total_amt = int(order_res.get("total_amount") or 15000)
    wh_payload = {
        "type": "Transaction.Paid",
        "data": {
            "order_code": order_code,
            "paymentId": f"po2_{order_code}",
            "transactionId": "pg_tid_susp_123",
            "status": "PAID",
            "amount": {"total": total_amt},
        },
    }
    raw_body = json.dumps(wh_payload).encode("utf-8")
    sig = hmac.new(b"test-wh-sec", raw_body, hashlib.sha256).hexdigest()
    r_wh = anon.post(
        "/susp-shop/mall/api/payments/webhook/portone",
        data=raw_body,
        content_type="application/json",
        headers={"webhook-signature": sig},
    )
    assert r_wh.status_code == 200
    wh_json = r_wh.get_json()
    assert wh_json.get("refund_queued") is True
    assert wh_json.get("tenant_status") == "SUSPENDED"


def test_terminated_gateway_returns_410(isolated_env):
    user_t = _create_user_and_provision("term-shop", "term_owner", isolated_env, approve=True)
    term_res = database.terminate_studio_user(user_t["id"], reason="계약 만료")
    assert term_res.get("ok")

    client = live_commerce_server.app.test_client()
    assert client.get("/term-shop/obs").status_code == 410
    assert client.get("/term-shop/mall").status_code == 410
    assert client.get("/term-shop/mall/api/catalog").status_code == 410


def test_cam_token_bypass_removed_and_teardown_invalidates_session(isolated_env):
    user_c = _create_user_and_provision("cam-shop", "cam_owner", isolated_env, approve=True)

    # 1) Forged/unverified cam_token (valid base64 JSON with invalid signature) MUST BE REJECTED
    fake_payload = base64.urlsafe_b64encode(
        json.dumps({"p": "cam_pair", "exp": int(time.time()) + 3600, "d": {"scope": "camera"}}).encode("utf-8")
    ).decode("ascii").rstrip("=")
    forged_tok = f"{fake_payload}.invalid_hmac_signature"

    client = live_commerce_server.app.test_client()
    ext_env = {"REMOTE_ADDR": "203.0.113.10"}
    r_forged = client.get(f"/cam-shop/obs/api/camera/host-info?cam_token={forged_tok}", environ_base=ext_env)
    assert r_forged.status_code == 403

    # 2) Valid signed cam_token for cam-shop works when APPROVED
    with live_commerce_server.app.app_context():
        valid_tok = live_commerce_server.get_studio_cam_token(force_new=True, tenant_slug="cam-shop")
    r_ok = client.get(f"/cam-shop/obs/api/camera/host-info?cam_token={valid_tok}", environ_base=ext_env)
    assert r_ok.status_code == 200

    # 3) Admin suspends cam-shop via admin API -> teardown_tenant_runtime runs & invalidates session/tokens
    admin_u = next(u for u in database.list_studio_users() if u.get("role") == "ADMIN")
    assert admin_u is not None
    admin_client = live_commerce_server.app.test_client()
    # Log in as admin
    with admin_client.session_transaction() as sess:
        csrf_tok = security_core.get_csrf_token(sess)
    import admin.routes as admin_routes
    with live_commerce_server.app.app_context():
        admin_tok = admin_routes._get_admin_serializer().dumps(
            {"studio_user_id": admin_u["id"], "studio_role": "ADMIN", "csrf_token": csrf_tok}
        )
    admin_client.set_cookie(admin_routes.ADMIN_SESSION_COOKIE_NAME, admin_tok, path="/admin")

    stopped_flag = {"called": False}

    class DummyResource:
        def stop(self):
            stopped_flag["called"] = True

    tenant_runtime.register_tenant_resource("cam-shop", "ffmpeg", DummyResource())

    r_susp = admin_client.post(
        f"/admin/api/users/{user_c['id']}/suspend",
        json={"suspended_reason": "테스트 정지"},
        headers={"X-CSRF-Token": csrf_tok},
    )
    assert r_susp.status_code == 200
    assert stopped_flag["called"] is True
    assert r_susp.get_json()["teardown"]["ok"] is True

    # Previously paired client MUST NOW BE BLOCKED (403)
    r_after = client.get("/cam-shop/obs/api/camera/host-info", environ_base=ext_env)
    assert r_after.status_code == 403
