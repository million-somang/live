# -*- coding: utf-8 -*-
"""
모바일 전용 쇼호스트 화면(/host/mobile) 블랙박스 인수 및 회귀 검증 (Milestone 3):
- 인증, Cache-Control(no-store), 테넌트 경로 격리(/<slug>/obs/host/mobile) 및 교차 테넌트 403 차단
- 기존 PC 호스트 프롬프터(/host, templates/host_prompter.html) 무변경·정상 동작 유지
- GNB(/portal), 메인 포털(/portal), 통합 스튜디오(/live-studio), 관리자(/admin) 메뉴에서 모바일·PC 모두 새 창(target="_blank") 진입 및 무오류 검증
- 모바일(390x844, 375x667) · PC(1280x800) 뷰포트 무스크롤, 상단 2/3 영상 전용 + 하단 1/3 채팅/제품 분할 비율 검증
- 하단 1/3 초기 채팅 상태, 미핀 대기 상태, 터치/클릭 전환, 내부 스크롤 독립성, >8px 드래그 및 [data-no-panel-toggle] 오동작 방지
- 헤드리스 카메라 버튼 비차단 안내(#mobileHostCamHint) 및 오류 0건
- 호스트 프롬프트 팝업(#hostPromptModal) 열기/실시간 동기화/CSRF 확인·닫기(200)/닫힘 후 2/3+1/3 레이아웃 보존
"""

import io
import json
import logging
import os
import shutil
import sys
import tempfile
import threading

import pytest
from PIL import Image
from playwright.sync_api import sync_playwright
from werkzeug.serving import make_server

logging.getLogger("werkzeug").setLevel(logging.ERROR)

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
import tenant_core
import tenant_provisioning
import tenant_runtime


def _setup_isolated_dbs(monkeypatch, prefix: str, seed_product: bool = False):
    tmp_dir = tempfile.mkdtemp(prefix=prefix)
    obs_db_path = os.path.join(tmp_dir, "live_commerce.db")
    mall_db_path = os.path.join(tmp_dir, "shopping_mall.db")

    monkeypatch.setattr(database, "DB_PATH", obs_db_path)
    database.init_db(reset=True, db_path=obs_db_path)
    database.ensure_default_studio_admin()

    admin_res = database.create_studio_user_by_admin(
        username="mh_admin",
        email="mh_admin@example.com",
        password="AdminPassword123!",
        display_name="모바일호스트관리자",
        role="ADMIN",
        status="APPROVED",
    )
    assert admin_res.get("ok"), admin_res

    if seed_product:
        database.add_product({
            "num": 1,
            "name": "모바일 호스트 테스트 니트",
            "price": 39000,
            "consumer_price": 59000,
            "options": [
                {"color": "아이보리", "size": "F", "stock": 12},
                {"color": "네이비", "size": "F", "stock": 8},
            ],
            "specs": "울 블렌드 80% / 신축성 우수 / 방송 특가",
        })

    monkeypatch.setattr(mall_database, "MALL_DB_PATH", mall_db_path)
    mall_database.init_mall_db(db_path=mall_db_path, create_default_admin=True)
    monkeypatch.setattr(tenant_provisioning, "PROJECT_ROOT", tmp_dir)

    tenant_runtime._tenant_token_epochs.clear()
    tenant_runtime._tenant_stream_stopped.clear()
    tenant_runtime._tenant_runtime_states.clear()
    live_commerce_server._cached_tenant_cam_tokens.clear()
    live_commerce_server._cached_tenant_ov_tokens.clear()
    security_core.rate_limiter._hits.clear()

    live_commerce_server.app.config["TESTING"] = True
    return tmp_dir, database.get_studio_user_by_id(admin_res["user_id"])


@pytest.fixture
def isolated_env(monkeypatch):
    tmp_dir, admin_user = _setup_isolated_dbs(monkeypatch, "mobile_host_int_", seed_product=True)
    try:
        yield {"tmp_dir": tmp_dir, "admin_user": admin_user}
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


@pytest.fixture
def live_server_url(monkeypatch):
    tmp_dir, _ = _setup_isolated_dbs(monkeypatch, "mobile_host_e2e_", seed_product=True)
    server = make_server("127.0.0.1", 0, live_commerce_server.app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    try:
        yield base_url
    finally:
        server.shutdown()
        server.server_close()
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _create_approved_tenant(slug: str, username: str, base_dir: str) -> dict:
    res = database.create_studio_user(
        username=username,
        email=f"{username}@example.com",
        password="SellerPassword123!",
        display_name=f"스토어 {slug}",
        phone="010-1234-5678",
        tenant_slug=slug,
        require_slug=True,
    )
    assert res.get("ok"), res
    uid = res.get("user_id") or (res.get("user") or {}).get("id")
    prov = tenant_provisioning.provision_tenant_for_user(uid, base_dir=base_dir)
    assert prov.get("ok"), prov
    return database.get_studio_user_by_id(uid)


def _set_studio_session(client, user: dict):
    with client.session_transaction() as sess:
        sess["studio_user_id"] = user["id"]
        sess["studio_role"] = user["role"]
        sess["studio_username"] = user["username"]
        sess["studio_tenant_slug"] = user.get("tenant_slug") or ""


def _login_studio_playwright(page, base_url: str, username: str = "mh_admin", password: str = "AdminPassword123!"):
    security_core.rate_limiter._hits.clear()
    page.goto(f"{base_url}/auth/login", wait_until="domcontentloaded")
    page.fill('input[name="login_id"], #login_id', username)
    page.fill('input[name="password"], #password', password)
    with page.expect_navigation(wait_until="domcontentloaded"):
        page.click('button[type="submit"]')


def _login_admin_playwright(page, base_url: str, username: str = "mh_admin", password: str = "AdminPassword123!"):
    security_core.rate_limiter._hits.clear()
    page.goto(f"{base_url}/admin/login", wait_until="domcontentloaded")
    page.fill('input[name="login_id"], #login_id', username)
    page.fill('input[name="password"], #password', password)
    with page.expect_navigation(wait_until="domcontentloaded"):
        page.click('button[type="submit"]')


def _attach_error_collectors(page):
    page_errors = []
    console_errors = []
    bad_responses = []

    def on_pageerror(err):
        page_errors.append(str(err))

    def on_console(msg):
        if msg.type == "error":
            text = msg.text or ""
            if "127.0.0.1:5000" in text or "ERR_CONNECTION_REFUSED" in text:
                return
            console_errors.append(text)

    def on_response(resp):
        url = resp.url or ""
        if not url.startswith("http://127.0.0.1:"):
            return
        if ":5000/" in url:
            return
        if resp.status >= 500 or (resp.status >= 400 and resp.status not in (404,)):
            bad_responses.append(f"{resp.status} {url}")
        elif resp.status == 404 and "/favicon.ico" not in url and "/uploads/" not in url:
            bad_responses.append(f"{resp.status} {url}")

    page.on("pageerror", on_pageerror)
    page.on("console", on_console)
    page.on("response", on_response)
    return page_errors, console_errors, bad_responses


def _assert_no_errors(page_errors, console_errors, bad_responses, label: str = ""):
    prefix = f"[{label}] " if label else ""
    assert page_errors == [], f"{prefix}pageerror 발생: {page_errors}"
    assert console_errors == [], f"{prefix}console.error 발생: {console_errors}"
    assert bad_responses == [], f"{prefix}비정상 HTTP 응답: {bad_responses}"


def _measure_layout(page):
    return page.evaluate(
        """() => {
            const doc = document.documentElement;
            const vh = window.innerHeight;
            const vw = window.innerWidth;
            const vSec = document.getElementById('mobileHostVideoSection');
            const bSec = document.getElementById('mobileHostBottomSection');
            const modal = document.getElementById('hostPromptModal');
            const chatView = document.getElementById('mobileHostChatView');
            const prodView = document.getElementById('mobileHostProductView');
            const vRect = vSec ? vSec.getBoundingClientRect() : null;
            const bRect = bSec ? bSec.getBoundingClientRect() : null;
            const isVis = (el) => {
                if (!el) return false;
                const st = getComputedStyle(el);
                const r = el.getBoundingClientRect();
                return st.display !== 'none' && st.visibility !== 'hidden' && r.width > 0 && r.height > 0;
            };
            const chatInsideVideo = !!(vSec && chatView && vSec.contains(chatView));
            const prodInsideVideo = !!(vSec && prodView && vSec.contains(prodView));
            const modalInsideVideo = !!(vSec && modal && vSec.contains(modal));
            const hasVideoChild = !!(vSec && vSec.querySelector('#mobileHostCameraVideo, #mobileHostMonitorVideo, #mobileHostStreamImg'));
            return {
                scrollHeight: doc.scrollHeight,
                scrollWidth: doc.scrollWidth,
                innerHeight: vh,
                innerWidth: vw,
                videoHeight: vRect ? vRect.height : 0,
                videoTop: vRect ? vRect.top : -1,
                videoBottom: vRect ? vRect.bottom : -1,
                videoRatio: vRect && vh > 0 ? vRect.height / vh : 0,
                bottomHeight: bRect ? bRect.height : 0,
                bottomTop: bRect ? bRect.top : -1,
                bottomRatio: bRect && vh > 0 ? bRect.height / vh : 0,
                chatInsideVideo,
                prodInsideVideo,
                modalInsideVideo,
                hasVideoChild,
                chatVisible: isVis(chatView),
                prodVisible: isVis(prodView),
                modalVisible: isVis(modal),
            };
        }"""
    )


def _assert_2_3_and_1_3_layout(metrics: dict, label: str = ""):
    prefix = f"[{label}] " if label else ""
    assert metrics["scrollHeight"] <= metrics["innerHeight"], (
        f"{prefix}페이지 세로 스크롤 발생: {metrics}"
    )
    assert metrics["scrollWidth"] <= metrics["innerWidth"], (
        f"{prefix}페이지 가로 스크롤 발생: {metrics}"
    )
    assert metrics["hasVideoChild"], f"{prefix}상단 영상 영역에 영상 요소 누락: {metrics}"
    assert not metrics["chatInsideVideo"] and not metrics["prodInsideVideo"] and not metrics["modalInsideVideo"], (
        f"{prefix}상단 영상 영역에 비영상 UI 포함: {metrics}"
    )
    assert 0.63 <= metrics["videoRatio"] <= 0.70, (
        f"{prefix}상단 영상 영역 높이 비율(2/3) 이탈: {metrics['videoRatio']:.4f} ({metrics})"
    )
    assert 0.30 <= metrics["bottomRatio"] <= 0.37, (
        f"{prefix}하단 영역 높이 비율(1/3) 이탈: {metrics['bottomRatio']:.4f} ({metrics})"
    )
    assert abs(metrics["videoBottom"] - metrics["bottomTop"]) <= 2, (
        f"{prefix}상단/하단 영역 경계 어긋남: {metrics}"
    )


# ---------------------------------------------------------------------------
# 1. 인증, 캐시 헤더, 테넌트 라우팅 격리 및 기존 PC /host 무변경 검증
# ---------------------------------------------------------------------------

def test_host_mobile_auth_cache_and_tenant_routing(isolated_env):
    assert "host" in tenant_core.RESERVED_SLUGS
    client = live_commerce_server.app.test_client()

    # 1) 비로그인 /host/mobile -> 302 /auth/login
    unauth = client.get("/host/mobile", follow_redirects=False)
    assert unauth.status_code == 302
    assert "/auth/login" in (unauth.headers.get("Location") or "")

    # 2) 승인된 관리자 /host/mobile -> 200 + no-store + #mobileHostShell
    _set_studio_session(client, isolated_env["admin_user"])
    admin_resp = client.get("/host/mobile", follow_redirects=False)
    assert admin_resp.status_code == 200
    cache_ctrl = admin_resp.headers.get("Cache-Control") or ""
    assert "no-store" in cache_ctrl
    assert admin_resp.headers.get("Pragma") == "no-cache"
    admin_html = admin_resp.get_data(as_text=True)
    assert 'id="mobileHostShell"' in admin_html
    assert 'id="mobileHostVideoSection"' in admin_html
    assert 'id="mobileHostBottomSection"' in admin_html
    assert 'id="hostPromptModal"' in admin_html

    # 3) /api/host/data 레거시 /host 강제 리로드 Referer 가드 제외 확인
    api_resp = client.get("/api/host/data", headers={"Referer": "http://127.0.0.1/host/mobile"})
    assert api_resp.status_code == 200
    api_json = api_resp.get_json() or {}
    pinned_q = api_json.get("pinned_question")
    if isinstance(pinned_q, dict):
        assert "force-reload.png" not in (pinned_q.get("question") or "")

    # 4) 승인된 테넌트 사용자: /host/mobile -> 302 /<slug>/obs/host/mobile
    tenant_a = _create_approved_tenant("sora-shop", "sora_owner", isolated_env["tmp_dir"])
    _create_approved_tenant("bada-shop", "bada_owner", isolated_env["tmp_dir"])

    t_client = live_commerce_server.app.test_client()
    _set_studio_session(t_client, tenant_a)

    legacy_redir = t_client.get("/host/mobile?from=menu", follow_redirects=False)
    assert legacy_redir.status_code == 302
    assert (legacy_redir.headers.get("Location") or "").endswith("/sora-shop/obs/host/mobile?from=menu")

    # 5) /<slug>/obs/host/mobile -> 200 + window.__OBS_BASE_URL__ == "/<slug>/obs"
    tenant_resp = t_client.get("/sora-shop/obs/host/mobile", follow_redirects=False)
    assert tenant_resp.status_code == 200
    assert "no-store" in (tenant_resp.headers.get("Cache-Control") or "")
    tenant_html = tenant_resp.get_data(as_text=True)
    assert 'id="mobileHostShell"' in tenant_html
    assert '"/sora-shop/obs"' in tenant_html
    assert "__OBS_BASE_URL__" in tenant_html

    # 6) 교차 테넌트 접근 차단 -> 403
    cross_resp = t_client.get("/bada-shop/obs/host/mobile", follow_redirects=False)
    assert cross_resp.status_code == 403


def test_pc_host_prompter_preserved(isolated_env):
    client = live_commerce_server.app.test_client()
    _set_studio_session(client, isolated_env["admin_user"])

    resp = client.get("/host", follow_redirects=False)
    assert resp.status_code == 200
    assert "no-store" in (resp.headers.get("Cache-Control") or "")
    html = resp.get_data(as_text=True)
    for marker in (
        'id="pdCueBanner"',
        'id="pinnedQuestionBox"',
        'id="hostTimerBadge"',
        'class="host-split-layout"',
    ):
        assert marker in html, f"기존 PC /host 필수 요소 누락: {marker}"
    assert 'id="mobileHostShell"' not in html


def test_menu_entries_present_and_tenant_scoped_in_html(isolated_env):
    admin_client = live_commerce_server.app.test_client()
    _set_studio_session(admin_client, isolated_env["admin_user"])

    portal_html = admin_client.get("/portal").get_data(as_text=True)
    assert 'id="gnbMobileHostLink"' in portal_html
    assert 'id="portalCardMobileHost"' in portal_html
    assert 'href="/host/mobile"' in portal_html

    studio_html = admin_client.get("/live-studio").get_data(as_text=True)
    assert 'id="btnMenuMobileHost"' in studio_html
    assert 'id="btnOpenMobileHostDirecting"' in studio_html

    # 테넌트 세션 시 메뉴 링크에 /<slug>/obs/host/mobile 바인딩 확인
    tenant_a = _create_approved_tenant("momo-shop", "momo_owner", isolated_env["tmp_dir"])
    t_client = live_commerce_server.app.test_client()
    _set_studio_session(t_client, tenant_a)
    t_portal = t_client.get("/momo-shop/obs/portal").get_data(as_text=True)
    assert 'href="/momo-shop/obs/host/mobile"' in t_portal
    t_studio = t_client.get("/momo-shop/obs/live-studio").get_data(as_text=True)
    assert 'href="/momo-shop/obs/host/mobile"' in t_studio


# ---------------------------------------------------------------------------
# 2. Playwright: 메뉴 진입(모바일/PC target="_blank"), 레이아웃, 터치 전환, 카메라, 팝업
# ---------------------------------------------------------------------------

def _verify_opened_mobile_host_tab(context, trigger_action, label: str, expected_obs_base: str = ""):
    with context.expect_page() as page_info:
        trigger_action()
    new_page = page_info.value
    err_collectors = _attach_error_collectors(new_page)
    new_page.wait_for_load_state("domcontentloaded")
    new_page.wait_for_selector("#mobileHostShell")
    new_page.wait_for_timeout(250)
    assert new_page.url.endswith("/host/mobile") or "/host/mobile?" in new_page.url, (
        f"[{label}] 잘못된 URL로 열림: {new_page.url}"
    )
    obs_base = new_page.evaluate("() => window.__OBS_BASE_URL__ || ''")
    assert obs_base == expected_obs_base, f"[{label}] __OBS_BASE_URL__ 불일치: {obs_base}"
    _assert_no_errors(*err_collectors, label=f"{label}-new-tab")
    new_page.close()


@pytest.mark.parametrize("viewport", [(390, 844), (1280, 800)])
def test_menu_links_open_mobile_host_in_new_tab(live_server_url, viewport):
    width, height = viewport
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": width, "height": height})
        page = context.new_page()
        page_errors, console_errors, bad_responses = _attach_error_collectors(page)
        try:
            _login_studio_playwright(page, live_server_url)

            # 1) /portal: GNB(#gnbMobileHostLink) + 포털 카드(#portalCardMobileHost)
            page.goto(f"{live_server_url}/portal", wait_until="domcontentloaded")
            page.wait_for_selector("#portalCardMobileHost")
            assert page.locator("#gnbMobileHostLink").get_attribute("target") == "_blank"
            assert page.locator("#portalCardMobileHost").get_attribute("target") == "_blank"
            if width <= 1024:
                page.click("#gnbMobileMenuBtn")
                page.wait_for_selector("#gnbMobileDrawer.is-open", state="visible")
            _verify_opened_mobile_host_tab(
                context,
                lambda: page.locator("#gnbMobileHostLink").click(),
                f"portal-gnb-{width}x{height}",
            )
            _verify_opened_mobile_host_tab(
                context,
                lambda: page.locator("#portalCardMobileHost").click(),
                f"portal-card-{width}x{height}",
            )

            # 2) /live-studio: 더보기 팝오버(#btnMenuMobileHost) + 쇼호스트 지시 패널(#btnOpenMobileHostDirecting)
            page.goto(f"{live_server_url}/live-studio", wait_until="domcontentloaded")
            page.wait_for_selector("#unifiedWorkspace")
            page.click("#btnHeaderMoreMenu")
            page.wait_for_selector("#headerMoreMenuPopover.open")
            assert page.locator("#btnMenuMobileHost").get_attribute("target") == "_blank"
            _verify_opened_mobile_host_tab(
                context,
                lambda: page.click("#btnMenuMobileHost"),
                f"studio-more-menu-{width}x{height}",
            )
            # 팝오버 닫고 쇼호스트 지시 탭으로 이동
            page.evaluate("() => window.toggleHeaderMoreMenu && window.toggleHeaderMoreMenu(false)")
            page.click('[data-bc-tab-btn="directing"]')
            page.wait_for_selector("#btnOpenMobileHostDirecting")
            assert page.locator("#btnOpenMobileHostDirecting").get_attribute("target") == "_blank"
            _verify_opened_mobile_host_tab(
                context,
                lambda: page.click("#btnOpenMobileHostDirecting"),
                f"studio-directing-{width}x{height}",
            )

            _assert_no_errors(page_errors, console_errors, bad_responses, label=f"menu-host-{width}x{height}")
            page.close()

            # 3) /admin: 별도 페이지에서 로그인·진입 (/live-studio 폴링 중 이탈로 인한 fetch 중단 방지)
            admin_page = context.new_page()
            admin_errs = _attach_error_collectors(admin_page)
            _login_admin_playwright(admin_page, live_server_url)
            admin_page.wait_for_selector("#adminTopMobileHostBtn")
            assert admin_page.locator("#adminTopMobileHostBtn").get_attribute("target") == "_blank"
            _verify_opened_mobile_host_tab(
                context,
                lambda: admin_page.locator("#adminTopMobileHostBtn").click(),
                f"admin-top-{width}x{height}",
            )
            _assert_no_errors(*admin_errs, label=f"admin-menu-host-{width}x{height}")
        finally:
            context.close()
            browser.close()


@pytest.mark.parametrize("viewport", [(390, 844), (375, 667), (1280, 800)])
def test_mobile_host_layout_and_split_ratios(live_server_url, viewport):
    width, height = viewport
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": width, "height": height})
        page = context.new_page()
        page_errors, console_errors, bad_responses = _attach_error_collectors(page)
        try:
            _login_studio_playwright(page, live_server_url)
            page.goto(f"{live_server_url}/host/mobile", wait_until="domcontentloaded")
            page.wait_for_selector("#mobileHostShell")
            page.wait_for_timeout(300)

            metrics = _measure_layout(page)
            _assert_2_3_and_1_3_layout(metrics, label=f"{width}x{height}")
            assert metrics["chatVisible"] is True
            assert metrics["prodVisible"] is False
            assert metrics["modalVisible"] is False

            _assert_no_errors(page_errors, console_errors, bad_responses, label=f"layout-{width}x{height}")
        finally:
            context.close()
            browser.close()


def test_bottom_panel_initial_toggle_scroll_and_drag_guard(live_server_url):
    # 미핀 상태 보장 + 채팅 다건 시드
    database.set_overlay_state("pinned_product_num", None)
    for i in range(45):
        database.save_chat("YOUTUBE", f"시청자{i}", f"테스트 채팅 메시지 #{i} <script>bad()</script>", category="CHAT", dedup_window_sec=0)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 390, "height": 844}, has_touch=True)
        page = context.new_page()
        page_errors, console_errors, bad_responses = _attach_error_collectors(page)
        try:
            _login_studio_playwright(page, live_server_url)
            page.goto(f"{live_server_url}/host/mobile", wait_until="domcontentloaded")
            page.wait_for_selector("#mobileHostShell")

            # 초기 채팅 목록 동기화 대기 및 XSS 이스케이프 검증
            page.wait_for_function(
                "() => { const el = document.getElementById('mobileHostChatList'); return el && el.children.length >= 30; }"
            )
            assert page.locator("#mobileHostChatView").is_visible()
            assert not page.locator("#mobileHostProductView").is_visible()
            assert page.locator("#mobileHostChatList script").count() == 0

            # 내부 스크롤 독립성 검증 (채팅 리스트만 스크롤, 페이지는 무스크롤)
            scroll_info = page.evaluate(
                """() => {
                    const list = document.getElementById('mobileHostChatList');
                    const before = list.scrollTop;
                    list.scrollTop = 180;
                    return {
                        sh: list.scrollHeight,
                        ch: list.clientHeight,
                        before,
                        after: list.scrollTop,
                        docSh: document.documentElement.scrollHeight,
                        ih: window.innerHeight,
                    };
                }"""
            )
            assert scroll_info["sh"] > scroll_info["ch"], f"채팅 리스트 내부 오버플로 미발생: {scroll_info}"
            assert scroll_info["after"] > 0, f"채팅 리스트 내부 스크롤 불가: {scroll_info}"
            assert scroll_info["docSh"] <= scroll_info["ih"], f"내부 스크롤 후 페이지 스크롤 발생: {scroll_info}"

            # >8px 포인터 드래그 시 패널 전환되지 않음
            box = page.locator("#mobileHostChatList").bounding_box()
            assert box
            cx = box["x"] + box["width"] / 2
            cy = box["y"] + box["height"] / 2
            page.mouse.move(cx, cy)
            page.mouse.down()
            page.mouse.move(cx, cy - 40, steps=6)
            page.mouse.up()
            page.wait_for_timeout(120)
            assert page.locator("#mobileHostChatView").is_visible(), "채팅 리스트 드래그(>8px)로 제품 정보로 전환되면 안 됩니다."
            assert not page.locator("#mobileHostProductView").is_visible()

            # [data-no-panel-toggle] 필터 버튼 및 프롬프트 버튼 클릭 시 패널 전환 안 됨
            filter_btns = page.locator(".mh-filter-btn")
            assert filter_btns.count() >= 2
            filter_btns.nth(1).click()
            filter_btns.nth(0).click()
            assert page.locator("#mobileHostChatView").is_visible()
            assert not page.locator("#mobileHostProductView").is_visible()

            page.click("#btnOpenHostPromptPopup")
            assert page.locator("#hostPromptModal").is_visible()
            assert page.locator("#mobileHostChatView").is_visible()
            page.click("#btnCloseHostPromptPopup")
            assert not page.locator("#hostPromptModal").is_visible()

            # 헤더 탭 -> 제품 정보 전환 + 미핀 대기 상태 정상 렌더링 검증
            page.tap("#mobileHostBottomHeader", position={"x": 40, "y": 14})
            page.wait_for_timeout(120)
            assert not page.locator("#mobileHostChatView").is_visible()
            assert page.locator("#mobileHostProductView").is_visible()

            assert "대기" in page.locator("#mobileProdNum").inner_text()
            assert "현재 핀 고정 상품 없음" in page.locator("#mobileProdName").inner_text()
            assert page.locator("#mobileProdSpecs").is_visible()
            assert not page.locator("#mobileProdConsPrice").is_visible()
            assert not page.locator("#mobileProdDiscount").is_visible()
            assert not page.locator("#mobileProdStock").is_visible()
            assert not page.locator("#mobileProdOptions").is_visible()
            assert "모바일 호스트 테스트 니트" in page.locator("#mobileHostAllProductsList").inner_text()

            # 다시 하단 영역 탭 -> 채팅 복귀
            page.tap("#mobileHostBottomHeader", position={"x": 40, "y": 14})
            page.wait_for_timeout(120)
            assert page.locator("#mobileHostChatView").is_visible()
            assert not page.locator("#mobileHostProductView").is_visible()

            # 본문 중립 영역 클릭으로도 전환/복귀 가능
            page.click("#mobileHostBottomSection")
            page.wait_for_timeout(100)
            assert page.locator("#mobileHostProductView").is_visible()
            page.click("#mobileHostBottomSection")
            page.wait_for_timeout(100)
            assert page.locator("#mobileHostChatView").is_visible()

            _assert_no_errors(page_errors, console_errors, bad_responses, label="toggle-scroll-drag")
        finally:
            context.close()
            browser.close()


def test_camera_button_headless_degradation(live_server_url):
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 390, "height": 844})
        page = context.new_page()
        page_errors, console_errors, bad_responses = _attach_error_collectors(page)
        dialogs = []
        page.on("dialog", lambda d: (dialogs.append(d.message), d.dismiss()))
        try:
            _login_studio_playwright(page, live_server_url)
            page.goto(f"{live_server_url}/host/mobile", wait_until="domcontentloaded")
            page.wait_for_selector("#btnMobileHostCamToggle")

            # 헤드리스/미지원 환경에서도 alert 없이 비차단 안내(#mobileHostCamHint) 표시
            page.evaluate(
                """() => {
                    if (navigator.mediaDevices && navigator.mediaDevices.getUserMedia) {
                        Object.defineProperty(navigator.mediaDevices, 'getUserMedia', {
                            configurable: true,
                            value: () => Promise.reject(new DOMException('Requested device not found', 'NotFoundError'))
                        });
                    }
                }"""
            )
            page.click("#btnMobileHostCamToggle")
            page.wait_for_selector("#mobileHostCamHint", state="visible")
            hint_text = page.locator("#mobileHostCamHint").inner_text().strip()
            assert len(hint_text) > 0
            assert dialogs == [], f"카메라 실패 시 alert() 차단 다이얼로그 발생: {dialogs}"

            _assert_no_errors(page_errors, console_errors, bad_responses, label="camera-degradation")
        finally:
            context.close()
            browser.close()


def test_host_prompt_popup_sync_csrf_dismiss_and_close(live_server_url):
    database.set_overlay_state("pinned_product_num", 1)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 390, "height": 844})
        page = context.new_page()
        page_errors, console_errors, bad_responses = _attach_error_collectors(page)
        try:
            _login_studio_playwright(page, live_server_url)
            page.goto(f"{live_server_url}/host/mobile", wait_until="domcontentloaded")
            page.wait_for_selector("#mobileHostShell")
            assert not page.locator("#hostPromptModal").is_visible()

            # 실제 PD API로 지시 멘트, 픽업 질문, 타이머 전송 (CSRF 자동 주입 검증 포함)
            seed_statuses = page.evaluate(
                """async () => {
                    const base = window.__OBS_BASE_URL__ || '';
                    const r1 = await fetch(base + '/api/host/cue', {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ cue_text: '지금 1번 니트 소재 클로즈업 해주세요 <img src=x>', priority: 'URGENT' })
                    });
                    const r2 = await fetch(base + '/api/host/pin-question', {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ user: '김라이브', question: '세탁기 울코스 가능한가요?', platform: 'YOUTUBE' })
                    });
                    const r3 = await fetch(base + '/api/host/timer', {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ action: 'start', minutes: 3, label: '타임특가' })
                    });
                    return [r1.status, r2.status, r3.status];
                }"""
            )
            assert seed_statuses == [200, 200, 200], f"프롬프트 데이터 시드 실패: {seed_statuses}"

            # 폴링으로 동기화될 때까지 대기 (새 지시/질문 수신 시 팝업 자동 오픈)
            page.wait_for_function(
                """() => {
                    const cue = document.getElementById('mobilePromptCueText');
                    const modal = document.getElementById('hostPromptModal');
                    return cue && cue.textContent.includes('지금 1번 니트 소재 클로즈업')
                        && modal && modal.classList.contains('is-open');
                }"""
            )
            page.wait_for_selector("#hostPromptModal", state="visible")

            assert "지금 1번 니트 소재 클로즈업 해주세요" in page.locator("#mobilePromptCueText").inner_text()
            assert page.locator("#mobilePromptCueText img").count() == 0
            assert "김라이브" in page.locator("#mobilePromptQuestionUser").inner_text()
            assert "세탁기 울코스 가능한가요?" in page.locator("#mobilePromptQuestionText").inner_text()
            assert page.locator("#mobilePromptTimerBox").is_visible()
            assert "울 블렌드 80%" in page.locator("#mobilePromptSpecsText").inner_text()

            # 1) 전달 질문 닫기 (PD 지시가 아직 남아 있으므로 팝업은 유지됨, CSRF 검증 200)
            with page.expect_response(lambda r: r.url.endswith("/api/host/clear-question") and r.request.method == "POST") as q_resp_info:
                page.locator("#mobilePromptQuestionBox button").first.click()
            assert q_resp_info.value.status == 200
            assert page.locator("#hostPromptModal").is_visible()

            # 2) PD 지시 확인 (본인 클릭 시 팝업 자체 자동 닫힘 + POST /api/host/clear-cues, CSRF 검증 200)
            with page.expect_response(lambda r: r.url.endswith("/api/host/clear-cues") and r.request.method == "POST") as c_resp_info:
                page.locator("#mobilePromptCueBox button").first.click()
            assert c_resp_info.value.status == 200
            page.wait_for_selector("#hostPromptModal", state="hidden", timeout=3000)

            # 다시 열었을 때 비워진 상태 문구 확인 후 닫기 버튼(#btnCloseHostPromptPopup)으로 닫기
            page.click("#btnOpenHostPromptPopup")
            page.wait_for_selector("#hostPromptModal", state="visible", timeout=3000)
            page.wait_for_function(
                """() => {
                    const cue = document.getElementById('mobilePromptCueText');
                    return cue && cue.textContent.includes('전달된 PD 지시가 없습니다.');
                }"""
            )
            page.click("#btnCloseHostPromptPopup")
            assert not page.locator("#hostPromptModal").is_visible()

            # 백드롭 클릭으로 닫기
            page.click("#btnOpenHostPromptPopup")
            assert page.locator("#hostPromptModal").is_visible()
            page.click("#hostPromptModal", position={"x": 4, "y": 4})
            assert not page.locator("#hostPromptModal").is_visible()

            # Escape 키로 닫기
            page.click("#btnOpenHostPromptPopup")
            assert page.locator("#hostPromptModal").is_visible()
            page.keyboard.press("Escape")
            assert not page.locator("#hostPromptModal").is_visible()

            # 팝업 닫힘 후 2/3 + 1/3 레이아웃 및 무스크롤 불변성 유지 검증
            metrics = _measure_layout(page)
            _assert_2_3_and_1_3_layout(metrics, label="after-modal-close")

            _assert_no_errors(page_errors, console_errors, bad_responses, label="prompt-popup")
        finally:
            context.close()
            browser.close()


def test_camera_getusermedia_race_and_track_leak_regression(live_server_url):
    """[회귀] 비동기 getUserMedia 경합(Start -> Flip -> Stop) 및 중복 Start 시 카메라 꺼짐 상태 유지와 트랙 누수 0건 검증."""
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 390, "height": 844})
        page = context.new_page()
        page_errors, console_errors, bad_responses = _attach_error_collectors(page)
        try:
            _login_studio_playwright(page, live_server_url)
            page.goto(f"{live_server_url}/host/mobile", wait_until="domcontentloaded")
            page.wait_for_selector("#btnMobileHostCamToggle")

            # 제어 가능한 지연 getUserMedia 및 가짜 MediaStreamTrack 모킹
            page.evaluate(
                """() => {
                    window.__pendingGUM = [];
                    window.__trackedStreams = [];
                    const makeFakeStream = (id, facingMode) => {
                        const stream = new MediaStream();
                        const track = {
                            id: 'track_' + id,
                            kind: 'video',
                            readyState: 'live',
                            stopped: false,
                            facingMode,
                            stop() {
                                this.stopped = true;
                                this.readyState = 'ended';
                            }
                        };
                        stream.getTracks = () => [track];
                        stream.getVideoTracks = () => [track];
                        stream.getAudioTracks = () => [];
                        window.__trackedStreams.push({ id, facingMode, stream, track });
                        return stream;
                    };
                    if (!navigator.mediaDevices) {
                        Object.defineProperty(navigator, 'mediaDevices', {
                            configurable: true,
                            value: {}
                        });
                    }
                    Object.defineProperty(navigator.mediaDevices, 'getUserMedia', {
                        configurable: true,
                        value: (constraints) => new Promise((resolve, reject) => {
                            const id = window.__pendingGUM.length + 1;
                            const facing = constraints?.video?.facingMode || 'unknown';
                            window.__pendingGUM.push({
                                id,
                                facing,
                                resolve: () => resolve(makeFakeStream(id, facing)),
                                reject: (err) => reject(err)
                            });
                        })
                    });
                }"""
            )

            # (a) Start -> resolve #1 -> Flip(pending #2) -> Stop -> resolve #2 -> 카메라 OFF 유지 & 모든 트랙 stop()
            page.click("#btnMobileHostCamToggle")
            page.wait_for_function("() => window.__pendingGUM.length === 1")
            page.evaluate("() => window.__pendingGUM[0].resolve()")
            page.wait_for_selector("#btnMobileHostCamFlip", state="visible")

            page.click("#btnMobileHostCamFlip")
            page.wait_for_function("() => window.__pendingGUM.length === 2")

            # Flip의 getUserMedia(#2)가 아직 대기 중일 때 Stop 클릭
            page.click("#btnMobileHostCamToggle")
            page.evaluate("() => window.__pendingGUM[1].resolve()")
            page.wait_for_timeout(150)

            state_a = page.evaluate(
                """() => {
                    const v = document.getElementById('mobileHostCameraVideo');
                    const flip = document.getElementById('btnMobileHostCamFlip');
                    const unstopped = window.__trackedStreams.filter(s => !s.track.stopped).map(s => s.id);
                    return {
                        srcObjectSet: !!(v && v.srcObject),
                        flipVisible: !!(flip && getComputedStyle(flip).display !== 'none'),
                        totalStreams: window.__trackedStreams.length,
                        unstopped
                    };
                }"""
            )
            assert state_a["srcObjectSet"] is False, f"Stop 후 지연 resolve된 카메라가 다시 켜짐: {state_a}"
            assert state_a["flipVisible"] is False, f"Stop 후 전환 버튼이 남아 있음: {state_a}"
            assert state_a["totalStreams"] == 2
            assert state_a["unstopped"] == [], f"Stop 후 중지되지 않은 누수 트랙 존재: {state_a}"

            # (b) getUserMedia 대기 중 Start 더블클릭 -> 선행/무효 스트림 트랙 전부 stop(), 누수 0건
            page.evaluate(
                """() => {
                    window.__pendingGUM = [];
                    window.__trackedStreams = [];
                }"""
            )
            page.click("#btnMobileHostCamToggle")
            page.click("#btnMobileHostCamToggle")
            page.wait_for_function("() => window.__pendingGUM.length >= 1")
            page.evaluate("() => window.__pendingGUM.forEach(item => item.resolve())")
            page.wait_for_timeout(150)

            state_b = page.evaluate(
                """() => {
                    const v = document.getElementById('mobileHostCameraVideo');
                    const liveStream = v ? v.srcObject : null;
                    const leaked = window.__trackedStreams.filter(
                        s => s.stream !== liveStream && !s.track.stopped
                    ).map(s => s.id);
                    return {
                        hasLiveStream: !!liveStream,
                        totalStreams: window.__trackedStreams.length,
                        leaked
                    };
                }"""
            )
            assert state_b["leaked"] == [], f"대기 중 더블클릭으로 대체된 스트림 트랙 누수 발생: {state_b}"

            # 활성 스트림이 남아있다면 Stop 클릭 후 잔여 미중지 트랙 0건 확인
            if state_b["hasLiveStream"]:
                page.click("#btnMobileHostCamToggle")
                page.wait_for_timeout(100)
            remaining_unstopped = page.evaluate(
                "() => window.__trackedStreams.filter(s => !s.track.stopped).map(s => s.id)"
            )
            assert remaining_unstopped == [], f"최종 Stop 후 미중지 트랙 잔존: {remaining_unstopped}"

            _assert_no_errors(page_errors, console_errors, bad_responses, label="camera-race-leak")
        finally:
            context.close()
            browser.close()


def test_bottom_header_double_click_selection_trap_regression(live_server_url):
    """[회귀] #mobileHostBottomHeader 빠른 더블클릭 시 텍스트 선택 함정 없이 후속 단일 클릭 전환이 정상 동작해야 합니다."""
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 390, "height": 844})
        page = context.new_page()
        page_errors, console_errors, bad_responses = _attach_error_collectors(page)
        try:
            _login_studio_playwright(page, live_server_url)
            page.goto(f"{live_server_url}/host/mobile", wait_until="domcontentloaded")
            page.wait_for_selector("#mobileHostBottomModeLabel")

            # 헤더 라벨 텍스트 위를 빠르게 더블클릭
            page.locator("#mobileHostBottomModeLabel").dblclick()
            page.wait_for_timeout(100)

            selected_text = page.evaluate(
                "() => (window.getSelection ? window.getSelection().toString().trim() : '')"
            )
            assert selected_text == "", (
                f"헤더 더블클릭 시 텍스트 선택이 남아 이후 패널 전환을 차단함: {selected_text!r}"
            )

            # 더블클릭 직후의 활성 패널 상태에서 단일 클릭 시 반대 패널로 전환되고, 다시 클릭 시 복귀해야 함
            chat_before = page.locator("#mobileHostChatView").is_visible()
            page.click("#mobileHostBottomHeader", position={"x": 40, "y": 14})
            page.wait_for_timeout(100)
            chat_after_one = page.locator("#mobileHostChatView").is_visible()
            prod_after_one = page.locator("#mobileHostProductView").is_visible()
            assert chat_after_one != chat_before, "더블클릭 이후 단일 클릭 전환이 동작하지 않음"
            assert prod_after_one is (not chat_after_one)

            page.click("#mobileHostBottomHeader", position={"x": 40, "y": 14})
            page.wait_for_timeout(100)
            assert page.locator("#mobileHostChatView").is_visible() is chat_before

            _assert_no_errors(page_errors, console_errors, bad_responses, label="header-dblclick")
        finally:
            context.close()
            browser.close()


@pytest.mark.parametrize("viewport", [(390, 844), (768, 1024)])
def test_admin_mobile_and_tablet_topbar_no_horizontal_overflow_regression(live_server_url, viewport):
    """[회귀] 모바일(390x844) 및 태블릿(768x1024) /admin 상단 바 줄바꿈 및 가로 넘침 0px 검증."""
    width, height = viewport
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": width, "height": height})
        page = context.new_page()
        page_errors, console_errors, bad_responses = _attach_error_collectors(page)
        try:
            _login_admin_playwright(page, live_server_url)
            page.wait_for_selector("#adminTopMobileHostBtn", state="visible")
            page.wait_for_timeout(150)

            overflow_info = page.evaluate(
                """() => {
                    const iw = window.innerWidth;
                    const sw = document.documentElement.scrollWidth;
                    const topbar = document.querySelector('.admin-topbar');
                    const tbRect = topbar ? topbar.getBoundingClientRect() : null;
                    const btns = Array.from(document.querySelectorAll('.admin-topbar .top-btn'))
                        .filter(el => getComputedStyle(el).display !== 'none')
                        .map(el => {
                            const r = el.getBoundingClientRect();
                            return {
                                id: el.id || el.textContent.trim().slice(0, 20),
                                left: r.left,
                                right: r.right,
                                width: r.width,
                                height: r.height,
                            };
                        });
                    const outOfBounds = btns.filter(b => b.left < -1 || b.right > iw + 1);
                    return {
                        iw,
                        sw,
                        topbarRight: tbRect ? tbRect.right : 0,
                        btnCount: btns.length,
                        outOfBounds,
                    };
                }"""
            )
            assert overflow_info["sw"] <= overflow_info["iw"], (
                f"/admin {width}x{height} 가로 스크롤 발생: {overflow_info}"
            )
            assert overflow_info["topbarRight"] <= overflow_info["iw"] + 1, (
                f"/admin {width}x{height} .admin-topbar 우측 이탈: {overflow_info}"
            )
            assert overflow_info["btnCount"] >= 5
            assert overflow_info["outOfBounds"] == [], (
                f"/admin {width}x{height} 상단 바 버튼 뷰포트 이탈: {overflow_info['outOfBounds']}"
            )

            _assert_no_errors(page_errors, console_errors, bad_responses, label=f"admin-topbar-{width}x{height}")
        finally:
            context.close()
            browser.close()


def test_host_mobile_https_camera_switch_contract(isolated_env, monkeypatch):
    """/host/mobile HTML에 https_port 및 #btnSwitchHttpsCamera / HTTPS 전환 로직이 포함되는지 검증."""
    monkeypatch.setenv("HTTPS_PORT", "5443")
    client = live_commerce_server.app.test_client()
    _set_studio_session(client, isolated_env["admin_user"])
    res = client.get("/host/mobile")
    assert res.status_code == 200
    html = res.get_data(as_text=True)
    assert "const HTTPS_PORT = 5443;" in html
    assert 'id="btnSwitchHttpsCamera"' in html
    assert "isInsecureNonLocalHttp" in html
    assert "buildHttpsCameraUrl" in html
    assert "모바일 브라우저는 HTTPS(:${HTTPS_PORT}) 연결에서만 카메라를 열 수 있습니다." in html


def test_host_mobile_https_camera_switch_navigation(live_server_url):
    """비보안 HTTP 상태에서 #btnSwitchHttpsCamera 표시 및 클릭 시 https://...:5443/... 전환 URL 생성 검증."""
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 390, "height": 844})
        page = context.new_page()
        page_errors, console_errors, bad_responses = _attach_error_collectors(page)
        navigated_https_urls = []

        def _intercept_https(route):
            navigated_https_urls.append(route.request.url)
            route.fulfill(status=200, content_type="text/html", body="<html><body>HTTPS OK</body></html>")

        page.route("https://127.0.0.1:5443/**", _intercept_https)
        try:
            _login_studio_playwright(page, live_server_url)
            page.goto(f"{live_server_url}/host/mobile", wait_until="domcontentloaded")
            page.wait_for_selector("#btnMobileHostCamToggle")

            built_url = page.evaluate("() => buildHttpsCameraUrl()")
            assert built_url == "https://127.0.0.1:5443/host/mobile"

            # 비-localhost HTTP + getUserMedia 미지원 상태 시뮬레이션 (자동 초기화 경로)
            page.evaluate(
                """() => {
                    window.isInsecureNonLocalHttp = () => true;
                    Object.defineProperty(navigator, 'mediaDevices', {
                        configurable: true,
                        value: undefined
                    });
                    startLocalCamera(false);
                }"""
            )
            page.wait_for_selector("#btnSwitchHttpsCamera", state="visible")
            hint_text = page.locator("#mobileHostCamHintText").inner_text().strip()
            assert "HTTPS(:5443)" in hint_text

            # #btnSwitchHttpsCamera 클릭 시 https://...:5443/host/mobile로 전환
            with page.expect_navigation(wait_until="domcontentloaded"):
                page.click("#btnSwitchHttpsCamera")

            assert navigated_https_urls == ["https://127.0.0.1:5443/host/mobile"]
            _assert_no_errors(page_errors, console_errors, bad_responses, label="https-camera-switch")
        finally:
            context.close()
            browser.close()


def test_obs_priority_over_local_camera_and_fallback(live_server_url):
    """로컬 카메라 활성 + MONITOR 모드에서는 #mobileHostCameraVideo(opacity:1)와
    #mobileHostOverlayIframe(/overlay?mode=monitor 또는 /overlay/obs?mode=monitor)을 직접 표시하고
    500ms broadcast-frame 폴링을 건너뛰며 백그라운드 /api/camera/frame 업로드는 유지됨을 검증.
    또한 로컬 카메라 비활성 또는 YOUTUBE 모드에서는 #mobileHostStreamImg가 표시됨을 검증."""
    import base64
    import json

    # 1x1 유효 PNG 이미지 바이트
    tiny_png = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
    )

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 390, "height": 844})
        page = context.new_page()
        page_errors, console_errors, bad_responses = _attach_error_collectors(page)

        obs_state = {"mode": "200", "host_view_mode": "MONITOR"}
        cam_upload_count = {"count": 0}
        broadcast_frame_count = {"count": 0}

        def _handle_broadcast_frame(route):
            broadcast_frame_count["count"] += 1
            mode = obs_state["mode"]
            if mode == "200":
                route.fulfill(status=200, content_type="image/png", body=tiny_png)
            elif mode == "204":
                route.fulfill(status=204, body=b"")
            else:
                route.fulfill(status=404, body=b"Not Found")

        def _handle_site_mirror_frame(route):
            route.fulfill(status=200, content_type="image/png", body=tiny_png)

        def _handle_camera_upload(route):
            cam_upload_count["count"] += 1
            route.fulfill(status=200, content_type="application/json", body='{"ok": true}')

        def _handle_host_data(route):
            resp = route.fetch()
            try:
                data = resp.json()
                data["host_view_mode"] = {"mode": obs_state["host_view_mode"]}
                route.fulfill(
                    status=resp.status,
                    headers=dict(resp.headers),
                    content_type="application/json",
                    body=json.dumps(data, ensure_ascii=False),
                )
            except Exception:
                route.fulfill(response=resp)

        page.route("**/api/host/broadcast-frame.jpg*", _handle_broadcast_frame)
        page.route("**/api/host/site-mirror/frame.jpg*", _handle_site_mirror_frame)
        page.route("**/api/camera/frame*", _handle_camera_upload)
        page.route("**/api/host/data*", _handle_host_data)

        try:
            _login_studio_playwright(page, live_server_url)
            page.goto(f"{live_server_url}/host/mobile", wait_until="domcontentloaded")
            page.wait_for_selector("#btnMobileHostCamToggle")

            # 1) 로컬 카메라 비활성 상태 -> #mobileHostStreamImg 표시, 오버레이 iframe 숨김
            page.wait_for_function(
                """() => {
                    const img = document.getElementById('mobileHostStreamImg');
                    const overlay = document.getElementById('mobileHostOverlayIframe');
                    const badge = document.getElementById('mobileHostVideoModeBadge');
                    return img && getComputedStyle(img).display === 'block'
                        && overlay && getComputedStyle(overlay).display === 'none'
                        && badge && badge.textContent.includes('OBS 송출 화면');
                }""",
                timeout=5000,
            )

            # 가짜 canvas MediaStream 주입 (실제 videoWidth/Height 생성 -> /api/camera/frame 업로드 유도)
            page.evaluate(
                """() => {
                    const c = document.createElement('canvas');
                    c.width = 64;
                    c.height = 64;
                    const ctx = c.getContext('2d');
                    ctx.fillStyle = '#2563eb';
                    ctx.fillRect(0, 0, 64, 64);
                    const fakeStream = c.captureStream(15);
                    if (!navigator.mediaDevices) {
                        Object.defineProperty(navigator, 'mediaDevices', {
                            configurable: true,
                            value: {},
                        });
                    }
                    Object.defineProperty(navigator.mediaDevices, 'getUserMedia', {
                        configurable: true,
                        value: async () => fakeStream,
                    });
                }"""
            )

            # 2) 로컬 카메라 켜기 (MONITOR 모드) -> 직접 카메라(opacity:1) + 투명 OBS 오버레이 iframe 표시
            page.click("#btnMobileHostCamToggle")
            page.wait_for_function(
                """() => {
                    const cam = document.getElementById('mobileHostCameraVideo');
                    const overlay = document.getElementById('mobileHostOverlayIframe');
                    const img = document.getElementById('mobileHostStreamImg');
                    const badge = document.getElementById('mobileHostVideoModeBadge');
                    return cam && getComputedStyle(cam).display === 'block'
                        && getComputedStyle(cam).opacity === '1'
                        && overlay && getComputedStyle(overlay).display === 'block'
                        && img && getComputedStyle(img).display === 'none'
                        && badge && badge.textContent.includes('카메라 + OBS 오버레이');
                }""",
                timeout=5000,
            )

            direct_cam_state = page.evaluate(
                """() => {
                    const img = document.getElementById('mobileHostStreamImg');
                    const cam = document.getElementById('mobileHostCameraVideo');
                    const overlay = document.getElementById('mobileHostOverlayIframe');
                    const badge = document.getElementById('mobileHostVideoModeBadge');
                    const ph = document.getElementById('mobileHostVideoPlaceholder');
                    return {
                        imgDisplay: getComputedStyle(img).display,
                        camDisplay: getComputedStyle(cam).display,
                        camOpacity: getComputedStyle(cam).opacity,
                        camZ: getComputedStyle(cam).zIndex,
                        camPointer: getComputedStyle(cam).pointerEvents,
                        overlayDisplay: getComputedStyle(overlay).display,
                        overlayZ: getComputedStyle(overlay).zIndex,
                        overlayPointer: getComputedStyle(overlay).pointerEvents,
                        overlaySrc: overlay.getAttribute('src') || '',
                        phDisplay: getComputedStyle(ph).display,
                        badgeText: badge ? badge.textContent.trim() : '',
                    };
                }"""
            )
            assert direct_cam_state["imgDisplay"] == "none"
            assert direct_cam_state["camDisplay"] == "block"
            assert direct_cam_state["camOpacity"] == "1"
            assert direct_cam_state["camZ"] == "1"
            assert direct_cam_state["camPointer"] == "none"
            assert direct_cam_state["overlayDisplay"] == "block"
            assert direct_cam_state["overlayZ"] == "3"
            assert direct_cam_state["overlayPointer"] == "none"
            assert (
                "/overlay?mode=monitor" in direct_cam_state["overlaySrc"]
                or "/overlay/obs?mode=monitor" in direct_cam_state["overlaySrc"]
            )
            assert direct_cam_state["phDisplay"] == "none"
            assert "📺 카메라 + OBS 오버레이" in direct_cam_state["badgeText"]

            # 백그라운드 /api/camera/frame 업로드는 지속되고, broadcast-frame.jpg 폴링은 건너뛰는지 검증
            uploads_before = cam_upload_count["count"]
            frames_before = broadcast_frame_count["count"]
            page.wait_for_timeout(450)
            assert cam_upload_count["count"] > uploads_before, (
                f"로컬 카메라 직접 표시 중 백그라운드 카메라 업로드가 중단됨: before={uploads_before}, after={cam_upload_count['count']}"
            )
            assert broadcast_frame_count["count"] == frames_before, (
                f"로컬 카메라+MONITOR 모드에서 불필요한 broadcast-frame.jpg 폴링이 발생함: before={frames_before}, after={broadcast_frame_count['count']}"
            )

            # 3) YOUTUBE(사이트 미러) 모드 전환 -> #mobileHostStreamImg 표시, 오버레이 iframe 숨김
            obs_state["host_view_mode"] = "YOUTUBE"
            page.wait_for_function(
                """() => {
                    const img = document.getElementById('mobileHostStreamImg');
                    const overlay = document.getElementById('mobileHostOverlayIframe');
                    const cam = document.getElementById('mobileHostCameraVideo');
                    const badge = document.getElementById('mobileHostVideoModeBadge');
                    return img && getComputedStyle(img).display === 'block'
                        && overlay && getComputedStyle(overlay).display === 'none'
                        && cam && getComputedStyle(cam).opacity === '0'
                        && badge && badge.textContent.includes('OBS 송출 화면');
                }""",
                timeout=5000,
            )

            # 4) MONITOR 모드 복귀 -> 다시 직접 카메라 + OBS 오버레이 복원
            obs_state["host_view_mode"] = "MONITOR"
            page.wait_for_function(
                """() => {
                    const cam = document.getElementById('mobileHostCameraVideo');
                    const overlay = document.getElementById('mobileHostOverlayIframe');
                    const img = document.getElementById('mobileHostStreamImg');
                    const badge = document.getElementById('mobileHostVideoModeBadge');
                    return cam && getComputedStyle(cam).opacity === '1'
                        && overlay && getComputedStyle(overlay).display === 'block'
                        && img && getComputedStyle(img).display === 'none'
                        && badge && badge.textContent.includes('카메라 + OBS 오버레이');
                }""",
                timeout=5000,
            )

            _assert_no_errors(page_errors, console_errors, bad_responses, label="obs-priority-fallback")
        finally:
            context.close()
            browser.close()


def test_host_prompt_modal_auto_opens_on_new_cue_and_respects_dismiss(live_server_url):
    """새 PD 지시(latest_cue) 또는 고정 질문(pinned_question) 수신 시 #hostPromptModal이 자동 오픈되고, 닫기 후 동일 키로는 재오픈되지 않는지 검증."""
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 390, "height": 844})
        page = context.new_page()
        page_errors, console_errors, bad_responses = _attach_error_collectors(page)
        try:
            _login_studio_playwright(page, live_server_url)

            poll_state = {
                "latest_cue": None,
                "pinned_question": None,
                "poll_count": 0,
            }

            def handle_host_data(route):
                poll_state["poll_count"] += 1
                payload = {
                    "is_live": False,
                    "broadcast_started_ms": None,
                    "latest_cue": poll_state["latest_cue"],
                    "pinned_question": poll_state["pinned_question"],
                    "timer": {"active": False, "remaining_seconds": 0},
                    "pinned_product": None,
                    "all_products": [],
                    "recent_chats": [],
                    "stats": {"chats": 0},
                }
                route.fulfill(
                    status=200,
                    content_type="application/json",
                    body=json.dumps(payload, ensure_ascii=False),
                )

            page.route("**/api/host/data*", handle_host_data)
            page.goto(f"{live_server_url}/host/mobile", wait_until="domcontentloaded")
            page.wait_for_selector("#mobileHostShell")
            page.wait_for_function("() => true")
            page.wait_for_timeout(300)

            modal = page.locator("#hostPromptModal")
            assert not modal.is_visible()
            assert "is-open" not in (modal.get_attribute("class") or "")

            # 1) 새 latest_cue 수신 -> 자동 오픈
            poll_state["latest_cue"] = {
                "id": 101,
                "cue_text": "첫 번째 긴급 지시입니다",
                "priority": "URGENT",
                "created_at": "2026-12-16 01:00:00",
            }
            page.wait_for_selector("#hostPromptModal.is-open", state="visible", timeout=5000)
            assert "첫 번째 긴급 지시입니다" in page.locator("#mobilePromptCueText").inner_text()

            # 2) 닫기 버튼 클릭 -> 닫힘 유지, 동일 cue로 재오픈되지 않음
            page.click("#btnCloseHostPromptPopup")
            page.wait_for_selector("#hostPromptModal", state="hidden", timeout=3000)
            assert "is-open" not in (modal.get_attribute("class") or "")

            polls_after_close = poll_state["poll_count"]
            page.wait_for_function(
                "(target) => window.__pollCheckCount ? window.__pollCheckCount >= target : true",
                arg=polls_after_close,
            )
            page.wait_for_timeout(2300)
            assert poll_state["poll_count"] >= polls_after_close + 1
            assert not modal.is_visible()
            assert "is-open" not in (modal.get_attribute("class") or "")

            # 3) 더 새로운 latest_cue 도착 -> 다시 자동 오픈
            poll_state["latest_cue"] = {
                "id": 102,
                "cue_text": "두 번째 새로운 지시입니다",
                "priority": "NORMAL",
                "created_at": "2026-12-16 01:00:10",
            }
            page.wait_for_selector("#hostPromptModal.is-open", state="visible", timeout=5000)
            assert "두 번째 새로운 지시입니다" in page.locator("#mobilePromptCueText").inner_text()

            # 4) Escape 닫기 후 새로운 pinned_question 수신 -> 다시 자동 오픈
            page.keyboard.press("Escape")
            page.wait_for_selector("#hostPromptModal", state="hidden", timeout=3000)

            poll_state["pinned_question"] = {
                "user": "박쇼퍼",
                "question": "사이즈 정사이즈인가요?",
                "platform": "YOUTUBE",
                "pinned_at": "2026-12-16 01:00:20",
            }
            page.wait_for_selector("#hostPromptModal.is-open", state="visible", timeout=5000)
            assert "사이즈 정사이즈인가요?" in page.locator("#mobilePromptQuestionText").inner_text()

            _assert_no_errors(page_errors, console_errors, bad_responses, label="prompt-auto-open")
        finally:
            context.close()
            browser.close()


def test_host_prompt_modal_auto_closes_when_pd_clears_cue(live_server_url):
    """스튜디오에서 지시 '✕ 내리기'(/api/host/clear-cues) 호출 시 모바일 #hostPromptModal 자체가 자동 닫히며, 수동 오픈은 유지되는지 검증."""
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 390, "height": 844})
        page = context.new_page()
        page_errors, console_errors, bad_responses = _attach_error_collectors(page)
        try:
            _login_studio_playwright(page, live_server_url)
            page.goto(f"{live_server_url}/host/mobile", wait_until="domcontentloaded")
            page.wait_for_selector("#mobileHostShell")
            modal = page.locator("#hostPromptModal")
            assert not modal.is_visible()

            # 1) PD 지시 전송 -> 자동 오픈
            res_cue = page.evaluate(
                """async () => {
                    const base = window.__OBS_BASE_URL__ || '';
                    const r = await fetch(base + '/api/host/cue', {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ cue_text: '내리기 자동 닫기 테스트', priority: 'URGENT' })
                    });
                    return r.status;
                }"""
            )
            assert res_cue == 200
            page.wait_for_selector("#hostPromptModal.is-open", state="visible", timeout=5000)

            # 2) 스튜디오에서 '✕ 내리기'(/api/host/clear-cues) 실행 -> 모바일 팝업 자동 닫힘
            res_clear = page.evaluate(
                """async () => {
                    const base = window.__OBS_BASE_URL__ || '';
                    const r = await fetch(base + '/api/host/clear-cues', { method: 'POST' });
                    return r.status;
                }"""
            )
            assert res_clear == 200
            page.wait_for_selector("#hostPromptModal", state="hidden", timeout=5000)
            assert "is-open" not in (modal.get_attribute("class") or "")

            # 3) 지시가 없는 상태에서 사용자가 수동 오픈 -> 폴링이 돌아도 닫히지 않음
            page.click("#btnOpenHostPromptPopup")
            page.wait_for_selector("#hostPromptModal.is-open", state="visible", timeout=3000)
            page.wait_for_timeout(1600)
            assert modal.is_visible()
            assert "is-open" in (modal.get_attribute("class") or "")

            # 4) 수동 닫기 후 새 지시 전송 -> 다시 자동 오픈
            page.click("#btnCloseHostPromptPopup")
            page.wait_for_selector("#hostPromptModal", state="hidden", timeout=3000)
            res_cue2 = page.evaluate(
                """async () => {
                    const base = window.__OBS_BASE_URL__ || '';
                    const r = await fetch(base + '/api/host/cue', {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ cue_text: '두 번째 자동 오픈 테스트', priority: 'NORMAL' })
                    });
                    return r.status;
                }"""
            )
            assert res_cue2 == 200
            page.wait_for_selector("#hostPromptModal.is-open", state="visible", timeout=5000)

            _assert_no_errors(page_errors, console_errors, bad_responses, label="prompt-auto-close-pd")
        finally:
            context.close()
            browser.close()


def test_host_mobile_camera_portrait_constraints_contract(isolated_env):
    """/host/mobile HTML에 세로형(720x1280, 9:16) 카메라 제약 및 범용 9:16 중앙 크롭(targetRatio = 9 / 16) 로직이 포함되고 1280x720 가로 제약이 제거되었는지 검증."""
    client = live_commerce_server.app.test_client()
    _set_studio_session(client, isolated_env["admin_user"])
    res = client.get("/host/mobile")
    assert res.status_code == 200
    html = res.get_data(as_text=True)

    assert "width: { ideal: 720 }, height: { ideal: 1280 }, aspectRatio: { ideal: 9 / 16 }" in html
    assert "aspectRatio: { ideal: 9 / 16 }" in html
    assert "width: { ideal: 1280 }, height: { ideal: 720 }" not in html
    assert "const targetRatio = 9 / 16;" in html
    assert "srcRatio > targetRatio" in html
    assert "srcRatio < targetRatio" in html
    assert "Math.round(vh * targetRatio)" in html
    assert "Math.round(vw / targetRatio)" in html


@pytest.mark.parametrize("viewport", [(390, 844), (1280, 800)])
def test_host_mobile_916_stage_cover_and_overlay_alignment(live_server_url, viewport):
    """모바일(390x844) 및 PC(1280x800) 뷰포트에서 #mobileHostStage916 9:16 스테이지, object-fit: cover, DOM 계층 및 #mobileHostOverlayIframe 4변 경계 정합을 검증."""
    width, height = viewport
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": width, "height": height})
        page = context.new_page()
        page_errors, console_errors, bad_responses = _attach_error_collectors(page)

        def _handle_camera_upload(route):
            route.fulfill(status=200, content_type="application/json", body='{"ok": true}')

        def _handle_host_data(route):
            payload = {
                "is_live": False,
                "broadcast_started_ms": None,
                "latest_cue": None,
                "pinned_question": None,
                "timer": {"active": False, "remaining_seconds": 0},
                "pinned_product": None,
                "all_products": [],
                "recent_chats": [],
                "stats": {"chats": 0},
                "host_view_mode": {"mode": "MONITOR"},
            }
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps(payload, ensure_ascii=False),
            )

        page.route("**/api/camera/frame*", _handle_camera_upload)
        page.route("**/api/host/data*", _handle_host_data)

        try:
            _login_studio_playwright(page, live_server_url)
            page.goto(f"{live_server_url}/host/mobile", wait_until="domcontentloaded")
            page.wait_for_selector("#mobileHostVideoSection")
            page.wait_for_selector("#mobileHostStage916")
            page.wait_for_selector("#btnMobileHostCamToggle")

            # 1) DOM 계층 및 video/stream 스타일(object-fit: cover, centered object-position) 검증
            dom_and_styles = page.evaluate(
                """() => {
                    const sec = document.getElementById('mobileHostVideoSection');
                    const stage = document.getElementById('mobileHostStage916');
                    const stageChildIds = [
                        'mobileHostCameraVideo',
                        'mobileHostStreamImg',
                        'mobileHostMonitorVideo',
                        'mobileHostOverlayIframe',
                    ];
                    const directSecChildIds = [
                        'mobileHostVideoModeBadge',
                        'mobileHostCamFabWrap',
                        'mobileHostChatTipBadge',
                        'mobileHostVideoPlaceholder',
                    ];
                    const mediaIds = [
                        'mobileHostCameraVideo',
                        'mobileHostStreamImg',
                        'mobileHostMonitorVideo',
                    ];
                    const mediaStyles = {};
                    for (const id of mediaIds) {
                        const st = getComputedStyle(document.getElementById(id));
                        mediaStyles[id] = {
                            objectFit: st.objectFit,
                            objectPosition: st.objectPosition,
                        };
                    }
                    return {
                        stageParentId: stage && stage.parentElement ? stage.parentElement.id : null,
                        stageContainsAll: stageChildIds.every(id => {
                            const el = document.getElementById(id);
                            return !!(stage && el && stage.contains(el));
                        }),
                        directSecChildrenOk: directSecChildIds.every(id => {
                            const el = document.getElementById(id);
                            return !!(sec && el && el.parentElement === sec && (!stage || !stage.contains(el)));
                        }),
                        mediaStyles,
                    };
                }"""
            )
            assert dom_and_styles["stageParentId"] == "mobileHostVideoSection", dom_and_styles
            assert dom_and_styles["stageContainsAll"] is True, dom_and_styles
            assert dom_and_styles["directSecChildrenOk"] is True, dom_and_styles
            for media_id, st in dom_and_styles["mediaStyles"].items():
                assert st["objectFit"] == "cover", (media_id, st)
                assert st["objectPosition"] in ("50% 50%", "center center"), (media_id, st)

            # 2) 가짜 16:9 MediaStream 주입 후 카메라 활성화 -> 오버레이 iframe 표시
            page.evaluate(
                """() => {
                    const c = document.createElement('canvas');
                    c.width = 128;
                    c.height = 72;
                    const ctx = c.getContext('2d');
                    ctx.fillStyle = '#0f172a';
                    ctx.fillRect(0, 0, 128, 72);
                    const fakeStream = c.captureStream(15);
                    if (!navigator.mediaDevices) {
                        Object.defineProperty(navigator, 'mediaDevices', {
                            configurable: true,
                            value: {},
                        });
                    }
                    Object.defineProperty(navigator.mediaDevices, 'getUserMedia', {
                        configurable: true,
                        value: async () => fakeStream,
                    });
                }"""
            )
            page.click("#btnMobileHostCamToggle")
            page.wait_for_function(
                """() => {
                    const overlay = document.getElementById('mobileHostOverlayIframe');
                    return overlay && getComputedStyle(overlay).display === 'block';
                }""",
                timeout=5000,
            )
            page.wait_for_timeout(150)

            section_box = page.locator("#mobileHostVideoSection").bounding_box()
            stage_box = page.locator("#mobileHostStage916").bounding_box()
            overlay_box = page.locator("#mobileHostOverlayIframe").bounding_box()
            assert section_box is not None
            assert stage_box is not None
            assert overlay_box is not None
            assert stage_box["width"] > 0 and stage_box["height"] > 0
            assert overlay_box["width"] > 0 and overlay_box["height"] > 0

            # 3) #mobileHostStage916 정확한 9:16 비율, 섹션 내부 수평 중앙 정렬 검증
            stage_ratio = stage_box["width"] / stage_box["height"]
            assert abs(stage_ratio - (9 / 16)) < 0.02, (stage_ratio, stage_box)

            left_gap = stage_box["x"] - section_box["x"]
            right_gap = (section_box["x"] + section_box["width"]) - (stage_box["x"] + stage_box["width"])
            assert abs(left_gap - right_gap) <= 2, (left_gap, right_gap, stage_box, section_box)
            assert stage_box["x"] >= section_box["x"] - 1
            assert stage_box["x"] + stage_box["width"] <= section_box["x"] + section_box["width"] + 1
            assert stage_box["y"] >= section_box["y"] - 1
            assert stage_box["y"] + stage_box["height"] <= section_box["y"] + section_box["height"] + 1

            # 4) #mobileHostOverlayIframe 4변이 #mobileHostStage916 경계와 <= 2px 이내 일치, 가로 이탈 없음 검증
            assert abs(overlay_box["x"] - stage_box["x"]) <= 2, (overlay_box, stage_box)
            assert abs(overlay_box["y"] - stage_box["y"]) <= 2, (overlay_box, stage_box)
            assert abs(
                (overlay_box["x"] + overlay_box["width"])
                - (stage_box["x"] + stage_box["width"])
            ) <= 2, (overlay_box, stage_box)
            assert abs(
                (overlay_box["y"] + overlay_box["height"])
                - (stage_box["y"] + stage_box["height"])
            ) <= 2, (overlay_box, stage_box)

            assert overlay_box["x"] >= section_box["x"] - 1, (overlay_box, section_box)
            assert overlay_box["x"] + overlay_box["width"] <= section_box["x"] + section_box["width"] + 1, (
                overlay_box,
                section_box,
            )
            assert overlay_box["x"] >= -1 and overlay_box["x"] + overlay_box["width"] <= width + 1, (
                overlay_box,
                width,
            )

            scroll_dims = page.evaluate(
                "() => ({ sw: document.documentElement.scrollWidth, iw: window.innerWidth, sh: document.documentElement.scrollHeight, ih: window.innerHeight })"
            )
            assert scroll_dims["sw"] <= scroll_dims["iw"], scroll_dims
            assert scroll_dims["sh"] <= scroll_dims["ih"], scroll_dims

            _assert_no_errors(page_errors, console_errors, bad_responses, label=f"916-stage-fit-{width}x{height}")
        finally:
            context.close()
            browser.close()


def test_host_mobile_capture_canvas_916_normalization_e2e(live_server_url):
    """16:9, 4:3, 1:1, 3:4, 9:21 입력 스트림이 #mobileHostCaptureCanvas 및 업로드 JPEG 모두 9:16 비율로 정규화되는지 E2E 검증."""
    aspect_cases = [
        ("16:9", 320, 180),
        ("4:3", 320, 240),
        ("1:1", 240, 240),
        ("3:4", 240, 320),
        ("9:21", 180, 420),
    ]

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 390, "height": 844})
        page = context.new_page()
        page_errors, console_errors, bad_responses = _attach_error_collectors(page)

        uploaded_frames = []

        def _handle_camera_upload(route):
            body = route.request.post_data_buffer or b""
            uploaded_frames.append(body)
            route.fulfill(status=200, content_type="application/json", body='{"ok": true}')

        def _handle_host_data(route):
            payload = {
                "is_live": False,
                "broadcast_started_ms": None,
                "latest_cue": None,
                "pinned_question": None,
                "timer": {"active": False, "remaining_seconds": 0},
                "pinned_product": None,
                "all_products": [],
                "recent_chats": [],
                "stats": {"chats": 0},
                "host_view_mode": {"mode": "MONITOR"},
            }
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps(payload, ensure_ascii=False),
            )

        page.route("**/api/camera/frame*", _handle_camera_upload)
        page.route("**/api/host/data*", _handle_host_data)

        try:
            _login_studio_playwright(page, live_server_url)
            page.goto(f"{live_server_url}/host/mobile", wait_until="domcontentloaded")
            page.wait_for_selector("#btnMobileHostCamToggle")
            page.wait_for_selector("#mobileHostCaptureCanvas", state="attached")

            for label, src_w, src_h in aspect_cases:
                uploaded_frames.clear()
                page.evaluate(
                    """({ w, h }) => {
                        if (window.__fakeCamInterval) {
                            clearInterval(window.__fakeCamInterval);
                            window.__fakeCamInterval = null;
                        }
                        const c = document.createElement('canvas');
                        c.width = w;
                        c.height = h;
                        const ctx = c.getContext('2d');
                        const draw = () => {
                            ctx.fillStyle = '#1e293b';
                            ctx.fillRect(0, 0, w, h);
                            ctx.fillStyle = '#38bdf8';
                            ctx.fillRect(Math.floor(w * 0.25), Math.floor(h * 0.25), Math.floor(w * 0.5), Math.floor(h * 0.5));
                        };
                        draw();
                        window.__fakeCamInterval = setInterval(draw, 80);
                        const fakeStream = c.captureStream(15);
                        if (!navigator.mediaDevices) {
                            Object.defineProperty(navigator, 'mediaDevices', {
                                configurable: true,
                                value: {},
                            });
                        }
                        Object.defineProperty(navigator.mediaDevices, 'getUserMedia', {
                            configurable: true,
                            value: async () => fakeStream,
                        });
                    }""",
                    {"w": src_w, "h": src_h},
                )

                with page.expect_response(
                    lambda resp: "/api/camera/frame" in resp.url and resp.request.method == "POST",
                    timeout=5000,
                ):
                    page.click("#btnMobileHostCamToggle")

                page.wait_for_function(
                    """() => {
                        const c = document.getElementById('mobileHostCaptureCanvas');
                        return c && c.width > 0 && c.height > 0 && c.height > c.width;
                    }""",
                    timeout=5000,
                )

                canvas_dims = page.evaluate(
                    """() => {
                        const c = document.getElementById('mobileHostCaptureCanvas');
                        return { width: c.width, height: c.height };
                    }"""
                )
                cw, ch = canvas_dims["width"], canvas_dims["height"]
                assert ch > cw, f"[{label}] captureCanvas 세로 비율 아님: {canvas_dims}"
                assert abs((cw / ch) - (9 / 16)) < 0.02, f"[{label}] captureCanvas 9:16 이탈: {canvas_dims}"

                assert len(uploaded_frames) >= 1, f"[{label}] 업로드 JPEG 프레임 미수신"
                with Image.open(io.BytesIO(uploaded_frames[-1])) as img:
                    jpeg_w, jpeg_h = img.size
                assert jpeg_h > jpeg_w, f"[{label}] 업로드 JPEG 세로 비율 아님: {(jpeg_w, jpeg_h)}"
                assert abs((jpeg_w / jpeg_h) - (9 / 16)) < 0.02, (
                    f"[{label}] 업로드 JPEG 9:16 이탈: {(jpeg_w, jpeg_h)}"
                )

                # 다음 입력 비율 테스트를 위해 카메라 중지
                page.click("#btnMobileHostCamToggle")
                page.wait_for_function(
                    """() => {
                        const v = document.getElementById('mobileHostCameraVideo');
                        return !v || !v.srcObject;
                    }""",
                    timeout=5000,
                )

            page.evaluate("() => { if (window.__fakeCamInterval) clearInterval(window.__fakeCamInterval); }")
            _assert_no_errors(page_errors, console_errors, bad_responses, label="capture-canvas-916")
        finally:
            context.close()
            browser.close()


def test_tenant_mobile_host_camera_upload_csrf_and_background_visibility(live_server_url):
    """[M3] 테넌트(/guest1/obs/host/mobile) 카메라 업로드 시 X-CSRF-Token + credentials:'same-origin' 전송,
    visibilityState='hidden' 상태에서도 250ms 주기로 송출 지속, 'visible' 복귀 시 즉시 100ms 주기로 재가속되는지 검증."""
    _create_approved_tenant("guest1", "guest1_owner", tenant_provisioning.PROJECT_ROOT)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 390, "height": 844})
        page = context.new_page()
        page_errors, console_errors, bad_responses = _attach_error_collectors(page)

        recorded_http_requests = []

        def _on_request(req):
            if "/api/camera/frame" in req.url and req.method == "POST":
                recorded_http_requests.append({
                    "url": req.url,
                    "headers": dict(req.all_headers()),
                })

        page.on("request", _on_request)

        try:
            _login_studio_playwright(page, live_server_url, username="guest1_owner", password="SellerPassword123!")
            page.goto(f"{live_server_url}/guest1/obs/host/mobile", wait_until="domcontentloaded")
            page.wait_for_selector("#btnMobileHostCamToggle")

            page_meta = page.evaluate(
                """() => {
                    const meta = document.querySelector('meta[name="csrf-token"]');
                    const csrf = window.__CSRF_TOKEN__ || (meta ? meta.getAttribute('content') : '') || '';
                    return {
                        obsBase: window.__OBS_BASE_URL__ || '',
                        csrf,
                    };
                }"""
            )
            assert page_meta["obsBase"] == "/guest1/obs"
            assert page_meta["csrf"]

            # 가짜 카메라 스트림 + fetch(credentials/headers) + setTimeout(100ms/250ms) + visibilityState 제어 주입
            page.evaluate(
                """() => {
                    window.__mockVisState = 'visible';
                    Object.defineProperty(document, 'visibilityState', {
                        configurable: true,
                        get: () => window.__mockVisState,
                    });

                    window.__camFetchCalls = [];
                    const origFetch = window.fetch.bind(window);
                    window.fetch = function(input, init) {
                        const url = typeof input === 'string' ? input : (input && input.url) || '';
                        if (url.includes('/api/camera/frame')) {
                            window.__camFetchCalls.push({
                                url,
                                method: (init && init.method) || 'GET',
                                credentials: init && init.credentials,
                                headers: Object.assign({}, (init && init.headers) || {}),
                                vis: document.visibilityState,
                                ts: Date.now(),
                            });
                        }
                        return origFetch(input, init);
                    };

                    window.__camTimerDelays = [];
                    const origSetTimeout = window.setTimeout.bind(window);
                    window.setTimeout = function(fn, delay, ...args) {
                        if (typeof fn === 'function' && fn.name === 'uploadLocalCameraFrameOnce') {
                            window.__camTimerDelays.push({
                                delay: Number(delay),
                                vis: document.visibilityState,
                                ts: Date.now(),
                            });
                        }
                        return origSetTimeout(fn, delay, ...args);
                    };

                    const c = document.createElement('canvas');
                    c.width = 180;
                    c.height = 320;
                    const ctx = c.getContext('2d');
                    let tick = 0;
                    const draw = () => {
                        tick += 1;
                        ctx.fillStyle = tick % 2 === 0 ? '#1e293b' : '#312e81';
                        ctx.fillRect(0, 0, 180, 320);
                        ctx.fillStyle = '#38bdf8';
                        ctx.fillRect(30, 60, 120, 200);
                    };
                    draw();
                    window.__fakeCamInterval = origSetTimeout ? setInterval(draw, 60) : null;
                    const fakeStream = c.captureStream(15);
                    if (!navigator.mediaDevices) {
                        Object.defineProperty(navigator, 'mediaDevices', { configurable: true, value: {} });
                    }
                    Object.defineProperty(navigator.mediaDevices, 'getUserMedia', {
                        configurable: true,
                        value: async () => fakeStream,
                    });
                }"""
            )

            with page.expect_response(
                lambda r: "/guest1/obs/api/camera/frame" in r.url and r.request.method == "POST",
                timeout=5000,
            ) as first_resp_info:
                page.click("#btnMobileHostCamToggle")
            assert first_resp_info.value.status == 200

            # visible 상태에서 최소 2회 이상 전송 및 100ms 스케줄 확인
            page.wait_for_function("() => window.__camFetchCalls.length >= 2 && window.__camTimerDelays.some(d => d.vis === 'visible' && d.delay === 100)", timeout=5000)

            visible_calls = page.evaluate("() => window.__camFetchCalls")
            assert len(visible_calls) >= 2
            for call in visible_calls:
                assert "/guest1/obs/api/camera/frame" in call["url"], call
                assert "src=mobile_host" in call["url"], call
                assert call["credentials"] == "same-origin", call
                assert call["headers"].get("X-CSRF-Token") == page_meta["csrf"], call

            assert len(recorded_http_requests) >= 1
            for req in recorded_http_requests:
                assert "/guest1/obs/api/camera/frame" in req["url"]
                assert req["headers"].get("x-csrf-token") == page_meta["csrf"]
                assert "cookie" in req["headers"], "credentials:'same-origin' 세션 쿠키가 전송되지 않았습니다."

            # 백그라운드 탭 전환(hidden): 송출 중단 없이 250ms 주기로 계속 전송되어야 함
            hidden_start_count = page.evaluate("() => { window.__camTimerDelays = []; return window.__camFetchCalls.length; }")
            page.evaluate(
                """() => {
                    window.__mockVisState = 'hidden';
                    document.dispatchEvent(new Event('visibilitychange'));
                }"""
            )
            page.wait_for_function(
                """(startCount) => {
                    const hiddenCalls = window.__camFetchCalls.slice(startCount).filter(c => c.vis === 'hidden');
                    const has250 = window.__camTimerDelays.some(d => d.vis === 'hidden' && d.delay === 250);
                    return hiddenCalls.length >= 2 && has250;
                }""",
                arg=hidden_start_count,
                timeout=5000,
            )

            # visible 복귀: visibilitychange 즉시 업로드 재개 및 100ms 주기 재가속 확인
            reaccel_start = page.evaluate("() => { window.__camTimerDelays = []; window.__revisTs = Date.now(); return window.__camFetchCalls.length; }")
            page.evaluate(
                """() => {
                    window.__mockVisState = 'visible';
                    document.dispatchEvent(new Event('visibilitychange'));
                }"""
            )
            page.wait_for_function(
                """(startCount) => {
                    const visCalls = window.__camFetchCalls.slice(startCount).filter(c => c.vis === 'visible');
                    const has100 = window.__camTimerDelays.some(d => d.vis === 'visible' && d.delay === 100);
                    return visCalls.length >= 2 && has100;
                }""",
                arg=reaccel_start,
                timeout=5000,
            )
            first_reaccel_delta = page.evaluate(
                """(startCount) => {
                    const first = window.__camFetchCalls.slice(startCount).find(c => c.vis === 'visible');
                    return first ? (first.ts - window.__revisTs) : 9999;
                }""",
                arg=reaccel_start,
            )
            assert first_reaccel_delta < 200, f"visible 복귀 후 즉시 재가속되지 않음: delta={first_reaccel_delta}ms"

            # 정리
            page.click("#btnMobileHostCamToggle")
            page.evaluate("() => { if (window.__fakeCamInterval) clearInterval(window.__fakeCamInterval); }")
            _assert_no_errors(page_errors, console_errors, bad_responses, label="tenant-bg-upload")
        finally:
            context.close()
            browser.close()


def test_mobile_host_camera_upload_auth_hint_and_stale_seq_guard(live_server_url):
    """[M3] /api/camera/frame 연속 401/403 시 #mobileHostCamHint 안내 표시, 단발 401 후 200 무표시,
    복구 200 시 힌트 해제, 카메라 stop/restart 후 지연 응답(reqSeq !== cameraRequestSeq) 상태 오염 방지를 검증."""
    _create_approved_tenant("guest1", "guest1_owner", tenant_provisioning.PROJECT_ROOT)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 390, "height": 844})
        page = context.new_page()
        page_errors, console_errors, bad_responses = _attach_error_collectors(page)

        try:
            _login_studio_playwright(page, live_server_url, username="guest1_owner", password="SellerPassword123!")
            page.goto(f"{live_server_url}/guest1/obs/host/mobile", wait_until="domcontentloaded")
            page.wait_for_selector("#btnMobileHostCamToggle")

            # 수동 제어 가능한 fetch 큐 + 가짜 스트림 설정
            page.evaluate(
                """() => {
                    window.__camQueue = [];
                    const origFetch = window.fetch.bind(window);
                    window.fetch = function(input, init) {
                        const url = typeof input === 'string' ? input : (input && input.url) || '';
                        if (url.includes('/api/camera/frame')) {
                            return new Promise((resolve, reject) => {
                                window.__camQueue.push({
                                    url,
                                    resolveStatus: (status) => resolve(
                                        new Response(JSON.stringify({ status: status === 200 ? 'ok' : 'error' }), {
                                            status,
                                            headers: { 'Content-Type': 'application/json' },
                                        })
                                    ),
                                    reject,
                                });
                            });
                        }
                        return origFetch(input, init);
                    };

                    const c = document.createElement('canvas');
                    c.width = 180;
                    c.height = 320;
                    const ctx = c.getContext('2d');
                    const draw = () => {
                        ctx.fillStyle = '#0f172a';
                        ctx.fillRect(0, 0, 180, 320);
                    };
                    draw();
                    window.__fakeCamInterval = setInterval(draw, 80);
                    const fakeStream = c.captureStream(15);
                    if (!navigator.mediaDevices) {
                        Object.defineProperty(navigator, 'mediaDevices', { configurable: true, value: {} });
                    }
                    Object.defineProperty(navigator.mediaDevices, 'getUserMedia', {
                        configurable: true,
                        value: async () => fakeStream,
                    });
                }"""
            )

            def resolve_next_upload(status: int):
                page.wait_for_function("() => window.__camQueue.length > 0", timeout=5000)
                page.evaluate("(st) => { const item = window.__camQueue.shift(); item.resolveStatus(st); }", status)
                page.wait_for_timeout(40)

            def hint_state():
                return page.evaluate(
                    """() => {
                        const el = document.getElementById('mobileHostCamHint');
                        const txt = document.getElementById('mobileHostCamHintText');
                        return {
                            visible: !!(el && el.classList.contains('is-visible')),
                            text: txt ? txt.textContent.trim() : (el ? el.textContent.trim() : ''),
                        };
                    }"""
                )

            # 카메라 시작
            page.click("#btnMobileHostCamToggle")

            # 1) 단발 401 -> 힌트 미표시, 후속 200 -> 카운터 초기화
            resolve_next_upload(401)
            assert hint_state()["visible"] is False
            resolve_next_upload(200)
            assert hint_state()["visible"] is False

            # 다시 단발 401만 발생해도 누적되지 않아야 함 (총 1회이므로 미표시)
            resolve_next_upload(401)
            assert hint_state()["visible"] is False

            # 2) 연속 두 번째 401 -> #mobileHostCamHint 안내 표시
            resolve_next_upload(401)
            st_401 = hint_state()
            assert st_401["visible"] is True
            assert "401" in st_401["text"]

            # 3) 복구 200 -> #mobileHostCamHint 자동 해제
            resolve_next_upload(200)
            st_rec = hint_state()
            assert st_rec["visible"] is False
            assert st_rec["text"] == ""

            # 4) 단발 403 -> 미표시, 연속 두 번째 403 -> 안내 표시, 복구 200 -> 해제
            resolve_next_upload(403)
            assert hint_state()["visible"] is False
            resolve_next_upload(403)
            st_403 = hint_state()
            assert st_403["visible"] is True
            assert "403" in st_403["text"]
            resolve_next_upload(200)
            assert hint_state()["visible"] is False

            # 5) Stale in-flight 응답(reqSeq !== cameraRequestSeq) 무효화 검증:
            # 5-a) 세션 1에서 1회 401 후 다음 요청이 in-flight일 때 Stop -> Restart 후 stale 401 도착
            resolve_next_upload(401)
            page.wait_for_function("() => window.__camQueue.length > 0", timeout=5000)
            page.evaluate("() => { window.__staleReq = window.__camQueue.shift(); }")

            # Stop & Restart (cameraRequestSeq 증가 + 에러 카운터 초기화)
            page.click("#btnMobileHostCamToggle")
            page.wait_for_function("() => document.getElementById('btnMobileHostCamToggle').textContent.includes('켜기')", timeout=3000)
            page.click("#btnMobileHostCamToggle")
            page.wait_for_function("() => document.getElementById('btnMobileHostCamToggle').textContent.includes('끄기')", timeout=3000)

            # 이전 세션의 stale 401이 뒤늦게 도착해도 새 세션 에러 카운트/힌트를 오염시키면 안 됨
            page.evaluate("() => { window.__staleReq.resolveStatus(401); }")
            page.wait_for_timeout(60)
            assert hint_state()["visible"] is False

            # 새 세션에서 첫 401만 발생했을 때도 여전히 힌트 미표시 (stale 401이 합산되지 않음 증명)
            resolve_next_upload(401)
            assert hint_state()["visible"] is False

            # 5-b) 반대로 새 세션에서 연속 403으로 힌트가 켜진 상태에서 이전 세션의 stale 200이 도착해도 힌트가 꺼지면 안 됨
            resolve_next_upload(200)
            page.wait_for_function("() => window.__camQueue.length > 0", timeout=5000)
            page.evaluate("() => { window.__staleOkReq = window.__camQueue.shift(); }")

            page.click("#btnMobileHostCamToggle")
            page.wait_for_function("() => document.getElementById('btnMobileHostCamToggle').textContent.includes('켜기')", timeout=3000)
            page.click("#btnMobileHostCamToggle")
            page.wait_for_function("() => document.getElementById('btnMobileHostCamToggle').textContent.includes('끄기')", timeout=3000)

            resolve_next_upload(403)
            resolve_next_upload(403)
            assert hint_state()["visible"] is True

            page.evaluate("() => { window.__staleOkReq.resolveStatus(200); }")
            page.wait_for_timeout(60)
            assert hint_state()["visible"] is True, "이전 카메라 세션의 stale 200 응답이 현재 힌트를 지웠습니다."

            # 정리
            page.click("#btnMobileHostCamToggle")
            page.evaluate("() => { if (window.__fakeCamInterval) clearInterval(window.__fakeCamInterval); }")
            _assert_no_errors(page_errors, console_errors, bad_responses, label="auth-hint-stale-seq")
        finally:
            context.close()
            browser.close()


# ---------------------------------------------------------------------------
# 3. [M3] 모바일 호스트 마이크 PCM 48kHz 오디오 송출, 백그라운드/언로드 정리 & 음소거 토글
# ---------------------------------------------------------------------------

def _make_fake_av_init_script():
    return """() => {
        window.__gumCalls = [];
        window.__audioTracks = [];
        window.__videoTracks = [];
        window.__audioFetchCalls = [];
        window.__frameFetchCalls = [];
        window.__mockVisState = 'visible';

        Object.defineProperty(document, 'visibilityState', {
            configurable: true,
            get: () => window.__mockVisState,
        });

        const origFetch = window.fetch.bind(window);
        window.fetch = function(input, init) {
            const url = typeof input === 'string' ? input : (input && input.url) || '';
            if (url.includes('/api/camera/audio') && !url.includes('/api/camera/audio/pull')) {
                const body = init && init.body;
                const bodyLen = body && typeof body.byteLength === 'number'
                    ? body.byteLength
                    : (body && typeof body.length === 'number' ? body.length : 0);
                window.__audioFetchCalls.push({
                    url,
                    method: (init && init.method) || 'GET',
                    credentials: init && init.credentials,
                    headers: Object.assign({}, (init && init.headers) || {}),
                    bodyLen,
                    vis: document.visibilityState,
                    ts: Date.now(),
                });
            } else if (url.includes('/api/camera/frame')) {
                window.__frameFetchCalls.push({
                    url,
                    vis: document.visibilityState,
                    ts: Date.now(),
                });
            }
            return origFetch(input, init);
        };

        window.__createSyntheticAVStream = (withAudio = true) => {
            const c = document.createElement('canvas');
            c.width = 180;
            c.height = 320;
            const ctx = c.getContext('2d');
            let tick = 0;
            const draw = () => {
                tick += 1;
                ctx.fillStyle = tick % 2 === 0 ? '#0f172a' : '#1e293b';
                ctx.fillRect(0, 0, 180, 320);
                ctx.fillStyle = '#4f46e5';
                ctx.fillRect(30, 60, 120, 200);
            };
            draw();
            if (!window.__fakeCamInterval) {
                window.__fakeCamInterval = setInterval(draw, 80);
            }
            const vStream = c.captureStream(15);
            const vTrack = vStream.getVideoTracks()[0];
            if (vTrack) {
                const origVStop = vTrack.stop.bind(vTrack);
                vTrack.__stopped = false;
                vTrack.stop = function() {
                    vTrack.__stopped = true;
                    return origVStop();
                };
                window.__videoTracks.push(vTrack);
            }
            if (!withAudio) {
                return vStream;
            }
            const AC = window.AudioContext || window.webkitAudioContext;
            if (!window.__synthAudioCtx) {
                window.__synthAudioCtx = new AC({ sampleRate: 48000 });
            }
            const ac = window.__synthAudioCtx;
            if (ac.state === 'suspended') {
                ac.resume().catch(() => {});
            }
            const osc = ac.createOscillator();
            osc.frequency.value = 440;
            const gain = ac.createGain();
            gain.gain.value = 0.25;
            const dest = ac.createMediaStreamDestination();
            osc.connect(gain);
            gain.connect(dest);
            osc.start();
            const aTrack = dest.stream.getAudioTracks()[0];
            const origAStop = aTrack.stop.bind(aTrack);
            aTrack.__stopped = false;
            aTrack.stop = function() {
                aTrack.__stopped = true;
                try { osc.stop(); } catch (e) {}
                return origAStop();
            };
            window.__audioTracks.push(aTrack);
            const combined = new MediaStream();
            if (vTrack) combined.addTrack(vTrack);
            combined.addTrack(aTrack);
            return combined;
        };

        window.__createSyntheticAudioOnlyStream = () => {
            const AC = window.AudioContext || window.webkitAudioContext;
            if (!window.__synthAudioCtx) {
                window.__synthAudioCtx = new AC({ sampleRate: 48000 });
            }
            const ac = window.__synthAudioCtx;
            if (ac.state === 'suspended') {
                ac.resume().catch(() => {});
            }
            const osc = ac.createOscillator();
            osc.frequency.value = 440;
            const gain = ac.createGain();
            gain.gain.value = 0.25;
            const dest = ac.createMediaStreamDestination();
            osc.connect(gain);
            gain.connect(dest);
            osc.start();
            const aTrack = dest.stream.getAudioTracks()[0];
            const origAStop = aTrack.stop.bind(aTrack);
            aTrack.__stopped = false;
            aTrack.stop = function() {
                aTrack.__stopped = true;
                try { osc.stop(); } catch (e) {}
                return origAStop();
            };
            window.__audioTracks.push(aTrack);
            const aOnly = new MediaStream();
            aOnly.addTrack(aTrack);
            return aOnly;
        };

        if (!navigator.mediaDevices) {
            Object.defineProperty(navigator, 'mediaDevices', { configurable: true, value: {} });
        }
    }"""


def test_mobile_host_audio_constraints_and_mic_denied_fallback(live_server_url):
    """[M3] /host/mobile 카메라 ON 시 echoCancellation/noiseSuppression 포함 오디오 요청,
    마이크 권한 거부(NotAllowedError) 시 audio:false 영상 전용 폴백, 기존 무오디오 canvas.captureStream 회귀 방지 검증."""
    _create_approved_tenant("guest1", "guest1_owner", tenant_provisioning.PROJECT_ROOT)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 390, "height": 844})
        page = context.new_page()
        page_errors, console_errors, bad_responses = _attach_error_collectors(page)
        dialogs = []
        page.on("dialog", lambda d: (dialogs.append(d.message), d.dismiss()))

        try:
            _login_studio_playwright(page, live_server_url, username="guest1_owner", password="SellerPassword123!")
            page.goto(f"{live_server_url}/guest1/obs/host/mobile", wait_until="domcontentloaded")
            page.wait_for_selector("#btnMobileHostCamToggle")
            page.wait_for_selector("#btnMobileHostMicToggle")

            # 1) audio !== false 요청은 모두 NotAllowedError 거부 -> audio: false 영상 전용 폴백
            page.evaluate(_make_fake_av_init_script())
            page.evaluate(
                """() => {
                    Object.defineProperty(navigator.mediaDevices, 'getUserMedia', {
                        configurable: true,
                        value: async (constraints) => {
                            window.__gumCalls.push(constraints);
                            if (constraints && constraints.audio) {
                                throw new DOMException('Microphone permission denied', 'NotAllowedError');
                            }
                            return window.__createSyntheticAVStream(false);
                        }
                    });
                }"""
            )

            with page.expect_response(
                lambda r: "/guest1/obs/api/camera/frame" in r.url and r.request.method == "POST" and r.status == 200,
                timeout=6000,
            ):
                page.click("#btnMobileHostCamToggle")

            page.wait_for_function(
                """() => {
                    const v = document.getElementById('mobileHostCameraVideo');
                    const micBtn = document.getElementById('btnMobileHostMicToggle');
                    return v && v.srcObject && micBtn && micBtn.textContent.includes('마이크 없음');
                }""",
                timeout=5000,
            )

            gum_calls = page.evaluate("() => window.__gumCalls")
            audio_attempts = [c for c in gum_calls if c and c.get("audio")]
            fallback_attempts = [c for c in gum_calls if c and c.get("audio") is False]
            assert len(audio_attempts) >= 1, f"오디오 활성 getUserMedia 시도가 없음: {gum_calls}"
            first_audio = audio_attempts[0]["audio"]
            assert isinstance(first_audio, dict), f"첫 오디오 제약이 옵션 객체가 아님: {first_audio}"
            # Q4 원격 보이스 프로파일 일원화: 기본 32-bit Float DSP 체인용으로 AEC/NS/AGC 기본 OFF
            assert first_audio.get("echoCancellation") is False
            assert first_audio.get("noiseSuppression") is False
            assert first_audio.get("autoGainControl") is False
            assert len(fallback_attempts) >= 1, f"마이크 거부 시 audio:false 폴백 미발생: {gum_calls}"

            # 비차단 힌트 표시 + alert() 미발생 + 영상은 활성 + 오디오 업로드 0건
            mic_btn_state = page.evaluate(
                """() => {
                    const btn = document.getElementById('btnMobileHostMicToggle');
                    const hint = document.getElementById('mobileHostCamHint');
                    return {
                        text: btn ? btn.textContent.trim() : '',
                        ariaPressed: btn ? btn.getAttribute('aria-pressed') : '',
                        hintVisible: !!(hint && hint.classList.contains('is-visible')),
                        audioFetchCount: window.__audioFetchCalls.length,
                    };
                }"""
            )
            assert "마이크 없음" in mic_btn_state["text"]
            assert mic_btn_state["ariaPressed"] == "false"
            assert mic_btn_state["hintVisible"] is True
            assert mic_btn_state["audioFetchCount"] == 0
            assert dialogs == [], f"마이크 거부 시 alert() 발생: {dialogs}"

            # 카메라 OFF -> 힌트 정리 확인
            page.click("#btnMobileHostCamToggle")
            page.wait_for_function("() => !document.getElementById('mobileHostCameraVideo').srcObject", timeout=3000)

            # 2) 기존 회귀 가드: getUserMedia가 오류 없이 오디오 트랙 0개 스트림(canvas.captureStream)을 반환하면 #mobileHostCamHint 미표시
            page.evaluate(
                """() => {
                    window.__gumCalls = [];
                    Object.defineProperty(navigator.mediaDevices, 'getUserMedia', {
                        configurable: true,
                        value: async (constraints) => {
                            window.__gumCalls.push(constraints);
                            return window.__createSyntheticAVStream(false);
                        }
                    });
                }"""
            )
            page.click("#btnMobileHostCamToggle")
            page.wait_for_function("() => !!document.getElementById('mobileHostCameraVideo').srcObject", timeout=4000)
            page.wait_for_timeout(150)
            hint_after_canvas = page.evaluate(
                "() => document.getElementById('mobileHostCamHint').classList.contains('is-visible')"
            )
            assert hint_after_canvas is False, "무오디오 canvas.captureStream 모의 스트림에서 #mobileHostCamHint가 노출되면 안 됩니다."

            page.click("#btnMobileHostCamToggle")
            page.evaluate("() => { if (window.__fakeCamInterval) clearInterval(window.__fakeCamInterval); }")
            _assert_no_errors(page_errors, console_errors, bad_responses, label="audio-constraints-fallback")
        finally:
            context.close()
            browser.close()


def test_mobile_host_pcm_audio_streaming_background_and_cleanup(live_server_url):
    """[M3] 48kHz PCM 캡처 및 /guest1/obs/api/camera/audio?sr=48000&src=mobile_host&cam=1&seq=... 송출,
    CSRF/credentials:'same-origin', hidden 탭 송출 지속, 카메라 OFF 및 pagehide/beforeunload 정리 검증."""
    _create_approved_tenant("guest1", "guest1_owner", tenant_provisioning.PROJECT_ROOT)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 375, "height": 667})
        page = context.new_page()
        page_errors, console_errors, bad_responses = _attach_error_collectors(page)

        http_audio_requests = []

        def _on_request(req):
            if "/api/camera/audio" in req.url and "/pull" not in req.url and req.method == "POST":
                http_audio_requests.append({
                    "url": req.url,
                    "headers": dict(req.all_headers()),
                })

        page.on("request", _on_request)

        try:
            _login_studio_playwright(page, live_server_url, username="guest1_owner", password="SellerPassword123!")
            page.goto(f"{live_server_url}/guest1/obs/host/mobile", wait_until="domcontentloaded")
            page.wait_for_selector("#btnMobileHostCamToggle")
            page.wait_for_selector("#btnMobileHostMicToggle")

            csrf_token = page.evaluate(
                "() => window.__CSRF_TOKEN__ || (document.querySelector('meta[name=\"csrf-token\"]') || {}).content || ''"
            )
            assert csrf_token

            page.evaluate(_make_fake_av_init_script())
            page.evaluate(
                """() => {
                    Object.defineProperty(navigator.mediaDevices, 'getUserMedia', {
                        configurable: true,
                        value: async (constraints) => {
                            window.__gumCalls.push(constraints);
                            return window.__createSyntheticAVStream(constraints && constraints.audio !== false);
                        }
                    });
                }"""
            )

            # 1) 카메라 ON -> 48kHz PCM 송출 시작 및 375px 레이아웃 무넘침 확인
            with page.expect_response(
                lambda r: "/guest1/obs/api/camera/audio" in r.url and "/pull" not in r.url and r.request.method == "POST" and r.status == 200,
                timeout=8000,
            ):
                page.click("#btnMobileHostCamToggle")

            page.wait_for_function("() => window.__audioFetchCalls.length >= 2", timeout=6000)

            fab_audit = page.evaluate(
                """() => {
                    const wrap = document.getElementById('mobileHostCamFabWrap');
                    const micBtn = document.getElementById('btnMobileHostMicToggle');
                    const row = wrap ? wrap.querySelector('.mh-cam-btn-row') : null;
                    const micRect = micBtn ? micBtn.getBoundingClientRect() : null;
                    return {
                        inFabWrap: !!(wrap && micBtn && wrap.contains(micBtn)),
                        inBtnRow: !!(row && micBtn && row.contains(micBtn)),
                        ariaLabel: micBtn ? micBtn.getAttribute('aria-label') : '',
                        ariaPressed: micBtn ? micBtn.getAttribute('aria-pressed') : '',
                        text: micBtn ? micBtn.textContent.trim() : '',
                        scrollWidth: document.documentElement.scrollWidth,
                        innerWidth: window.innerWidth,
                        micRight: micRect ? micRect.right : 0,
                        micLeft: micRect ? micRect.left : 9999,
                    };
                }"""
            )
            assert fab_audit["inFabWrap"] and fab_audit["inBtnRow"], fab_audit
            assert "마이크 켜기/끄기" in fab_audit["ariaLabel"], fab_audit
            assert fab_audit["ariaPressed"] == "true", fab_audit
            assert "마이크 켜짐" in fab_audit["text"], fab_audit
            assert fab_audit["scrollWidth"] <= fab_audit["innerWidth"], fab_audit
            assert fab_audit["micLeft"] >= 0 and fab_audit["micRight"] <= fab_audit["innerWidth"] + 1, fab_audit

            audio_calls = page.evaluate("() => window.__audioFetchCalls")
            seqs = []
            for call in audio_calls:
                assert "/guest1/obs/api/camera/audio" in call["url"], call
                assert "sr=48000" in call["url"], call
                assert "src=mobile_host" in call["url"], call
                assert "cam=1" in call["url"], call
                assert "seq=" in call["url"], call
                seq_val = int(call["url"].split("seq=")[1].split("&")[0])
                seqs.append(seq_val)
                assert call["method"] == "POST"
                assert call["credentials"] == "same-origin", call
                assert call["headers"].get("X-CSRF-Token") == csrf_token, call
                assert call["headers"].get("Content-Type") == "application/octet-stream", call
                assert call["bodyLen"] > 0 and call["bodyLen"] % 2 == 0, call
            assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs), f"seq가 단조 증가하지 않음: {seqs}"

            assert len(http_audio_requests) >= 1
            for req in http_audio_requests:
                assert req["headers"].get("x-csrf-token") == csrf_token
                assert "cookie" in req["headers"], "credentials:'same-origin' 쿠키 누락"

            # 2) 백그라운드 탭(visibilityState === 'hidden')에서도 오디오 송출 지속
            hidden_base = page.evaluate("() => window.__audioFetchCalls.length")
            page.evaluate(
                """() => {
                    window.__mockVisState = 'hidden';
                    document.dispatchEvent(new Event('visibilitychange'));
                }"""
            )
            page.wait_for_function(
                "(base) => window.__audioFetchCalls.slice(base).filter(c => c.vis === 'hidden').length >= 2",
                arg=hidden_base,
                timeout=6000,
            )
            active_tracks_hidden = page.evaluate(
                "() => window.__audioTracks.filter(t => t.readyState === 'live' && !t.__stopped).length"
            )
            assert active_tracks_hidden >= 1

            # 3) 카메라 OFF 시 오디오/비디오 트랙 정지 및 /api/camera/audio 송출 중단
            page.evaluate(
                """() => {
                    window.__mockVisState = 'visible';
                    document.dispatchEvent(new Event('visibilitychange'));
                }"""
            )
            page.click("#btnMobileHostCamToggle")
            page.wait_for_function("() => !document.getElementById('mobileHostCameraVideo').srcObject", timeout=4000)
            count_at_off = page.evaluate("() => window.__audioFetchCalls.length")
            page.wait_for_timeout(450)
            count_after_off = page.evaluate("() => window.__audioFetchCalls.length")
            assert count_after_off == count_at_off, f"카메라 OFF 후 오디오 전송 지속: {count_at_off} -> {count_after_off}"
            unstopped_after_off = page.evaluate(
                "() => window.__audioTracks.concat(window.__videoTracks).filter(t => !t.__stopped && t.readyState === 'live').length"
            )
            assert unstopped_after_off == 0, "카메라 OFF 후 미정지 트랙 잔존"

            # 4) pagehide 정리 검증
            page.click("#btnMobileHostCamToggle")
            page.wait_for_function("(prev) => window.__audioFetchCalls.length > prev", arg=count_after_off, timeout=6000)
            page.evaluate("() => { window.dispatchEvent(new Event('pagehide')); }")
            count_at_pagehide = page.evaluate("() => window.__audioFetchCalls.length")
            page.wait_for_timeout(400)
            assert page.evaluate("() => window.__audioFetchCalls.length") == count_at_pagehide
            assert page.evaluate(
                "() => window.__audioTracks.concat(window.__videoTracks).filter(t => !t.__stopped && t.readyState === 'live').length"
            ) == 0

            # 5) 새 페이지 로드 후 beforeunload 정리 검증
            page.goto(f"{live_server_url}/guest1/obs/host/mobile", wait_until="domcontentloaded")
            page.wait_for_selector("#btnMobileHostCamToggle")
            page.evaluate(_make_fake_av_init_script())
            page.evaluate(
                """() => {
                    Object.defineProperty(navigator.mediaDevices, 'getUserMedia', {
                        configurable: true,
                        value: async (constraints) => window.__createSyntheticAVStream(constraints && constraints.audio !== false)
                    });
                }"""
            )
            page.click("#btnMobileHostCamToggle")
            page.wait_for_function("() => window.__audioFetchCalls.length >= 1", timeout=6000)
            page.evaluate("() => { window.dispatchEvent(new Event('beforeunload')); }")
            count_at_unload = page.evaluate("() => window.__audioFetchCalls.length")
            page.wait_for_timeout(400)
            assert page.evaluate("() => window.__audioFetchCalls.length") == count_at_unload
            assert page.evaluate(
                "() => window.__audioTracks.concat(window.__videoTracks).filter(t => !t.__stopped && t.readyState === 'live').length"
            ) == 0

            page.evaluate("() => { if (window.__fakeCamInterval) clearInterval(window.__fakeCamInterval); }")
            _assert_no_errors(page_errors, console_errors, bad_responses, label="pcm-audio-stream-cleanup")
        finally:
            context.close()
            browser.close()


def test_mobile_host_mic_toggle_mute_unmute_and_race_guard(live_server_url):
    """[M3] #btnMobileHostMicToggle 음소거 시 오디오 트랙 및 /api/camera/audio 송출 중단(비디오 유지),
    음소거 해제 시 오디오 트랙 및 송출 재개(비디오 유지), 비동기 경합 시 트랙 누수 0건 검증."""
    _create_approved_tenant("guest1", "guest1_owner", tenant_provisioning.PROJECT_ROOT)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 390, "height": 844})
        page = context.new_page()
        page_errors, console_errors, bad_responses = _attach_error_collectors(page)

        try:
            _login_studio_playwright(page, live_server_url, username="guest1_owner", password="SellerPassword123!")
            page.goto(f"{live_server_url}/guest1/obs/host/mobile", wait_until="domcontentloaded")
            page.wait_for_selector("#btnMobileHostMicToggle")

            page.evaluate(_make_fake_av_init_script())
            page.evaluate(
                """() => {
                    window.__deferAudioOnlyGUM = false;
                    window.__pendingAudioGUM = [];
                    Object.defineProperty(navigator.mediaDevices, 'getUserMedia', {
                        configurable: true,
                        value: (constraints) => {
                            window.__gumCalls.push(constraints);
                            if (constraints && !constraints.video && constraints.audio && window.__deferAudioOnlyGUM) {
                                return new Promise((resolve, reject) => {
                                    window.__pendingAudioGUM.push({
                                        resolve: () => resolve(window.__createSyntheticAudioOnlyStream()),
                                        reject,
                                    });
                                });
                            }
                            if (constraints && !constraints.video && constraints.audio) {
                                return Promise.resolve(window.__createSyntheticAudioOnlyStream());
                            }
                            return Promise.resolve(window.__createSyntheticAVStream(constraints && constraints.audio !== false));
                        }
                    });
                }"""
            )

            # 1) 카메라 + 마이크 켜기
            page.click("#btnMobileHostCamToggle")
            page.wait_for_function(
                "() => window.__audioFetchCalls.length >= 2 && window.__frameFetchCalls.length >= 2",
                timeout=8000,
            )

            pre_mute_max_seq = page.evaluate(
                """() => {
                    const last = window.__audioFetchCalls[window.__audioFetchCalls.length - 1];
                    return parseInt(last.url.split('seq=')[1].split('&')[0], 10);
                }"""
            )

            # 2) 음소거 클릭 -> 오디오 트랙 정지 & /api/camera/audio 중단, 비디오는 지속
            page.click("#btnMobileHostMicToggle")
            page.wait_for_function(
                """() => {
                    const btn = document.getElementById('btnMobileHostMicToggle');
                    const v = document.getElementById('mobileHostCameraVideo');
                    const audioTracks = v && v.srcObject ? v.srcObject.getAudioTracks() : [];
                    return btn && btn.textContent.includes('마이크 꺼짐')
                        && btn.getAttribute('aria-pressed') === 'false'
                        && audioTracks.length === 0;
                }""",
                timeout=4000,
            )

            mute_snapshot = page.evaluate(
                """() => ({
                    audioCount: window.__audioFetchCalls.length,
                    frameCount: window.__frameFetchCalls.length,
                    liveAudioTracks: window.__audioTracks.filter(t => !t.__stopped && t.readyState === 'live').length,
                    liveVideoTracks: window.__videoTracks.filter(t => !t.__stopped && t.readyState === 'live').length,
                    hasMutedClass: document.getElementById('btnMobileHostMicToggle').classList.contains('is-muted'),
                })"""
            )
            assert mute_snapshot["liveAudioTracks"] == 0, mute_snapshot
            assert mute_snapshot["liveVideoTracks"] == 1, mute_snapshot
            assert mute_snapshot["hasMutedClass"] is True, mute_snapshot

            page.wait_for_timeout(500)
            during_mute = page.evaluate(
                "() => ({ audioCount: window.__audioFetchCalls.length, frameCount: window.__frameFetchCalls.length })"
            )
            assert during_mute["audioCount"] == mute_snapshot["audioCount"], (
                f"음소거 중 /api/camera/audio 송출이 발생함: {mute_snapshot} -> {during_mute}"
            )
            assert during_mute["frameCount"] > mute_snapshot["frameCount"], "음소거 중 비디오 프레임 업로드가 중단됨"

            # 3) 음소거 해제 -> 오디오 전용 getUserMedia 요청, 비디오 트랙 교체 없이 오디오 송출 재개
            video_tracks_before_unmute = page.evaluate("() => window.__videoTracks.length")
            page.click("#btnMobileHostMicToggle")
            page.wait_for_function(
                """(prevAudioCount) => {
                    const btn = document.getElementById('btnMobileHostMicToggle');
                    const v = document.getElementById('mobileHostCameraVideo');
                    const audioTracks = v && v.srcObject ? v.srcObject.getAudioTracks() : [];
                    return btn && btn.textContent.includes('마이크 켜짐')
                        && btn.getAttribute('aria-pressed') === 'true'
                        && audioTracks.length === 1
                        && window.__audioFetchCalls.length > prevAudioCount;
                }""",
                arg=during_mute["audioCount"],
                timeout=8000,
            )

            unmute_info = page.evaluate(
                """(prevCount) => {
                    const lastCall = window.__audioFetchCalls[window.__audioFetchCalls.length - 1];
                    const seq = parseInt(lastCall.url.split('seq=')[1].split('&')[0], 10);
                    return {
                        videoTracksTotal: window.__videoTracks.length,
                        lastGum: window.__gumCalls[window.__gumCalls.length - 1],
                        resumedSeq: seq,
                        newCalls: window.__audioFetchCalls.length - prevCount,
                    };
                }""",
                during_mute["audioCount"],
            )
            assert unmute_info["videoTracksTotal"] == video_tracks_before_unmute, "음소거 해제 시 비디오가 불필요하게 재초기화됨"
            assert unmute_info["lastGum"].get("video") is False and bool(unmute_info["lastGum"].get("audio"))
            assert unmute_info["resumedSeq"] > pre_mute_max_seq
            assert unmute_info["newCalls"] >= 1

            # 4) 비동기 경합 가드: 음소거 -> 지연된 음소거 해제 클릭 -> 즉시 재음소거 -> 지연 resolve 시 트랙 즉시 stop()
            page.click("#btnMobileHostMicToggle")
            page.wait_for_function("() => document.getElementById('btnMobileHostMicToggle').textContent.includes('마이크 꺼짐')", timeout=3000)
            page.evaluate("() => { window.__deferAudioOnlyGUM = true; }")
            page.click("#btnMobileHostMicToggle")
            page.wait_for_function("() => window.__pendingAudioGUM.length === 1", timeout=3000)
            page.click("#btnMobileHostMicToggle")
            page.evaluate("() => { window.__pendingAudioGUM[0].resolve(); }")
            page.wait_for_timeout(150)

            race_state = page.evaluate(
                """() => ({
                    btnText: document.getElementById('btnMobileHostMicToggle').textContent.trim(),
                    liveAudioTracks: window.__audioTracks.filter(t => !t.__stopped && t.readyState === 'live').length,
                })"""
            )
            assert "마이크 꺼짐" in race_state["btnText"]
            assert race_state["liveAudioTracks"] == 0, f"경합 중 지연 resolve된 오디오 트랙 누수: {race_state}"

            page.click("#btnMobileHostCamToggle")
            page.evaluate("() => { if (window.__fakeCamInterval) clearInterval(window.__fakeCamInterval); }")
            _assert_no_errors(page_errors, console_errors, bad_responses, label="mic-toggle-mute-unmute")
        finally:
            context.close()
            browser.close()


def test_mobile_host_unmute_while_camera_getusermedia_pending_race_regression(live_server_url):
    """[회귀 Race 2A] 음소거 상태에서 카메라 ON 클릭 후 초기 getUserMedia 대기 중에 음소거를 해제하면,
    카메라 resolve 이후 오디오 트랙이 정상 연결되고 /api/camera/audio 송출이 시작되어야 함."""
    _create_approved_tenant("guest1", "guest1_owner", tenant_provisioning.PROJECT_ROOT)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 390, "height": 844})
        page = context.new_page()
        page_errors, console_errors, bad_responses = _attach_error_collectors(page)

        try:
            _login_studio_playwright(page, live_server_url, username="guest1_owner", password="SellerPassword123!")
            page.goto(f"{live_server_url}/guest1/obs/host/mobile", wait_until="domcontentloaded")
            page.wait_for_selector("#btnMobileHostMicToggle")
            page.wait_for_selector("#btnMobileHostCamToggle")

            page.evaluate(_make_fake_av_init_script())
            page.evaluate(
                """() => {
                    window.__pendingCamGUM = [];
                    Object.defineProperty(navigator.mediaDevices, 'getUserMedia', {
                        configurable: true,
                        value: (constraints) => {
                            window.__gumCalls.push(constraints);
                            if (constraints && !constraints.video && constraints.audio) {
                                return Promise.resolve(window.__createSyntheticAudioOnlyStream());
                            }
                            return new Promise((resolve, reject) => {
                                window.__pendingCamGUM.push({
                                    constraints,
                                    resolve: () => resolve(
                                        window.__createSyntheticAVStream(constraints && constraints.audio !== false)
                                    ),
                                    reject,
                                });
                            });
                        }
                    });
                }"""
            )

            # 1) 카메라 OFF 상태에서 먼저 음소거
            page.click("#btnMobileHostMicToggle")
            page.wait_for_function(
                "() => document.getElementById('btnMobileHostMicToggle').textContent.includes('마이크 꺼짐')",
                timeout=3000,
            )

            # 2) 카메라 ON 클릭 -> 초기 getUserMedia({ audio: false }) 대기 상태 진입
            page.click("#btnMobileHostCamToggle")
            page.wait_for_function("() => window.__pendingCamGUM.length === 1", timeout=3000)

            # 3) 초기 getUserMedia가 아직 pending일 때 음소거 해제 클릭
            page.click("#btnMobileHostMicToggle")

            # 4) 대기 중이던 초기 getUserMedia resolve -> 오디오 트랙 자동 연결 및 /api/camera/audio 송출 시작 확인
            page.evaluate("() => { window.__pendingCamGUM[0].resolve(); }")
            page.wait_for_function(
                """() => {
                    const btn = document.getElementById('btnMobileHostMicToggle');
                    const v = document.getElementById('mobileHostCameraVideo');
                    const audioTracks = v && v.srcObject ? v.srcObject.getAudioTracks() : [];
                    return btn && btn.textContent.includes('마이크 켜짐')
                        && btn.getAttribute('aria-pressed') === 'true'
                        && audioTracks.length >= 1
                        && window.__audioFetchCalls.length >= 2;
                }""",
                timeout=8000,
            )

            race_ok = page.evaluate(
                """() => ({
                    btnText: document.getElementById('btnMobileHostMicToggle').textContent.trim(),
                    liveAudioTracks: window.__audioTracks.filter(t => !t.__stopped && t.readyState === 'live').length,
                    audioFetchCount: window.__audioFetchCalls.length,
                    firstAudioUrl: window.__audioFetchCalls[0] ? window.__audioFetchCalls[0].url : '',
                })"""
            )
            assert "마이크 켜짐" in race_ok["btnText"], race_ok
            assert race_ok["liveAudioTracks"] >= 1, race_ok
            assert race_ok["audioFetchCount"] >= 2, race_ok
            assert "src=mobile_host" in race_ok["firstAudioUrl"], race_ok

            page.click("#btnMobileHostCamToggle")
            page.wait_for_function("() => !document.getElementById('mobileHostCameraVideo').srcObject", timeout=3000)
            page.evaluate("() => { if (window.__fakeCamInterval) clearInterval(window.__fakeCamInterval); }")
            _assert_no_errors(page_errors, console_errors, bad_responses, label="race-2a-unmute-pending-gum")
        finally:
            context.close()
            browser.close()





