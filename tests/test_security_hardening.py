# -*- coding: utf-8 -*-
"""
영상·음성 무지연(0ms) 보안 강화 회귀 테스트 (tests/test_security_hardening.py)
검증 항목:
1. 임의 악성 Origin CORS 미반사 & 신뢰 Origin / 루프백 PNA 허용 (:5000 & :6001)
2. 외부 IP 무인증 POST /api/agent/bridge-sync 차단(403), 유효 시크릿/cam_token 허용, 악성 local_ip 차단(400)
3. MALL_SYNC_SECRET 미설정 시 외부 IP /api/sync/from-obs 차단(403), 루프백 허용, 시크릿 일치 시 외부 허용
4. X-Forwarded-For 위조 회전 시 Rate Limit 우회 불가(11번째 요청 429)
5. 쇼핑몰 MAX_CONTENT_LENGTH 초과 시 JSON 413 반환
6. 민감 경로 Cache-Control: no-store, Permissions-Policy, 안전한 CSP (frame-ancestors / overlay 예외)
7. 미디어 핫패스 _has_valid_cam_access() 테넌트 cam_secret 인메모리 캐시 히트(DB 조회 0회) 및 epoch 갱신 즉시 무효화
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
import mall_security
import security_core
import tenant_provisioning
import tenant_runtime
from app import app as mall_app


@pytest.fixture
def sec_env(monkeypatch):
    tmp_dir = tempfile.mkdtemp(prefix="sec_hardening_")
    obs_db = os.path.join(tmp_dir, "obs.db")
    mall_db = os.path.join(tmp_dir, "mall.db")
    monkeypatch.setattr(obs_database, "DB_PATH", obs_db)
    obs_database.init_db()
    obs_database.ensure_default_studio_admin()
    mall_database.set_db_path(mall_db, init=True)
    monkeypatch.setenv("MALL_MODE", "standalone")
    monkeypatch.setenv("TRUST_PROXY_HEADERS", "0")
    security_core.rate_limiter._hits.clear()
    mall_security.rate_limiter._hits.clear()
    with live_commerce_server._tenant_cam_secret_cache_lock:
        live_commerce_server._tenant_cam_secret_cache.clear()
    tenant_runtime._tenant_token_epochs.clear()
    try:
        yield {"tmp_dir": tmp_dir, "obs_db": obs_db, "mall_db": mall_db}
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def test_cors_blocks_arbitrary_origin_and_allows_trusted(sec_env):
    obs_client = live_commerce_server.app.test_client()
    mall_client = mall_app.test_client()

    # 악성 외부 Origin 반사 금지 (OBS & Mall)
    r_obs_evil = obs_client.get(
        "/status",
        headers={"Origin": "https://evil.example"},
        environ_base={"REMOTE_ADDR": "203.0.113.10"},
    )
    assert r_obs_evil.headers.get("Access-Control-Allow-Origin") is None
    assert r_obs_evil.headers.get("Access-Control-Allow-Credentials") is None

    r_mall_evil = mall_client.get(
        "/api/catalog",
        headers={"Origin": "https://evil.example"},
        environ_base={"REMOTE_ADDR": "203.0.113.10"},
    )
    assert r_mall_evil.headers.get("Access-Control-Allow-Origin") is None
    assert r_mall_evil.headers.get("Access-Control-Allow-Credentials") is None

    # 신뢰 Origin 허용 (로컬호스트, 공인 터널)
    for trusted in ("http://127.0.0.1:5000", "http://localhost:6001", "https://abc123.app.lhr.life"):
        r_obs_ok = obs_client.get("/status", headers={"Origin": trusted})
        assert r_obs_ok.headers.get("Access-Control-Allow-Origin") == trusted
        assert r_obs_ok.headers.get("Access-Control-Allow-Credentials") == "true"

        r_mall_ok = mall_client.get("/api/catalog", headers={"Origin": trusted})
        assert r_mall_ok.headers.get("Access-Control-Allow-Origin") == trusted
        assert r_mall_ok.headers.get("Access-Control-Allow-Credentials") == "true"

    # 로컬 루프백 PNA 요청 허용
    r_pna = obs_client.get(
        "/api/agent/health",
        headers={
            "Origin": "http://49.50.132.140:5000",
            "Access-Control-Request-Private-Network": "true",
            "X-Local-Agent-Bridge": "1",
        },
        environ_base={"REMOTE_ADDR": "127.0.0.1"},
    )
    assert r_pna.status_code == 200
    assert r_pna.headers.get("Access-Control-Allow-Private-Network") == "true"
    assert r_pna.headers.get("Access-Control-Allow-Origin") == "http://49.50.132.140:5000"


def test_agent_bridge_sync_auth_and_ipv4_validation(sec_env, monkeypatch):
    monkeypatch.setenv("AGENT_BRIDGE_SECRET", "bridge-secret-1234567890abcdef")
    client = live_commerce_server.app.test_client()

    # 외부 IP 무인증 차단 (헤더 위장해도 403)
    r_unauth = client.post(
        "/api/agent/bridge-sync?agent_bridge=1",
        json={"local_ip": "192.168.0.55"},
        headers={"X-Local-Agent-Bridge": "1"},
        environ_base={"REMOTE_ADDR": "203.0.113.9"},
    )
    assert r_unauth.status_code == 403

    # 외부 IP 유효 시크릿 허용
    r_sec_ok = client.post(
        "/api/agent/bridge-sync?agent_bridge=1",
        json={"local_ip": "192.168.0.55"},
        headers={
            "X-Local-Agent-Bridge": "1",
            "X-Agent-Bridge-Secret": "bridge-secret-1234567890abcdef",
            "X-Test-Bridge-Sync": "1",
        },
        environ_base={"REMOTE_ADDR": "203.0.113.9"},
    )
    assert r_sec_ok.status_code == 200
    assert r_sec_ok.get_json()["bridged_local_ip"] == "192.168.0.55"

    # 외부 IP 유효 cam_token 허용
    cam_tok = live_commerce_server.get_studio_cam_token()
    r_tok_ok = client.post(
        f"/api/agent/bridge-sync?agent_bridge=1&cam_token={cam_tok}",
        json={"local_ip": "192.168.0.77"},
        headers={"X-Local-Agent-Bridge": "1", "X-Test-Bridge-Sync": "1"},
        environ_base={"REMOTE_ADDR": "203.0.113.9"},
    )
    assert r_tok_ok.status_code == 200
    assert r_tok_ok.get_json()["bridged_local_ip"] == "192.168.0.77"

    # 악성 비-IPv4 local_ip 인젝션 차단(400)
    r_bad_ip = client.post(
        "/api/agent/bridge-sync?agent_bridge=1",
        json={"local_ip": "evil.com/phish"},
        headers={
            "X-Local-Agent-Bridge": "1",
            "X-Agent-Bridge-Secret": "bridge-secret-1234567890abcdef",
        },
        environ_base={"REMOTE_ADDR": "203.0.113.9"},
    )
    assert r_bad_ip.status_code == 400


def test_mall_sync_secret_blocks_external_when_unset(sec_env, monkeypatch):
    monkeypatch.setenv("MALL_SYNC_SECRET", "")
    client = mall_app.test_client()

    # 미설정 + 외부 IP -> 차단(403)
    r_ext = client.post(
        "/api/sync/from-obs",
        json={"action": "heartbeat"},
        environ_base={"REMOTE_ADDR": "203.0.113.9"},
    )
    assert r_ext.status_code == 403

    # 미설정 + 루프백 -> 허용(200)
    r_lb = client.post(
        "/api/sync/from-obs",
        json={"action": "heartbeat"},
        environ_base={"REMOTE_ADDR": "127.0.0.1"},
    )
    assert r_lb.status_code == 200

    # 시크릿 설정 후 외부 IP 일치 시 허용
    monkeypatch.setenv("MALL_SYNC_SECRET", "sync-secret-abcdef1234567890")
    r_bad = client.post(
        "/api/sync/from-obs",
        json={"action": "heartbeat"},
        headers={"X-Mall-Sync-Secret": "wrong"},
        environ_base={"REMOTE_ADDR": "203.0.113.9"},
    )
    assert r_bad.status_code == 403

    r_ok = client.post(
        "/api/sync/from-obs",
        json={"action": "heartbeat"},
        headers={"X-Mall-Sync-Secret": "sync-secret-abcdef1234567890"},
        environ_base={"REMOTE_ADDR": "203.0.113.9"},
    )
    assert r_ok.status_code == 200


def test_xff_spoofing_cannot_bypass_rate_limit(sec_env, monkeypatch):
    monkeypatch.setenv("TRUST_PROXY_HEADERS", "0")
    client = mall_app.test_client()
    mall_security.rate_limiter._hits.clear()

    statuses = []
    for i in range(11):
        r = client.post(
            "/api/orders/lookup",
            json={
                "order_code": f"ORD-FAKE-{i}",
                "buyer_phone": "010-0000-0000",
                "guest_password": "1234",
            },
            headers={"X-Forwarded-For": f"198.51.100.{i + 1}"},
            environ_base={"REMOTE_ADDR": "203.0.113.55"},
        )
        statuses.append(r.status_code)
    assert statuses[-1] == 429

    # TRUST_PROXY_HEADERS=1 + 신뢰 프록시(127.0.0.1)에서는 X-Forwarded-For 첫 IP 사용
    class _FakeReq:
        remote_addr = "127.0.0.1"
        headers = {"X-Forwarded-For": "198.51.100.77, 10.0.0.1"}

    monkeypatch.setenv("TRUST_PROXY_HEADERS", "1")
    assert security_core.get_trusted_client_ip(_FakeReq()) == "198.51.100.77"
    assert mall_security.get_trusted_client_ip(_FakeReq()) == "198.51.100.77"


def test_mall_max_content_length_returns_json_413(sec_env, monkeypatch):
    monkeypatch.setitem(mall_app.config, "MAX_CONTENT_LENGTH", 1024)
    client = mall_app.test_client()
    r = client.post(
        "/api/orders/lookup",
        data=b"x" * 2048,
        content_type="application/octet-stream",
    )
    assert r.status_code == 413
    assert r.get_json()["ok"] is False


def test_security_headers_csp_permissions_and_cache_control(sec_env):
    obs_client = live_commerce_server.app.test_client()
    mall_client = mall_app.test_client()

    # OBS 민감 페이지(/admin/login)
    r_adm = obs_client.get("/admin/login")
    assert "no-store" in (r_adm.headers.get("Cache-Control") or "")
    assert "frame-ancestors 'self'" in (r_adm.headers.get("Content-Security-Policy") or "")
    assert "camera=()" in (r_adm.headers.get("Permissions-Policy") or "")

    # OBS 오버레이(/overlay/obs) -> framing 예외 허용
    r_ov = obs_client.get("/overlay/obs")
    assert "frame-ancestors" not in (r_ov.headers.get("Content-Security-Policy") or "")
    assert r_ov.headers.get("X-Frame-Options") is None

    # 카메라 페이지(/cam) -> camera=(self), microphone=(self) 허용
    cam_tok = live_commerce_server.get_studio_cam_token()
    r_cam = obs_client.get(f"/cam?cam_token={cam_tok}")
    assert r_cam.status_code == 200
    assert "camera=(self)" in (r_cam.headers.get("Permissions-Policy") or "")
    assert "microphone=(self)" in (r_cam.headers.get("Permissions-Policy") or "")

    # 쇼핑몰 민감 페이지(/auth/login) -> no-store + camera=() + frame-ancestors 'self'
    r_mall = mall_client.get("/auth/login")
    assert "no-store" in (r_mall.headers.get("Cache-Control") or "")
    assert "camera=()" in (r_mall.headers.get("Permissions-Policy") or "")
    assert "frame-ancestors 'self'" in (r_mall.headers.get("Content-Security-Policy") or "")


def test_cam_secret_in_memory_cache_zero_db_hits_and_epoch_invalidation(sec_env, monkeypatch):
    reg = obs_database.create_studio_user(
        username="cache_seller",
        email="cache_seller@example.com",
        password="SellerPassword123!",
        display_name="캐시셀러",
        phone="010-1234-5678",
        tenant_slug="cacheseller",
        require_slug=True,
    )
    assert reg.get("ok"), reg
    prov = tenant_provisioning.provision_tenant_for_user(reg["user_id"], base_dir=sec_env["tmp_dir"])
    assert prov.get("ok"), prov

    calls = {"count": 0}
    orig_get_tenant = obs_database.get_tenant_by_slug

    def _counting_get_tenant(slug):
        calls["count"] += 1
        return orig_get_tenant(slug)

    monkeypatch.setattr(obs_database, "get_tenant_by_slug", _counting_get_tenant)

    with live_commerce_server._tenant_cam_secret_cache_lock:
        live_commerce_server._tenant_cam_secret_cache.clear()

    # 첫 호출: 캐시 미스 -> DB 1회
    sec1 = live_commerce_server._get_tenant_cam_secret_cached("cacheseller")
    assert sec1
    assert calls["count"] == 1

    # 반복 호출: 인메모리 캐시 히트 -> 추가 DB 조회 0회
    for _ in range(10):
        assert live_commerce_server._get_tenant_cam_secret_cached("cacheseller") == sec1
    assert calls["count"] == 1

    # epoch 갱신 -> 즉시 무효화되어 DB 1회 재조회
    tenant_runtime.bump_tenant_token_epoch("cacheseller")
    assert live_commerce_server._get_tenant_cam_secret_cached("cacheseller") == sec1
    assert calls["count"] == 2
