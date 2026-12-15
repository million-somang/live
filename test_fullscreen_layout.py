# -*- coding: utf-8 -*-
"""
통합 스튜디오 전체화면 No-Scroll 레이아웃 검증 테스트:
1. templates/broadcast.html 위임 + templates/unified_studio.html + static/css/unified_studio.css +
   static/js/unified_studio_shell.js 무결성 검사
2. HTTP GET /broadcast 응답 상태 코드(200) 및 fullscreenToggleBtn / 무스크롤 CSS 연결 검사
   (TEST_BASE_URL 또는 임시 동적 포트 격리 서버 자동 사용)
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
    env_url = (os.environ.get("TEST_BASE_URL") or "").strip().rstrip("/")
    tmp_dir = None
    server = None
    orig_obs_db = database.DB_PATH
    orig_mall_db = mall_database.MALL_DB_PATH
    orig_testing = live_commerce_server.app.config.get("TESTING", False)

    username = os.environ.get("TEST_STUDIO_USERNAME") or "fullscreen_admin"
    password = os.environ.get("TEST_STUDIO_PASSWORD") or "AdminPassword123!"

    if not env_url:
        tmp_dir = tempfile.mkdtemp(prefix="fullscreen_layout_test_")
        obs_db_path = os.path.join(tmp_dir, "live_commerce.db")
        mall_db_path = os.path.join(tmp_dir, "shopping_mall.db")
        database.DB_PATH = obs_db_path
        database.init_db(reset=True, db_path=obs_db_path)
        database.ensure_default_studio_admin()
        res = database.create_studio_user_by_admin(
            username=username,
            email=f"{username}@example.com",
            password=password,
            display_name="전체화면테스터",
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
        yield base_url, session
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


def test_broadcast_layout_source():
    with open("templates/broadcast.html", "r", encoding="utf-8") as f:
        broadcast_wrapper = f.read()
    assert "unified_studio.html" in broadcast_wrapper, "FAIL: broadcast.html이 unified_studio.html을 include하지 않음"

    with open("templates/unified_studio.html", "r", encoding="utf-8") as f:
        html = f.read()
    assert "fullscreenToggleBtn" in html, "FAIL: fullscreenToggleBtn 누락"
    assert "/static/css/unified_studio.css" in html, "FAIL: unified_studio.css 링크 누락"
    assert "/static/js/unified_studio_shell.js" in html, "FAIL: unified_studio_shell.js 링크 누락"
    assert "chat-center-panel" in html, "FAIL: chat-center-panel 누락"

    with open("static/css/unified_studio.css", "r", encoding="utf-8") as f:
        css = f.read()
    assert "overflow: hidden !important" in css, "FAIL: html, body overflow: hidden !important 누락"
    assert "height: 0;" in css and "min-height: 0;" in css, "FAIL: unified-workspace height: 0 / min-height: 0 누락"
    assert ".chat-center-panel" in css and "height: 100%;" in css, "FAIL: .chat-center-panel height: 100% 누락"
    assert "overflow-y: auto;" in css, "FAIL: 내부 스크롤 overflow-y: auto 누락"
    assert "is-fullscreen" in css and "mode-window" in css, "FAIL: is-fullscreen / mode-window CSS 규칙 누락"

    with open("static/js/unified_studio_shell.js", "r", encoding="utf-8") as f:
        shell_js = f.read()
    assert "fullscreenchange" in shell_js, "FAIL: fullscreenchange 이벤트 리스너 누락"
    assert "is-fullscreen" in shell_js, "FAIL: is-fullscreen 클래스 토글 누락"
    assert "mode-window" in shell_js, "FAIL: mode-window 클래스 지원 누락"


def test_broadcast_http(studio_ctx):
    base_url, session = studio_ctx
    res = session.get(f"{base_url}/broadcast", timeout=5)
    assert res.status_code == 200, f"FAIL: Expected 200, got {res.status_code}"
    content = res.text
    assert "fullscreenToggleBtn" in content, "FAIL: fullscreenToggleBtn 누락"
    assert "/static/css/unified_studio.css" in content, "FAIL: unified_studio.css 링크 누락"

    css_res = session.get(f"{base_url}/static/css/unified_studio.css", timeout=5)
    assert css_res.status_code == 200
    assert "overflow: hidden !important" in css_res.text


if __name__ == "__main__":
    test_broadcast_layout_source()
    with _managed_studio_client() as ctx:
        test_broadcast_http(ctx)
    print("🎉 [ALL TESTS PASSED] 통합 스튜디오 전체화면 무스크롤 레이아웃 최적화 검증 완료!")
