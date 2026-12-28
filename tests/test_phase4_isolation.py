# -*- coding: utf-8 -*-
"""
Phase 4 교차 침투 검증 테스트: 6대 격리 완성 검증
1. 데이터 DB 분리 (contextvars 기반 obs.db / mall.db 격리, set_db_path 다중 테넌트 차단, mall_ops 분리)
2. 고객 세션 및 비회원 인증 세션 교차 차단 + tenantStorageKey 주입 확인
3. cam_token / ov_token / live_order_token / sync_secret / webhook_secret 교차 차단 (403)
4. SSE 상태 버전(state_version / Condition) 및 state-lite ETag 격리
5. /static/uploads/archives/ 직접 접근 차단 및 인증 다운로드 허용 + 테넌트 업로드 경로 격리
6. 서버 런타임 싱글턴(camera_channels, webrtc_sessions, platform_tracker, broadcast_reset_seq, 토큰 캐시) 격리
"""

import io
import json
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
import mall_ops
import tenant_provisioning
import tenant_runtime
from shopping_mall import app as mall_app_mod


@pytest.fixture
def isolated_env(monkeypatch):
    tmp_dir = tempfile.mkdtemp(prefix="phase4_test_")
    obs_db_path = os.path.join(tmp_dir, "live_commerce.db")
    mall_db_path = os.path.join(tmp_dir, "shopping_mall.db")

    monkeypatch.setattr(database, "DB_PATH", obs_db_path)
    database.init_db(reset=True, db_path=obs_db_path)
    database.ensure_default_studio_admin()

    monkeypatch.setattr(mall_database, "MALL_DB_PATH", mall_db_path)
    mall_database.init_mall_db(db_path=mall_db_path, create_default_admin=True)

    tenant_runtime._tenant_token_epochs.clear()
    tenant_runtime._tenant_stream_stopped.clear()
    tenant_runtime._tenant_runtime_states.clear()
    live_commerce_server._cached_tenant_cam_tokens.clear()
    live_commerce_server._cached_tenant_ov_tokens.clear()

    live_commerce_server.app.config["TESTING"] = True
    mall_app_mod.app.config["TESTING"] = True
    try:
        yield tmp_dir
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _create_and_provision(slug: str, username: str, base_dir: str) -> tuple[dict, dict]:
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
    prov = tenant_provisioning.provision_tenant_for_user(uid, base_dir=base_dir)
    assert prov.get("ok"), prov
    return database.get_studio_user_by_id(uid), database.get_tenant_by_slug(slug)


def _login_studio_user(client, username: str, password: str = "Password123!"):
    r_get = client.get("/auth/login")
    assert r_get.status_code == 200
    with client.session_transaction() as sess:
        csrf_tok = sess.get("_csrf_token") or ""
    if not csrf_tok:
        import security_core
        with live_commerce_server.app.test_request_context():
            csrf_tok = security_core.get_csrf_token(sess)
    return client.post(
        "/auth/login",
        data={"login_id": username, "password": password, "csrf_token": csrf_tok},
        follow_redirects=False,
    )


def test_data_db_isolation_and_set_db_path_guard(isolated_env):
    _, t_a = _create_and_provision("alpha", "user_alpha", isolated_env)
    _, t_b = _create_and_provision("beta", "user_beta", isolated_env)

    # 1) 테넌트 A 컨텍스트에 상품 추가
    with mall_database.tenant_mall_db_context(t_a["mall_db_path"], tenant_slug="alpha"):
        res_a = mall_database.create_mall_product({
            "num": 101,
            "name": "알파 전용 상품",
            "price": 15000,
            "options": [{"color": "Black", "size": "F", "stock": 10}],
        })
        assert res_a.get("ok"), res_a
        with pytest.raises(RuntimeError):
            mall_database.set_db_path(t_b["mall_db_path"])

    # 2) HTTP 카탈로그 조회 시 A 상품이 B 및 본사 몰에 미노출
    client = live_commerce_server.app.test_client()
    r_a = client.get("/alpha/mall/api/catalog")
    r_b = client.get("/beta/mall/api/catalog")
    assert r_a.status_code == 200
    assert r_b.status_code == 200
    names_a = [p["name"] for p in (r_a.get_json() or {}).get("products", [])]
    names_b = [p["name"] for p in (r_b.get_json() or {}).get("products", [])]
    assert "알파 전용 상품" in names_a
    assert "알파 전용 상품" not in names_b

    hq_names = [p["name"] for p in mall_database.get_all_mall_products()]
    assert "알파 전용 상품" not in hq_names

    # 3) OBS DB contextvars 격리 및 CloudMallSyncWorker 타깃 분리
    with database.tenant_obs_db_context(t_a["obs_db_path"], tenant_slug="alpha"):
        database.add_product({"num": 77, "name": "알파 OBS 상품", "price": 9900, "options": []})
        cfg_a = database.get_cloud_mall_config()
        assert "/alpha/mall" in cfg_a["mall_url"]
        assert ":6001" not in cfg_a["mall_url"]
        assert cfg_a["sync_secret"] == t_a["sync_secret"]

    with database.tenant_obs_db_context(t_b["obs_db_path"], tenant_slug="beta"):
        b_prods = database.get_all_products()
        assert all(p["name"] != "알파 OBS 상품" for p in b_prods)

    # 4) mall_ops 백업 분리 확인
    bak_a = mall_ops.backup_mall_database(db_path=t_a["mall_db_path"])
    assert bak_a["ok"]
    assert os.path.dirname(t_a["mall_db_path"]) in bak_a["path"]
    assert not os.path.exists(os.path.join(os.path.dirname(t_b["mall_db_path"]), "backups", bak_a["filename"]))


def test_customer_and_guest_session_isolation(isolated_env):
    _, t_a = _create_and_provision("alpha", "user_alpha", isolated_env)
    _create_and_provision("beta", "user_beta", isolated_env)

    # A 몰 고객 가입 + 상품 + 비회원 주문 생성
    with mall_database.tenant_mall_db_context(t_a["mall_db_path"], tenant_slug="alpha"):
        u_res = mall_database.create_mall_user(
            email="buyer_a@example.com",
            password="Password123!",
            name="알파구매자",
            phone="010-2222-3333",
        )
        assert u_res.get("ok"), u_res
        mall_database.create_mall_product({
            "num": 201,
            "name": "알파 상품201",
            "price": 20000,
            "options": [{"color": "White", "size": "M", "stock": 5}],
        })
        ord_res = mall_database.create_mall_order({
            "buyer_name": "비회원A",
            "buyer_phone": "010-9999-8888",
            "address": "서울시 강남구 테스트로 1",
            "guest_password": "abcd",
            "is_guest": True,
            "payment_method": "BANK",
            "items": [{"product_num": 201, "color": "White", "size": "M", "quantity": 1}],
        })
        assert ord_res.get("ok"), ord_res
        guest_code = ord_res["order_code"]

    client = live_commerce_server.app.test_client()

    # A 몰 로그인 및 쿠키 Path 격리 확인
    login_resp = client.post(
        "/alpha/mall/auth/login",
        json={"email": "buyer_a@example.com", "password": "Password123!"},
    )
    assert login_resp.status_code == 200
    set_cookies = login_resp.headers.getlist("Set-Cookie")
    assert any("Path=/alpha/mall" in c for c in set_cookies), set_cookies

    # A 몰 HTML에 tenantStorageKey 주입 확인
    home_a = client.get("/alpha/mall/")
    assert home_a.status_code == 200
    home_html = home_a.get_data(as_text=True)
    assert "tenantStorageKey" in home_html
    assert '"alpha"' in home_html

    # A 세션으로 B 몰 고객 전용 페이지 접근 시 차단/미인증 처리
    mypage_b = client.get("/beta/mall/mypage", follow_redirects=False)
    assert mypage_b.status_code in (302, 401, 403)

    # A 몰에서 비회원 주문 3중 검증 후 B 몰 주문조회 시 A 주문 미노출
    lookup_a = client.post(
        "/alpha/mall/orders",
        data={"order_code": guest_code, "buyer_phone": "010-9999-8888", "guest_password": "abcd"},
    )
    assert lookup_a.status_code == 200
    assert guest_code in lookup_a.get_data(as_text=True)

    orders_b = client.get("/beta/mall/orders")
    assert orders_b.status_code == 200
    assert guest_code not in orders_b.get_data(as_text=True)


def test_signed_tokens_and_secrets_cross_tenant_blocked(isolated_env):
    _, t_a = _create_and_provision("alpha", "user_alpha", isolated_env)
    _, t_b = _create_and_provision("beta", "user_beta", isolated_env)

    cam_tok_a = live_commerce_server.get_studio_cam_token(force_new=True, tenant_slug="alpha")
    ov_tok_a = live_commerce_server.get_studio_overlay_token(force_new=True, tenant_slug="alpha")

    client = live_commerce_server.app.test_client()

    # A의 cam_token으로 A 접근 허용, B 접근 403 차단
    assert client.get(f"/alpha/obs/api/camera/host-info?cam_token={cam_tok_a}").status_code == 200
    assert client.get(f"/beta/obs/api/camera/host-info?cam_token={cam_tok_a}").status_code == 403
    assert client.get(f"/beta/obs/cam?cam_token={cam_tok_a}").status_code == 403

    # A의 ov_token으로 A 접근 허용, B 접근 403 차단
    assert client.get(f"/alpha/obs/api/overlay/data?ov_token={ov_tok_a}").status_code == 200
    assert client.get(f"/beta/obs/api/overlay/data?ov_token={ov_tok_a}").status_code == 403
    assert client.get(f"/beta/obs/overlay?ov_token={ov_tok_a}").status_code == 403

    # A의 live_order_token 발급 후 B의 /api/orders/create 호출 시 403 차단
    live_a = client.get("/alpha/mall/live", follow_redirects=True)
    assert live_a.status_code == 200
    import html as _html
    import re
    m = re.search(r'data-live-order-token="([^"]+)"', live_a.get_data(as_text=True))
    assert m, "live_order_token not found in /alpha/mall/live"
    live_tok_a = json.loads(_html.unescape(m.group(1)))
    assert live_tok_a

    order_cross = client.post(
        "/beta/mall/api/orders/create",
        json={
            "live_order_token": live_tok_a,
            "buyer_name": "공격자",
            "buyer_phone": "010-0000-1111",
            "items": [],
        },
    )
    assert order_cross.status_code == 403
    assert (order_cross.get_json() or {}).get("code") == "INVALID_LIVE_TOKEN"

    # A의 sync_secret으로 B의 /api/sync/from-obs 및 /api/sync/pending-orders 호출 시 403 차단
    sync_cross = client.post(
        "/beta/mall/api/sync/from-obs",
        headers={"X-Mall-Sync-Secret": t_a["sync_secret"]},
        json={"action": "heartbeat", "is_live": True},
    )
    assert sync_cross.status_code == 403

    pending_cross = client.get(
        "/beta/mall/api/sync/pending-orders",
        headers={"X-Mall-Sync-Secret": t_a["sync_secret"]},
    )
    assert pending_cross.status_code == 403

    # B의 정상 sync_secret은 200 허용
    pending_ok = client.get(
        "/beta/mall/api/sync/pending-orders",
        headers={"X-Mall-Sync-Secret": t_b["sync_secret"]},
    )
    assert pending_ok.status_code == 200

    # A의 webhook_secret으로 B의 /webhook 호출 시 403 차단
    wh_cross = client.post(
        "/beta/obs/webhook",
        headers={"X-Webhook-Secret": t_a["webhook_secret"]},
        json={"sender": "test", "message": "hello"},
    )
    assert wh_cross.status_code == 403


def test_sse_state_and_condition_isolation(isolated_env):
    _, t_a = _create_and_provision("alpha", "user_alpha", isolated_env)
    _, t_b = _create_and_provision("beta", "user_beta", isolated_env)

    cond_a = mall_database.get_state_cond("alpha")
    cond_b = mall_database.get_state_cond("beta")
    cond_hq = mall_database.get_state_cond("__hq__")
    assert cond_a is not cond_b
    assert cond_a is not cond_hq

    client = live_commerce_server.app.test_client()
    r_a1 = client.get("/alpha/mall/api/live/state-lite")
    r_b1 = client.get("/beta/mall/api/live/state-lite")
    assert r_a1.status_code == 200
    assert r_b1.status_code == 200
    ver_a1 = (r_a1.get_json() or {})["state_version"]
    ver_b1 = (r_b1.get_json() or {})["state_version"]

    # B 테넌트만 상태 버전 증가 (초기 state_version=1 이후 증가 검증)
    with mall_database.tenant_mall_db_context(t_b["mall_db_path"], tenant_slug="beta"):
        mall_database.bump_state_version()
        mall_database.bump_state_version()

    r_a2 = client.get("/alpha/mall/api/live/state-lite")
    r_b2 = client.get("/beta/mall/api/live/state-lite")
    assert (r_a2.get_json() or {})["state_version"] == ver_a1
    assert (r_b2.get_json() or {})["state_version"] == ver_b1 + 1


def test_private_archive_blocked_and_authenticated_download_allowed(isolated_env, monkeypatch):
    _, t_a = _create_and_provision("alpha", "user_alpha", isolated_env)
    _create_and_provision("beta", "user_beta", isolated_env)

    client = live_commerce_server.app.test_client()

    # 1) /static/uploads/archives/ 직접 접근 차단 (403)
    direct_resp = client.get("/static/uploads/archives/broadcast_session_1.xlsx")
    assert direct_resp.status_code == 403

    # 2) 미인증 상태로 /alpha/obs/api/broadcast/history/1/excel 호출 시 401
    unauth_resp = client.get("/alpha/obs/api/broadcast/history/1/excel")
    assert unauth_resp.status_code == 401

    # 3) A의 obs.db에 더미 세션 1건 생성 후 A 로그인 -> 인증 다운로드 허용 (비공개 data/tenants/alpha/archives/ 저장)
    with database.tenant_obs_db_context(t_a["obs_db_path"], tenant_slug="alpha"):
        conn = database.get_connection()
        try:
            conn.execute(
                "INSERT INTO broadcast_sessions (id, title, total_orders, total_revenue, started_at, ended_at) VALUES (1, '테스트방송', 0, 0, '2026-12-14 00:00:00', '2026-12-14 01:00:00')"
            )
            conn.commit()
        finally:
            conn.close()

    # openpyxl 미설치 테스트 환경 대비 최소 스텁
    if database.openpyxl is None:
        class _FakeSheet:
            title = ""
            def append(self, row): pass
        class _FakeWB:
            def __init__(self): self.active = _FakeSheet()
            def create_sheet(self, title=""): return _FakeSheet()
            def save(self, p):
                with open(p, "wb") as f:
                    f.write(b"PK\x03\x04FAKE_XLSX")
        class _FakeOpenpyxl:
            Workbook = _FakeWB
        monkeypatch.setattr(database, "openpyxl", _FakeOpenpyxl())

    # A 로그인 먼저 수행 후 app.root_path를 tmp_dir로 격리하여 실제 저장 위치 검증
    c_a = live_commerce_server.app.test_client()
    login_a = _login_studio_user(c_a, "user_alpha")
    assert login_a.status_code in (200, 302)

    monkeypatch.setattr(live_commerce_server.app, "root_path", isolated_env)

    dl_a = c_a.get("/alpha/obs/api/broadcast/history/1/excel")
    assert dl_a.status_code == 200
    expected_private_xlsx = os.path.join(isolated_env, "data", "tenants", "alpha", "archives", "broadcast_session_1.xlsx")
    assert os.path.exists(expected_private_xlsx)
    assert not os.path.exists(os.path.join(isolated_env, "static", "uploads", "archives", "broadcast_session_1.xlsx"))

    # A 로그인 상태에서 B 아카이브 요청 시 403 차단
    dl_cross = c_a.get("/beta/obs/api/broadcast/history/1/excel")
    assert dl_cross.status_code == 403

    # 4) 업로드 이미지 테넌트 경로 분리 & 경로 이탈 차단
    with c_a.session_transaction() as sess:
        csrf_a = sess.get("_csrf_token") or ""
    up_resp = c_a.post(
        "/alpha/obs/api/upload/image",
        headers={"X-CSRF-Token": csrf_a},
        data={"image": (io.BytesIO(b"fakeimg"), "sample.png")},
        content_type="multipart/form-data",
    )
    assert up_resp.status_code == 200
    up_url = (up_resp.get_json() or {}).get("url") or ""
    assert up_url.startswith("/static/uploads/tenants/alpha/products/")

    trav_resp = c_a.get("/static/uploads/tenants/alpha/products/../../secret.txt")
    assert trav_resp.status_code in (403, 404)


def test_runtime_singletons_isolated_per_tenant(isolated_env):
    _, t_a = _create_and_provision("alpha", "user_alpha", isolated_env)
    _, t_b = _create_and_provision("beta", "user_beta", isolated_env)

    with database.tenant_obs_db_context(t_a["obs_db_path"], tenant_slug="alpha"):
        live_commerce_server.camera_channels[1]["seq"] = 42
        live_commerce_server.camera_channels[1]["source"] = "alpha_cam"
        live_commerce_server.webrtc_sessions["peer_a"] = {"cam": 1}
        live_commerce_server.platform_tracker.record_chat("youtube", "tester_a", "안녕", "일반", "")
        seq_a = live_commerce_server._bump_broadcast_reset_seq()

    with database.tenant_obs_db_context(t_b["obs_db_path"], tenant_slug="beta"):
        assert live_commerce_server.camera_channels[1]["seq"] == 0
        assert live_commerce_server.camera_channels[1]["source"] == "none"
        assert "peer_a" not in live_commerce_server.webrtc_sessions
        assert live_commerce_server._get_broadcast_reset_seq() != seq_a

    # BroadcastChannel 네임스페이스 분리 확인
    c_a = live_commerce_server.app.test_client()
    _login_studio_user(c_a, "user_alpha")
    studio_a = c_a.get("/alpha/obs/studio")
    assert studio_a.status_code == 200
    assert "obs_overlay_sync:" in studio_a.get_data(as_text=True)


def test_host_prompter_and_site_controller_tenant_isolation(isolated_env, monkeypatch):
    _, t_a = _create_and_provision("alpha", "user_alpha", isolated_env)
    _, t_b = _create_and_provision("beta", "user_beta", isolated_env)

    # 단위 테스트 중 실제 Playwright 브라우저 워커 기동 방지
    monkeypatch.setattr(live_commerce_server.HostSiteMirrorManager, "_ensure_worker", lambda self: None)

    c_a = live_commerce_server.app.test_client()
    c_b = live_commerce_server.app.test_client()
    assert _login_studio_user(c_a, "user_alpha").status_code in (200, 302)
    assert _login_studio_user(c_b, "user_beta").status_code in (200, 302)

    # 1) 쇼호스트 프롬프트 HTML 내 테넌트 경로 바인딩 검증
    host_a = c_a.get("/alpha/obs/host")
    assert host_a.status_code == 200
    host_html = host_a.get_data(as_text=True)
    assert "/alpha/obs/overlay?mode=monitor" in host_html
    assert 'src="/overlay/obs?mode=monitor"' not in host_html
    assert "obsUrl('/host/site-controller?url='" in host_html
    assert "obsUrl('/api/host/site-mirror/frame.jpg?t='" in host_html
    assert "window.__OBS_BASE_URL__" in host_html

    # 2) 사이트 컨트롤러 HTML 내 테넌트 경로 바인딩 검증
    ctrl_a = c_a.get("/alpha/obs/host/site-controller")
    assert ctrl_a.status_code == 200
    ctrl_html = ctrl_a.get_data(as_text=True)
    assert "/alpha/obs/api/host/site-mirror/frame.jpg?t=0" in ctrl_html
    assert 'src="/api/host/site-mirror/frame.jpg?t=0"' not in ctrl_html
    assert "obsUrl('/api/host/site-mirror/frame.jpg?t='" in ctrl_html

    # 3) 회원 A가 view-mode 전환 시 회원 B의 view-mode 및 host/data가 격리됨
    with c_a.session_transaction() as sess:
        csrf_a = sess.get("_csrf_token") or ""
    vm_a = c_a.post(
        "/alpha/obs/api/host/view-mode",
        headers={"X-CSRF-Token": csrf_a},
        json={"mode": "YOUTUBE", "url": "https://www.youtube.com/watch?v=alpha123"},
    )
    assert vm_a.status_code == 200
    vm_a_data = vm_a.get_json() or {}
    assert vm_a_data["host_view_mode"]["mode"] == "YOUTUBE"
    assert vm_a_data["site_mirror"]["active"] is True

    data_b = c_b.get("/beta/obs/api/host/data?v=site2")
    assert data_b.status_code == 200
    b_json = data_b.get_json() or {}
    assert b_json["host_view_mode"]["mode"] == "MONITOR"
    assert b_json["site_mirror"]["active"] is False

    # 4) 구버전 /host 강제 리로드 경로도 테넌트 경로(/alpha/obs/host)를 사용함
    legacy_a = c_a.get(
        "/alpha/obs/api/host/data",
        headers={"Referer": "http://localhost/alpha/obs/host"},
    )
    assert legacy_a.status_code == 200
    pinned_q = ((legacy_a.get_json() or {}).get("pinned_question") or {}).get("question") or ""
    assert "/alpha/obs/host?r=" in pinned_q

    # 5) 회원 B의 site_mirror를 켠 뒤 회원 A teardown 시 B는 유지되고 A만 종료됨
    with c_b.session_transaction() as sess:
        csrf_b = sess.get("_csrf_token") or ""
    vm_b = c_b.post(
        "/beta/obs/api/host/view-mode",
        headers={"X-CSRF-Token": csrf_b},
        json={"mode": "TIKTOK", "url": "https://www.tiktok.com/@beta"},
    )
    assert vm_b.status_code == 200
    assert (vm_b.get_json() or {})["site_mirror"]["active"] is True

    td_a = live_commerce_server._teardown_live_server_runtime_for_tenant("alpha", "test_teardown")
    assert "host_site_mirror" in td_a["stopped"]

    with database.tenant_obs_db_context(t_a["obs_db_path"], tenant_slug="alpha"):
        assert live_commerce_server.host_site_mirror.active is False
    with database.tenant_obs_db_context(t_b["obs_db_path"], tenant_slug="beta"):
        assert live_commerce_server.host_site_mirror.active is True


def test_history_excel_and_audio_diagnostics_obs_url_contract():
    """[P0-1] unified_studio_obs.js 엑셀 다운로드 href 및 unified_studio.html 오디오 기록 버튼의 obsUrl() 라우팅 정적 계약 검증."""
    obs_js_path = os.path.join(ROOT_DIR, "static", "js", "unified_studio_obs.js")
    studio_html_path = os.path.join(ROOT_DIR, "templates", "unified_studio.html")

    with open(obs_js_path, "r", encoding="utf-8") as f:
        obs_js = f.read()
    with open(studio_html_path, "r", encoding="utf-8") as f:
        studio_html = f.read()

    assert "dlBtn.href = obsUrl(`/api/broadcast/history/${sess.id}/excel`)" in obs_js
    assert "dlBtn.href = `/api/broadcast/history/${sess.id}/excel`" not in obs_js
    assert "StudioCommon.obsUrl('/api/youtube/audio-diagnostics?history=1')" in studio_html


def test_tenant_broadcast_history_excel_download_empty_and_none_fields(isolated_env, monkeypatch):
    """[P0-1] 테넌트(/alpha/obs) 이전 방송 기록 엑셀 다운로드: 주문 0건 및 None/비정형 숫자 필드 포함 시 HTTP 200 (.xlsx) 반환 검증."""
    _, t_a = _create_and_provision("alpha", "user_alpha", isolated_env)

    orders_edge = [
        {
            "order_time": "2026-12-28 10:00:00",
            "platform": "YOUTUBE",
            "buyer_name": "널고객",
            "item_name": "테스트상품A",
            "color": "Black",
            "size": "M",
            "quantity": None,
            "unit_price": None,
            "unit_cost": None,
            "profit": None,
            "status": "PENDING",
            "raw_message": "주문",
            "reply_text": "안내",
        },
        {
            "order_time": "2026-12-28 10:05:00",
            "platform": "TIKTOK",
            "buyer_name": "비정형고객",
            "item_name": "테스트상품B",
            "color": "White",
            "size": "L",
            "quantity": "  ",
            "unit_price": "1,000",
            "unit_cost": "500.0",
            "profit": "N/A",
            "status": "CONFIRMED",
            "raw_message": "1개 주문",
            "reply_text": "완료",
        },
    ]

    with database.tenant_obs_db_context(t_a["obs_db_path"], tenant_slug="alpha"):
        conn = database.get_connection()
        try:
            conn.execute(
                """
                INSERT INTO broadcast_sessions (
                    id, title, total_orders, total_revenue, orders_json, started_at, ended_at
                ) VALUES (10, '주문0건방송', 0, 0, '[]', '2026-12-28 09:00:00', '2026-12-28 09:30:00')
                """
            )
            conn.execute(
                """
                INSERT INTO broadcast_sessions (
                    id, title, total_orders, total_revenue, orders_json, started_at, ended_at
                ) VALUES (11, '엣지필드방송', 2, 1000, ?, '2026-12-28 10:00:00', '2026-12-28 10:30:00')
                """,
                (json.dumps(orders_edge, ensure_ascii=False),),
            )
            conn.commit()
        finally:
            conn.close()

    captured_rows = []
    if database.openpyxl is None:
        class _FakeSheet:
            title = ""

            def append(self, row):
                captured_rows.append(list(row))

        class _FakeWB:
            def __init__(self):
                self.active = _FakeSheet()

            def create_sheet(self, title=""):
                return _FakeSheet()

            def save(self, p):
                with open(p, "wb") as f:
                    f.write(b"PK\x03\x04FAKE_XLSX")

        class _FakeOpenpyxl:
            Workbook = _FakeWB

        monkeypatch.setattr(database, "openpyxl", _FakeOpenpyxl())

    c_a = live_commerce_server.app.test_client()
    login_a = _login_studio_user(c_a, "user_alpha")
    assert login_a.status_code in (200, 302)

    monkeypatch.setattr(live_commerce_server.app, "root_path", isolated_env)

    # 1) 주문 0건 세션 다운로드 -> 200 + .xlsx 파일 생성
    r_empty = c_a.get("/alpha/obs/api/broadcast/history/10/excel")
    assert r_empty.status_code == 200
    assert ".xlsx" in (r_empty.headers.get("Content-Disposition") or "")
    xlsx_empty = os.path.join(isolated_env, "data", "tenants", "alpha", "archives", "broadcast_session_10.xlsx")
    assert os.path.exists(xlsx_empty)

    # 2) None / 공백 / 콤마 / 실수문자 / 비숫자 주문행 포함 세션 다운로드 -> 200 + .xlsx 파일 생성
    captured_rows.clear()
    r_edge = c_a.get("/alpha/obs/api/broadcast/history/11/excel")
    assert r_edge.status_code == 200
    assert ".xlsx" in (r_edge.headers.get("Content-Disposition") or "")
    xlsx_edge = os.path.join(isolated_env, "data", "tenants", "alpha", "archives", "broadcast_session_11.xlsx")
    assert os.path.exists(xlsx_edge)

    if captured_rows:
        # header + 2 rows (reversed from orders_edge)
        assert len(captured_rows) == 3
        data_rows = {row[2]: row for row in captured_rows[1:]}
        assert data_rows["널고객"][6:10] == [1, 0, 0, 0]
        assert data_rows["비정형고객"][6:10] == [1, 1000, 500, 0]
