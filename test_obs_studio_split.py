# -*- coding: utf-8 -*-
"""
통합 웹방송 관제탑 · OBS 오버레이 스튜디오 & 클린 송출창(/overlay/obs) 검증 테스트:
1. /overlay/studio (통합 스튜디오) HTTP 200, 통합 타이틀, 외부 JS 모듈, 16:9 모니터 iframe 검사
2. /overlay/obs (실제 송출 전용 Clean 창) HTTP 200, 시뮬레이터 툴바 제거, BroadcastChannel 수신부 검사
3. /api/overlay/settings GET/POST 환경설정 저장/조회 무결성 검사
4. /api/overlay/ticker 자막 변경 API 검사
5. 포털(/portal), 관제탑(/broadcast), GNB(/inventory)의 통합 /live-studio 링크 일원화 검사
"""

import os
import re
import shutil
import sys
import tempfile
import threading
from contextlib import contextmanager

import pytest
import requests
from werkzeug.serving import make_server

import database
import live_commerce_server
import mall_database
import security_core
import tenant_runtime

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass


@contextmanager
def _managed_studio_client():
    """TEST_BASE_URL이 있으면 해당 서버를 사용하고, 없으면 임시 동적 포트 격리 서버를 기동합니다."""
    env_url = (os.environ.get("TEST_BASE_URL") or "").strip().rstrip("/")
    tmp_dir = None
    server = None
    orig_obs_db = database.DB_PATH
    orig_mall_db = mall_database.MALL_DB_PATH
    orig_testing = live_commerce_server.app.config.get("TESTING", False)

    username = os.environ.get("TEST_STUDIO_USERNAME") or "obs_split_admin"
    password = os.environ.get("TEST_STUDIO_PASSWORD") or "AdminPassword123!"

    if not env_url:
        tmp_dir = tempfile.mkdtemp(prefix="obs_split_test_")
        obs_db_path = os.path.join(tmp_dir, "live_commerce.db")
        mall_db_path = os.path.join(tmp_dir, "shopping_mall.db")
        database.DB_PATH = obs_db_path
        database.init_db(reset=True, db_path=obs_db_path)
        database.ensure_default_studio_admin()
        res = database.create_studio_user_by_admin(
            username=username,
            email=f"{username}@example.com",
            password=password,
            display_name="스튜디오테스터",
            role="ADMIN",
            status="APPROVED",
        )
        assert res.get("ok"), res
        mall_database.MALL_DB_PATH = mall_db_path
        mall_database.init_mall_db(db_path=mall_db_path, create_default_admin=True)
        tenant_runtime._tenant_token_epochs.clear()
        tenant_runtime._tenant_stream_stopped.clear()
        security_core.rate_limiter._hits.clear()
        live_commerce_server.app.config["TESTING"] = True

        server = make_server("127.0.0.1", 0, live_commerce_server.app, threaded=True)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base_url = f"http://127.0.0.1:{server.server_port}"
    else:
        base_url = env_url

    session = requests.Session()
    try:
        login_page = session.get(f"{base_url}/auth/login", timeout=5)
        m = re.search(r'<meta\s+name=["\']csrf-token["\']\s+content=["\']([^"\']*)["\']', login_page.text)
        csrf_tok = m.group(1) if m else ""
        login_resp = session.post(
            f"{base_url}/auth/login",
            json={"login_id": username, "password": password, "csrf_token": csrf_tok},
            headers={"X-CSRF-Token": csrf_tok},
            timeout=5,
        )
        assert login_resp.status_code in (200, 302), f"로그인 실패: {login_resp.status_code}"

        portal_page = session.get(f"{base_url}/portal", timeout=5)
        m2 = re.search(r'<meta\s+name=["\']csrf-token["\']\s+content=["\']([^"\']*)["\']', portal_page.text)
        api_csrf = m2.group(1) if m2 else csrf_tok

        yield base_url, session, api_csrf
    finally:
        session.close()
        if server is not None:
            server.shutdown()
            server.server_close()
        if tmp_dir is not None:
            database.DB_PATH = orig_obs_db
            mall_database.MALL_DB_PATH = orig_mall_db
            live_commerce_server.app.config["TESTING"] = orig_testing
            shutil.rmtree(tmp_dir, ignore_errors=True)


@pytest.fixture(scope="module")
def studio_ctx():
    with _managed_studio_client() as ctx:
        yield ctx


def test_overlay_studio(studio_ctx):
    base_url, session, _ = studio_ctx
    res = session.get(f"{base_url}/overlay/studio", timeout=5)
    assert res.status_code == 200, f"Expected 200, got {res.status_code}"
    html = res.text
    assert "웹방송 관제탑 · OBS 스튜디오" in html, "FAIL: 통합 스튜디오 타이틀 누락"
    assert "컴퓨터 / OBS 실제 화면 불러오기" in html, "FAIL: 실제 화면 불러오기 섹션 누락"
    assert "unified_studio_obs.js" in html, "FAIL: unified_studio_obs.js 모듈 누락"
    assert "unified_studio_shell.js" in html, "FAIL: unified_studio_shell.js 모듈 누락"
    assert "overlayIframe" in html, "FAIL: 송출 미리보기 iframe 누락"

    obs_js = session.get(f"{base_url}/static/js/unified_studio_obs.js", timeout=5)
    assert obs_js.status_code == 200
    assert "getDisplayMedia" in obs_js.text, "FAIL: getDisplayMedia 화면 공유 가드/호출 누락"

    shell_js = session.get(f"{base_url}/static/js/unified_studio_shell.js", timeout=5)
    assert shell_js.status_code == 200
    assert "obs_overlay_sync" in shell_js.text, "FAIL: BroadcastChannel(obs_overlay_sync) 누락"


def test_overlay_obs_clean(studio_ctx):
    base_url, session, _ = studio_ctx
    res = session.get(f"{base_url}/overlay/obs", timeout=5)
    assert res.status_code == 200, f"Expected 200, got {res.status_code}"
    html = res.text
    assert "overlay-sim-toolbar" not in html, "FAIL: 송출창에 시뮬레이터 툴바가 남아있음"
    assert "obs_overlay_sync" in html, "FAIL: BroadcastChannel 동기화 수신부 누락"
    assert "bg-transparent" in html, "FAIL: 투명 배경 기본 모드 누락"
    assert "overlayCamVideo" in html, "FAIL: 배경 비디오 레이어 누락"


def test_overlay_settings_api(studio_ctx):
    base_url, session, csrf_tok = studio_ctx
    payload = {
        "bg_mode": "chromakey",
        "product_position": "bottom-right",
        "theme": "vivid-pink",
        "show_timer": True,
        "show_toast": True,
    }
    post_res = session.post(
        f"{base_url}/api/overlay/settings",
        json=payload,
        headers={"X-CSRF-Token": csrf_tok},
        timeout=5,
    )
    assert post_res.status_code == 200, f"POST Expected 200, got {post_res.status_code}"
    data = post_res.json()
    assert data["status"] == "ok"
    assert data["settings"]["bg_mode"] == "chromakey"
    assert data["settings"]["product_position"] == "bottom-right"
    assert data["settings"]["theme"] == "vivid-pink"

    get_res = session.get(f"{base_url}/api/overlay/settings", timeout=5)
    assert get_res.status_code == 200
    get_data = get_res.json()
    assert get_data["settings"]["bg_mode"] == "chromakey"
    assert get_data["settings"]["product_position"] == "bottom-right"


def test_overlay_ticker_api(studio_ctx):
    base_url, session, csrf_tok = studio_ctx
    payload = {"message": "테스트 공지 자막입니다. 실시간 0ms 송출!"}
    res = session.post(
        f"{base_url}/api/overlay/ticker",
        json=payload,
        headers={"X-CSRF-Token": csrf_tok},
        timeout=5,
    )
    assert res.status_code == 200
    data = res.json()
    assert data["status"] == "ok"
    assert data["message"] == "테스트 공지 자막입니다. 실시간 0ms 송출!"


def test_broadcast_links(studio_ctx):
    base_url, session, _ = studio_ctx

    # 1. 메인 포털(/portal): 통합 카드 링크(/live-studio) 확인 및 중복 OBS 카드 제거 확인
    portal_res = session.get(f"{base_url}/portal", timeout=5)
    assert portal_res.status_code == 200
    assert 'href="/live-studio"' in portal_res.text, "FAIL: 포털에 /live-studio 통합 링크 누락"
    assert "OBS 오버레이 스튜디오" not in portal_res.text, "FAIL: 포털에 중복 분리 카드 잔존"

    # 2. /broadcast 진입점: 통합 스튜디오 화면 직접 렌더링 확인
    bc_res = session.get(f"{base_url}/broadcast", timeout=5)
    assert bc_res.status_code == 200
    assert "unifiedWorkspace" in bc_res.text, "FAIL: /broadcast 통합 워크스페이스 누락"

    # 3. 공통 GNB 헤더(/inventory): 통합 /live-studio 링크 확인 및 중복 GNB 제거 확인
    inv_res = session.get(f"{base_url}/inventory", timeout=5)
    assert inv_res.status_code == 200
    assert 'href="/live-studio"' in inv_res.text, "FAIL: GNB 헤더에 /live-studio 링크 누락"
    assert "🖥️ OBS 오버레이" not in inv_res.text, "FAIL: GNB 헤더에 중복 OBS 메뉴 잔존"


if __name__ == "__main__":
    with _managed_studio_client() as ctx:
        test_overlay_studio(ctx)
        test_overlay_obs_clean(ctx)
        test_overlay_settings_api(ctx)
        test_overlay_ticker_api(ctx)
        test_broadcast_links(ctx)
    print("\n========================================================")
    print("🎉 ALL UNIFIED OBS OVERLAY STUDIO & CLEAN DISPLAY TESTS PASSED 100%!")
    print("========================================================")
