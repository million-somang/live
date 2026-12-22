# -*- coding: utf-8 -*-
"""
Gate 2 도전자 회귀 테스트 (웹방송관제탑 · OBS 스튜디오 단일 통합 UI/UX)
- 실제 서버(임시 격리 DB + port=0 동적 바인딩)와 Playwright Chromium 브라우저로
  경계 뷰포트, 헤더/드롭다운 잘림, 초보자 안내 바 압착, 404 콘솔 오류,
  리사이저/모바일 전환 및 채팅-주문-재고-새방송 교차 동기화를 검증합니다.
"""

import logging
import os
import shutil
import sys
import tempfile
import threading

import pytest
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
import tenant_provisioning
import tenant_runtime


@pytest.fixture
def challenger_server_url(monkeypatch):
    """5000번 포트 충돌 없이 격리된 임시 DB 및 동적 포트(port=0)로 테스트 서버를 기동합니다."""
    tmp_dir = tempfile.mkdtemp(prefix="challenger_reg_")
    obs_db_path = os.path.join(tmp_dir, "live_commerce.db")
    mall_db_path = os.path.join(tmp_dir, "shopping_mall.db")

    monkeypatch.setattr(database, "DB_PATH", obs_db_path)
    database.init_db(reset=True, db_path=obs_db_path)
    database.ensure_default_studio_admin()

    admin_res = database.create_studio_user_by_admin(
        username="challenger_reg_admin",
        email="challenger_reg_admin@example.com",
        password="AdminPassword123!",
        display_name="도전자회귀관리자",
        role="ADMIN",
        status="APPROVED",
    )
    assert admin_res.get("ok"), admin_res

    database.add_product(
        {
            "num": 1,
            "name": "도전자 테스트 코튼 티셔츠",
            "price": 29000,
            "consumer_price": 39000,
            "options": [
                {"color": "블랙", "size": "M", "stock": 15},
                {"color": "화이트", "size": "L", "stock": 10},
            ],
            "specs": "면 100% / 도전자 회귀 테스트용",
        }
    )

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


def _login_and_open(page, base_url: str, route: str = "/live-studio"):
    security_core.rate_limiter._hits.clear()
    page.goto(f"{base_url}/auth/login", wait_until="domcontentloaded")
    page.fill('input[name="login_id"], #login_id', "challenger_reg_admin")
    page.fill('input[name="password"], #password', "AdminPassword123!")
    with page.expect_navigation(wait_until="domcontentloaded"):
        page.click('button[type="submit"]')
    page.goto(f"{base_url}{route}", wait_until="domcontentloaded")
    page.wait_for_selector("#unifiedWorkspace")
    page.wait_for_timeout(350)


@pytest.mark.parametrize("viewport", [(1280, 720), (1280, 800)])
def test_pc_1280_header_no_overlap_and_no_right_clip(challenger_server_url, viewport):
    """[회귀] 1280px PC 뷰포트에서 상단 헤더 버튼 간 겹침 및 우측 [⋮ 관리·내보내기] 잘림이 없어야 합니다."""
    width, height = viewport
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": width, "height": height})
        page = context.new_page()
        try:
            _login_and_open(page, challenger_server_url, "/live-studio")
            # 로컬 에이전트 상태 배지가 JS로 갱신된 상태를 포함해 헤더 경계 확인
            header_check = page.evaluate(
                """() => {
                    const iw = window.innerWidth;
                    const items = Array.from(
                        document.querySelectorAll('#unifiedHeader .header-left > *, #unifiedHeader .header-actions > *')
                    ).filter(el => getComputedStyle(el).display !== 'none').map(el => {
                        const r = el.getBoundingClientRect();
                        return {
                            id: el.id || el.className,
                            left: r.left,
                            right: r.right,
                            top: r.top,
                            bottom: r.bottom,
                        };
                    });
                    const overlaps = [];
                    for (let i = 0; i < items.length - 1; i++) {
                        const a = items[i];
                        const b = items[i + 1];
                        // 같은 줄에 있으면서 가로 겹침이 있는지 확인
                        if (Math.min(a.bottom, b.bottom) > Math.max(a.top, b.top) && a.right > b.left + 1) {
                            overlaps.push({ a, b, overlapPx: Math.round(a.right - b.left) });
                        }
                    }
                    const clippedRight = items.filter(it => it.right > iw + 1);
                    return { iw, overlaps, clippedRight };
                }"""
            )
            assert header_check["overlaps"] == [], (
                f"{width}x{height} 상단 헤더 요소 겹침 발생: {header_check['overlaps']}"
            )
            assert header_check["clippedRight"] == [], (
                f"{width}x{height} 상단 헤더 우측 뷰포트 밖 잘림 발생: {header_check['clippedRight']}"
            )
        finally:
            context.close()
            browser.close()


@pytest.mark.parametrize("viewport", [(768, 1024), (390, 844), (375, 667)])
def test_mobile_and_tablet_more_dropdown_inside_viewport_and_clickable(challenger_server_url, viewport):
    """[회귀] 모바일/태블릿 뷰포트에서 [⋮ 관리·내보내기] 팝오버가 좌/우 뷰포트 밖으로 잘리지 않고 클릭 가능해야 합니다."""
    width, height = viewport
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": width, "height": height})
        page = context.new_page()
        try:
            _login_and_open(page, challenger_server_url, "/live-studio")
            page.click("#btnHeaderMoreMenu")
            page.wait_for_timeout(150)

            pop_info = page.evaluate(
                """() => {
                    const pop = document.getElementById('headerMoreMenuPopover');
                    const r = pop.getBoundingClientRect();
                    const btn = document.getElementById('soundToggleBtn');
                    const br = btn.getBoundingClientRect();
                    const hit = document.elementFromPoint(br.left + br.width / 2, br.top + br.height / 2);
                    return {
                        open: pop.classList.contains('open'),
                        left: r.left,
                        right: r.right,
                        iw: window.innerWidth,
                        soundHit: !!(hit && (hit === btn || btn.contains(hit)))
                    };
                }"""
            )
            assert pop_info["open"] is True
            assert pop_info["left"] >= 0 and pop_info["right"] <= pop_info["iw"] + 1, (
                f"{width}x{height} 드롭다운 팝오버 뷰포트 이탈(잘림): {pop_info}"
            )
            assert pop_info["soundHit"] is True, (
                f"{width}x{height} 드롭다운 메뉴 항목(#soundToggleBtn) 클릭 불가(뷰포트 밖): {pop_info}"
            )
        finally:
            context.close()
            browser.close()


@pytest.mark.parametrize("viewport", [(375, 667), (390, 844)])
def test_mobile_beginner_guide_bar_not_crushed_vertical_column(challenger_server_url, viewport):
    """[회귀] 모바일 뷰포트에서 초보자 안내 바(.beginner-guide-steps)가 좁은 세로 기둥으로 압착되어 화면을 가리지 않아야 합니다."""
    width, height = viewport
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": width, "height": height})
        page = context.new_page()
        try:
            _login_and_open(page, challenger_server_url, "/live-studio")
            guide_box = page.evaluate(
                """() => {
                    const bar = document.getElementById('beginnerGuideBar').getBoundingClientRect();
                    const steps = document.querySelector('#beginnerGuideBar .beginner-guide-steps').getBoundingClientRect();
                    return {
                        barW: bar.width,
                        barH: bar.height,
                        stepsW: steps.width,
                        stepsH: steps.height
                    };
                }"""
            )
            assert guide_box["stepsW"] >= width - 40, (
                f"{width}x{height} 초보자 안내 단계 폭이 너무 좁아 압착됨(stepsW={guide_box['stepsW']}): {guide_box}"
            )
            assert guide_box["barH"] <= 260, (
                f"{width}x{height} 초보자 안내 바가 과도한 세로 높이를 차지함(barH={guide_box['barH']}): {guide_box}"
            )
        finally:
            context.close()
            browser.close()


@pytest.mark.parametrize("route", ["/live-studio", "/broadcast", "/overlay/studio"])
def test_unified_studio_no_console_404_or_page_errors(challenger_server_url, route):
    """[회귀] 통합 스튜디오 모든 진입 경로에서 404 리소스 콘솔 에러 및 pageerror가 0건이어야 합니다."""
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        page = context.new_page()

        page_errors = []
        console_errors = []
        http_failures = []

        page.on("pageerror", lambda err: page_errors.append(str(err)))

        def on_console(msg):
            if msg.type == "error":
                txt = msg.text or ""
                if "127.0.0.1:5000" in txt or "ERR_CONNECTION_REFUSED" in txt or "fonts.googleapis" in txt:
                    return
                console_errors.append(txt)

        def on_response(resp):
            url = resp.url or ""
            if url.startswith("http://127.0.0.1:") and ":5000/" not in url:
                if resp.status >= 400 and "/favicon.ico" not in url:
                    http_failures.append(f"{resp.status} {url}")

        page.on("console", on_console)
        page.on("response", on_response)
        try:
            _login_and_open(page, challenger_server_url, route)
            assert page_errors == [], f"{route} pageerror 발생: {page_errors}"
            assert http_failures == [], f"{route} HTTP 4xx/5xx 리소스 오류: {http_failures}"
            assert console_errors == [], f"{route} console.error 발생: {console_errors}"
        finally:
            context.close()
            browser.close()


def test_dynamic_resize_drag_dblclick_and_cross_sync_order_stock_reset(challenger_server_url):
    """[회귀] 동적 리사이즈(드래그→더블클릭→모바일→PC 복귀) 및 채팅 주문 확정→재고 연동·새 방송 초기화 회귀 검증."""
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        page = context.new_page()
        try:
            _login_and_open(page, challenger_server_url, "/live-studio")

            # 1. 리사이저 드래그 및 더블클릭 50:50 복원
            rbox = page.locator("#workspaceResizer").bounding_box()
            assert rbox
            cx = rbox["x"] + rbox["width"] / 2
            cy = rbox["y"] + rbox["height"] / 2
            page.mouse.move(cx, cy)
            page.mouse.down()
            page.mouse.move(cx - 160, cy, steps=4)
            page.mouse.up()
            page.wait_for_timeout(120)

            rbox2 = page.locator("#workspaceResizer").bounding_box()
            page.mouse.dblclick(rbox2["x"] + rbox2["width"] / 2, rbox2["y"] + rbox2["height"] / 2)
            page.wait_for_timeout(120)

            # 드래그 후 바로 모바일(390x844) 축소 시 인라인 gridTemplateColumns 잔존 금지
            rbox3 = page.locator("#workspaceResizer").bounding_box()
            page.mouse.move(rbox3["x"] + rbox3["width"] / 2, rbox3["y"] + rbox3["height"] / 2)
            page.mouse.down()
            page.mouse.move(rbox3["x"] + 150, rbox3["y"] + rbox3["height"] / 2, steps=4)
            page.mouse.up()
            page.set_viewport_size({"width": 390, "height": 844})
            page.wait_for_timeout(250)

            gtc_mobile = page.evaluate("() => document.getElementById('unifiedWorkspace').style.gridTemplateColumns")
            assert gtc_mobile == "", f"모바일 축소 시 인라인 gridTemplateColumns 잔존: {gtc_mobile}"

            page.click("#btnMobilePaneObs")
            page.wait_for_timeout(200)
            iframe_box = page.locator("#overlayIframe").bounding_box()
            assert iframe_box and iframe_box["width"] > 100 and iframe_box["height"] > 50, (
                f"모바일 OBS 탭 전환 직후 #overlayIframe 크기 비정상: {iframe_box}"
            )

            # 다시 PC 1440x900 복귀
            page.set_viewport_size({"width": 1440, "height": 900})
            page.wait_for_timeout(250)

            # 2. 상품 선택 후 채팅 주문 확정 -> 우측 재고 UI 즉시 갱신 연동 확인
            page.evaluate("() => window.switchTab('tab-widgets')")
            page.wait_for_selector("#productSelect option[value='1']", state="attached")
            page.select_option("#productSelect", "1")
            page.wait_for_timeout(150)
            before_stock = page.locator("#stockCardTotalTag").inner_text()
            page.evaluate("() => window.closeStudioControlModal()")
            page.wait_for_selector("#studioControlModal", state="hidden")

            page.click("#btnToggleComposerOptions")
            page.select_option("#liveChatRoleSelect", "VIEWER")
            page.fill("#liveChatSenderInput", "회귀테스트고객")
            page.fill("#liveChatMessageInput", "1번 블랙 M 2개 주문합니다")
            page.click("#btnSendLiveChat")
            page.wait_for_timeout(600)

            confirm_btn = page.locator("#chatStreamList [onclick*='confirmOrderFromChat']")
            assert confirm_btn.count() >= 1, "주문 채팅에 확정 버튼이 렌더링되지 않음"
            confirm_btn.first.click()
            page.wait_for_timeout(600)

            page.evaluate("() => window.switchTab('tab-widgets')")
            page.wait_for_selector("#studioControlModal", state="visible")
            after_stock = page.locator("#stockCardTotalTag").inner_text()
            assert before_stock != after_stock and "23개" in after_stock, (
                f"주문 확정 후 우측 상품 재고 UI 갱신 누락: before={before_stock}, after={after_stock}"
            )
            page.evaluate("() => window.closeStudioControlModal()")
            page.wait_for_selector("#studioControlModal", state="hidden")

            # 3. 새 방송 시작 -> 좌측 채팅/PD 지시 초기화 확인
            page.click('[data-bc-tab-btn="directing"]')
            page.fill("#pdCueInput", "회귀 테스트 지시")
            page.click("#btnSendPDCue")
            page.wait_for_timeout(300)
            assert page.locator("#activeCueRow").is_visible()

            page.click("#btnStartNewBroadcast")
            page.wait_for_selector("#newBroadcastModal")
            page.locator("#newBroadcastModal button[onclick*='confirmNewBroadcast'], #newBroadcastModal button:has-text('새 방송 시작')").last.click()
            page.wait_for_timeout(700)

            assert not page.locator("#activeCueRow").is_visible(), "새 방송 시작 후 PD 지시가 초기화되지 않음"
            assert "회귀테스트고객" not in page.locator("#chatStreamList").inner_text(), "새 방송 시작 후 채팅 내역이 초기화되지 않음"
        finally:
            context.close()
            browser.close()


def test_studio_control_modal_edge_cases_and_mobile_roundtrip(challenger_server_url):
    """[회귀] 레거시/잘못된 탭 폴백, 3단 ESC 격리(준비마법사+VDO.Ninja), 모바일 관제탑->모달->복귀 및 4탭 가로 넘침 0px 검증."""
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        # 1) PC(1280x800): 레거시 별칭/잘못된 ID 폴백, 연속 전환 scrollTop=0, 3단 ESC 격리
        context = browser.new_context(viewport={"width": 1280, "height": 800})
        page = context.new_page()
        page_errors = []
        console_errors = []
        page.on("pageerror", lambda err: page_errors.append(str(err)))
        page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
        try:
            _login_and_open(page, challenger_server_url, "/live-studio")

            page.click("#panelObsStudio .controls-pane .studio-tabs .tab-btn[data-studio-tab='tab-screen']")
            page.wait_for_selector("#studioControlModal", state="visible")
            for tab in ["tab-widgets", "tab-ticker", "tab-monitoring", "tab-screen"]:
                page.click(f"#studioControlModal .studio-control-modal-tabs .tab-btn[data-studio-tab='{tab}']")

            page.evaluate("() => { document.querySelector('#studioControlModal .obs-tab-scroll').scrollTop = 200; window.switchTab('tab-style'); }")
            assert page.locator("#tab-ticker.active").count() == 1
            assert page.evaluate("() => document.querySelector('#studioControlModal .obs-tab-scroll').scrollTop") == 0
            assert page.locator(".studio-tabs .tab-btn.active[data-studio-tab='tab-ticker']").count() == 2

            for bad_id in ["nonexistent-tab", ""]:
                page.evaluate("(id) => { document.querySelector('#studioControlModal .obs-tab-scroll').scrollTop = 150; window.switchTab(id); }", bad_id)
                assert page.locator("#tab-screen.active").count() == 1, f"{bad_id!r} 폴백 실패"
                assert page.evaluate("() => document.querySelector('#studioControlModal .obs-tab-scroll').scrollTop") == 0
                assert page.locator(".studio-tabs .tab-btn.active[data-studio-tab='tab-screen']").count() == 2

            # 3단 모달 적층 (#studioControlModal 19000 < #broadcastPrepWizardModal 20000 < #vdoNinjaModal 20020)
            page.evaluate("() => window.StudioAssist.openPrepWizard()")
            page.wait_for_selector("#broadcastPrepWizardModal", state="visible")
            page.evaluate("() => window.openVdoNinjaModal()")
            page.wait_for_selector("#vdoNinjaModal", state="visible")

            page.keyboard.press("Escape")
            page.wait_for_selector("#vdoNinjaModal", state="hidden")
            assert page.locator("#broadcastPrepWizardModal").is_visible()
            assert page.locator("#studioControlModal").is_visible()

            page.keyboard.press("Escape")
            page.wait_for_selector("#broadcastPrepWizardModal", state="hidden")
            assert page.locator("#studioControlModal").is_visible()
            assert page.locator(".studio-tabs .tab-btn.active").count() == 2

            page.keyboard.press("Escape")
            page.wait_for_selector("#studioControlModal", state="hidden")
            assert page.locator(".studio-tabs .tab-btn.active").count() == 0

            # 모달 내부 입력 포커스 상태에서 ESC 닫기
            page.evaluate("() => window.switchTab('tab-ticker')")
            page.focus("#tickerInput")
            page.keyboard.press("Escape")
            page.wait_for_selector("#studioControlModal", state="hidden")
            assert page.locator(".studio-tabs .tab-btn.active").count() == 0
            assert page_errors == [] and console_errors == []
        finally:
            context.close()

        # 2) 모바일(390x844): broadcast 탭 상태에서 openMonitoringTab/switchTab -> obs 자동 전환 + 복귀 시 모달 닫힘 + 4탭 가로 넘침 0px
        mctx = browser.new_context(viewport={"width": 390, "height": 844})
        mpage = mctx.new_page()
        m_page_errors = []
        m_console_errors = []
        mpage.on("pageerror", lambda err: m_page_errors.append(str(err)))
        mpage.on("console", lambda msg: m_console_errors.append(msg.text) if msg.type == "error" else None)
        try:
            _login_and_open(mpage, challenger_server_url, "/live-studio")
            assert mpage.locator("#btnMobilePaneBroadcast.active").count() == 1

            mpage.evaluate("() => window.openMonitoringTab('all')")
            mpage.wait_for_selector("#studioControlModal", state="visible")
            assert mpage.locator("#btnMobilePaneObs.active").count() == 1
            assert mpage.locator("#tab-monitoring.active").count() == 1

            mpage.evaluate("() => window.switchMobilePane('broadcast')")
            assert mpage.locator("#studioControlModal").get_attribute("aria-hidden") == "true"
            assert mpage.locator(".studio-tabs .tab-btn.active").count() == 0
            assert mpage.locator("#panelObsStudio .tab-content.active").count() == 0

            mpage.evaluate("() => window.switchTab('tab-widgets')")
            mpage.wait_for_selector("#studioControlModal", state="visible")
            assert mpage.locator("#btnMobilePaneObs.active").count() == 1
            assert mpage.locator("#tab-widgets.active").count() == 1

            for tab_id in ["tab-screen", "tab-widgets", "tab-ticker", "tab-monitoring"]:
                mpage.evaluate("(t) => window.switchTab(t)", tab_id)
                mpage.wait_for_timeout(100)
                ov = mpage.evaluate(
                    """(tabId) => {
                        const sb = document.querySelector('#studioControlModal .obs-tab-scroll');
                        const tabEl = document.getElementById(tabId);
                        return {
                            docSw: document.documentElement.scrollWidth,
                            iw: window.innerWidth,
                            sbSw: sb.scrollWidth,
                            sbCw: sb.clientWidth,
                            tabSw: tabEl.scrollWidth,
                            tabCw: tabEl.clientWidth,
                        };
                    }""",
                    tab_id,
                )
                assert ov["docSw"] <= ov["iw"], f"390x844 {tab_id} 문서 가로 넘침: {ov}"
                assert ov["sbSw"] <= ov["sbCw"] + 1, f"390x844 {tab_id} 모달 스크롤 가로 넘침: {ov}"
                assert ov["tabSw"] <= ov["tabCw"] + 1, f"390x844 {tab_id} 탭 콘텐츠 가로 넘침: {ov}"

            mpage.evaluate("() => window.switchMobilePane('broadcast')")
            assert mpage.locator("#studioControlModal").get_attribute("aria-hidden") == "true"
            assert m_page_errors == [] and m_console_errors == []
        finally:
            mctx.close()
            browser.close()
