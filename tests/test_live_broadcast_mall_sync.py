# -*- coding: utf-8 -*-
"""
라이브 방송 시작 즉시 독립/본사 쇼핑몰 연동(is_live=True, 핀 상품, 하트비트 워커 가동) 검증 테스트:
- YouTube / TikTok / Instagram / Simulcast RTMP 시작 API가 is_any_platform_verified_live()=False 인 상태에서도
  즉시 database.sync_to_shopping_mall("live_state", snap) 및 cloud_mall_sync_worker.start() 를 호출하는지 검증
- mark_live_broadcast_started() 가 전체 스냅샷 + product + heartbeat=True 를 푸시하고 워커를 기동하는지 검증
- shopping_mall/app.py 의 POST /api/sync/from-obs 통합 테스트:
  HTTP 200, GET /api/live/state-lite (is_live=True, selected_product 존재), 비관리자 GET /live HTTP 200 확인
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


@pytest.fixture
def isolated_env(monkeypatch):
    tmp_dir = tempfile.mkdtemp(prefix="live_mall_sync_")
    obs_db = os.path.join(tmp_dir, "live_commerce.db")
    mall_db = os.path.join(tmp_dir, "shopping_mall.db")
    monkeypatch.setattr(database, "DB_PATH", obs_db)
    database.init_db(reset=True, db_path=obs_db)
    database.ensure_default_studio_admin()
    admin_res = database.create_studio_user_by_admin(
        username="sync_admin",
        email="sync_admin@example.com",
        password="AdminPassword123!",
        display_name="싱크관리자",
        role="ADMIN",
        status="APPROVED",
    )
    assert admin_res.get("ok"), admin_res
    admin_user = database.get_studio_user_by_id(admin_res["user_id"])

    monkeypatch.setattr(mall_database, "MALL_DB_PATH", mall_db)
    mall_database.init_mall_db(db_path=mall_db, create_default_admin=True)
    monkeypatch.setattr(tenant_provisioning, "PROJECT_ROOT", tmp_dir)
    tenant_runtime._tenant_token_epochs.clear()
    tenant_runtime._tenant_stream_stopped.clear()
    tenant_runtime._tenant_runtime_states.clear()
    security_core.rate_limiter._hits.clear()

    # 샘플 상품 등록 및 핀 고정 (테스트 중 실제 localhost:6001 웹훅 호출 방지)
    with monkeypatch.context() as m:
        m.setattr(database, "sync_to_shopping_mall", lambda *args, **kwargs: None)
        pid = database.add_product({
            "num": 7,
            "name": "라이브 특가 크림",
            "price": 39000,
            "live_price": 29000,
            "cost_price": 15000,
            "options": [{"color": "기본", "size": "50ml", "stock": 50}],
        })
        assert pid
        database.set_overlay_state("pinned_product_num", 7)

    live_commerce_server.app.config["TESTING"] = True
    try:
        yield live_commerce_server.app, admin_user
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _make_admin_client(app, admin_user):
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["studio_user_id"] = admin_user["id"]
        sess["studio_role"] = admin_user["role"]
        sess["studio_username"] = admin_user["username"]
        sess["studio_tenant_slug"] = ""
        sess["_csrf_token"] = "csrf-sync-ok"
    return client


def test_rtmp_starts_sync_immediately_without_verified_live(isolated_env, monkeypatch):
    app, admin_user = isolated_env
    client = _make_admin_client(app, admin_user)
    headers = {"X-CSRF-Token": "csrf-sync-ok", "Content-Type": "application/json"}

    sync_calls = []
    worker_starts = []

    monkeypatch.setattr(
        database,
        "sync_to_shopping_mall",
        lambda action, payload=None, blocking=False: sync_calls.append((action, dict(payload or {}))),
    )
    monkeypatch.setattr(
        live_commerce_server.cloud_mall_sync_worker._target(),
        "start",
        lambda: worker_starts.append(True),
    )
    monkeypatch.setattr(live_commerce_server, "is_any_platform_verified_live", lambda: False)
    monkeypatch.setattr(live_commerce_server, "_trigger_youtube_background_onair", lambda: None)

    for streamer_attr in ("youtube_direct_streamer", "tiktok_direct_streamer", "instagram_direct_streamer"):
        streamer = getattr(live_commerce_server, streamer_attr)._target()
        monkeypatch.setattr(streamer, "start", lambda **kwargs: {"ok": True, "message": "started"})
        monkeypatch.setattr(streamer, "get_state", lambda: {"active": True})

    # 1. YouTube RTMP start
    sync_calls.clear()
    worker_starts.clear()
    r_yt = client.post(
        "/api/youtube/rtmp/start",
        json={"stream_key": "yt-test-key", "title": "유튜브 즉시연동 테스트", "skip_chat_poller": True},
        headers=headers,
    )
    assert r_yt.status_code == 200
    assert any(a == "live_state" and "is_live" in p for a, p in sync_calls)
    live_action, live_snap = next((a, p) for a, p in sync_calls if a == "live_state" and "is_live" in p)
    assert live_action == "live_state"
    assert live_snap["is_live"] is True
    assert live_snap["heartbeat"] is True
    assert live_snap["broadcast_title"] == "유튜브 즉시연동 테스트"
    assert live_snap["pinned_product_num"] == 7
    assert isinstance(live_snap.get("product"), dict)
    assert live_snap["product"]["num"] == 7
    assert len(worker_starts) == 1

    # 2. TikTok RTMP start
    sync_calls.clear()
    worker_starts.clear()
    r_tt = client.post(
        "/api/tiktok/rtmp/start",
        json={"stream_key": "tt-test-key", "title": "틱톡 즉시연동 테스트"},
        headers=headers,
    )
    assert r_tt.status_code == 200
    tt_snap = next(p for a, p in sync_calls if a == "live_state" and "is_live" in p)
    assert tt_snap["is_live"] is True
    assert tt_snap["heartbeat"] is True
    assert tt_snap["pinned_product_num"] == 7
    assert tt_snap["product"]["num"] == 7
    assert len(worker_starts) == 1

    # 3. Instagram RTMP start
    sync_calls.clear()
    worker_starts.clear()
    r_ig = client.post(
        "/api/instagram/rtmp/start",
        json={"stream_key": "ig-test-key", "title": "인스타 즉시연동 테스트"},
        headers=headers,
    )
    assert r_ig.status_code == 200
    ig_snap = next(p for a, p in sync_calls if a == "live_state" and "is_live" in p)
    assert ig_snap["is_live"] is True
    assert ig_snap["heartbeat"] is True
    assert ig_snap["pinned_product_num"] == 7
    assert ig_snap["product"]["num"] == 7
    assert len(worker_starts) == 1

    # 4. Simulcast RTMP start
    sync_calls.clear()
    worker_starts.clear()
    r_sim = client.post(
        "/api/simulcast/rtmp/start",
        json={"yt_stream_key": "yt-sim-key", "title": "동시송출 즉시연동 테스트", "skip_chat_poller": True},
        headers=headers,
    )
    assert r_sim.status_code == 200
    sim_snap = next(p for a, p in sync_calls if a == "live_state" and "is_live" in p)
    assert sim_snap["is_live"] is True
    assert sim_snap["heartbeat"] is True
    assert sim_snap["broadcast_title"] == "동시송출 즉시연동 테스트"
    assert sim_snap["pinned_product_num"] == 7
    assert sim_snap["product"]["num"] == 7
    assert len(worker_starts) == 1


def test_mark_live_broadcast_started_pushes_full_snapshot_and_starts_worker(isolated_env, monkeypatch):
    _app, _admin_user = isolated_env
    sync_calls = []
    worker_starts = []
    monkeypatch.setattr(
        database,
        "sync_to_shopping_mall",
        lambda action, payload=None, blocking=False: sync_calls.append((action, dict(payload or {}))),
    )
    monkeypatch.setattr(
        live_commerce_server.cloud_mall_sync_worker._target(),
        "start",
        lambda: worker_starts.append(True),
    )

    live_commerce_server.mark_live_broadcast_started(title="특가 방송")
    assert database.get_overlay_state("broadcast_started_at", None) is not None
    assert database.get_overlay_state("simulcast_unified_title", None) == "특가 방송"
    snap = next(p for a, p in sync_calls if a == "live_state" and "is_live" in p)
    assert snap["is_live"] is True
    assert snap["heartbeat"] is True
    assert snap["broadcast_title"] == "특가 방송"
    assert "live_urls" in snap
    assert "youtube_embed_url" in snap
    assert snap["pinned_product_num"] == 7
    assert snap["product"]["num"] == 7
    assert len(worker_starts) == 1


def test_shopping_mall_sync_from_obs_integration(isolated_env, monkeypatch):
    _app, _admin_user = isolated_env
    import app as mall_app_mod

    monkeypatch.setenv("MALL_SYNC_SECRET", "test-mall-secret")
    monkeypatch.setattr(mall_app_mod, "MALL_SYNC_SECRET", "test-mall-secret", raising=False)
    monkeypatch.setenv("OBS_PULL_ENABLED", "0")
    mall_app_mod.app.config["TESTING"] = True

    emitted = []
    monkeypatch.setattr(
        database,
        "sync_to_shopping_mall",
        lambda action, payload=None, blocking=False: emitted.append((action, dict(payload or {}))),
    )
    monkeypatch.setattr(live_commerce_server.cloud_mall_sync_worker._target(), "start", lambda: None)

    live_commerce_server._sync_mall_live_started(title="통합 테스트 방송")
    assert emitted, "No sync payload emitted"
    action, snap = emitted[-1]
    assert action == "live_state"

    body = dict(snap)
    body["action"] = action
    mall_client = mall_app_mod.app.test_client()
    r_sync = mall_client.post(
        "/api/sync/from-obs",
        json=body,
        headers={"X-Mall-Sync-Secret": "test-mall-secret"},
    )
    assert r_sync.status_code == 200, r_sync.get_data(as_text=True)
    assert r_sync.get_json()["status"] == "ok"

    r_lite = mall_client.get("/api/live/state-lite")
    assert r_lite.status_code == 200
    lite = r_lite.get_json()
    assert lite["is_live"] is True
    assert lite["broadcast_title"] == "통합 테스트 방송"
    assert isinstance(lite.get("selected_product"), dict)
    assert lite["selected_product"]["num"] == 7

    # 비관리자(비로그인) 사용자가 /live 접근 시 홈으로 리다이렉트(302)되지 않고 200 응답
    r_live = mall_client.get("/live")
    assert r_live.status_code == 200
