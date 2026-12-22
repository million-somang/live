# -*- coding: utf-8 -*-
"""
통합 웹방송관제탑 · OBS 스튜디오 Playwright 실제 브라우저 E2E 검증:
- 임시 동적 포트(port=0) 격리 서버 기동 (5000 포트 충돌 회피)
- PC(1280x800, 1440x900) 50:50 분할 레이아웃, 겹침 0건, 가로 넘침 0px 검증
- 태블릿(768x1024) · 모바일(390x844) 탭 전환, #overlayIframe/#viewportBox 0px 축소 방어, 가로 넘침 0px 검증
- 채팅/지시/OBS 4대 탭/상품 핀/자막/모달/화면공유 가드 대화형 동작 + 콘솔·네트워크 오류 0건 검증
- 사용자 노출 UI 한국어 표기 검증
"""

import os
import shutil
import sys
import tempfile
import threading

import pytest
from playwright.sync_api import sync_playwright
from werkzeug.serving import make_server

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
def live_server_url(monkeypatch):
    tmp_dir = tempfile.mkdtemp(prefix="unified_studio_e2e_")
    obs_db_path = os.path.join(tmp_dir, "live_commerce.db")
    mall_db_path = os.path.join(tmp_dir, "shopping_mall.db")

    monkeypatch.setattr(database, "DB_PATH", obs_db_path)
    database.init_db(reset=True, db_path=obs_db_path)
    database.ensure_default_studio_admin()

    admin_res = database.create_studio_user_by_admin(
        username="e2e_unified_admin",
        email="e2e_unified_admin@example.com",
        password="AdminPassword123!",
        display_name="E2E통합관리자",
        role="ADMIN",
        status="APPROVED",
    )
    assert admin_res.get("ok"), admin_res

    # 테스트용 상품 1건 시드 (상품 선택/핀/재고 카드 검증용)
    database.add_product({
        "num": 1,
        "name": "E2E 테스트 코튼 티셔츠",
        "price": 29000,
        "consumer_price": 39000,
        "options": [
            {"color": "블랙", "size": "M", "stock": 15},
            {"color": "화이트", "size": "L", "stock": 10},
        ],
        "specs": "면 100% / E2E 검증용",
    })
    database.add_product({
        "num": 2,
        "name": "E2E 테스트 데님 팬츠",
        "price": 49000,
        "consumer_price": 59000,
        "options": [
            {"color": "인디고", "size": "M", "stock": 8},
        ],
        "specs": "데님 / E2E 검색 검증용",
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


def _login_as_admin(page, base_url: str):
    page.goto(f"{base_url}/auth/login", wait_until="domcontentloaded")
    page.fill('input[name="login_id"], #login_id', "e2e_unified_admin")
    page.fill('input[name="password"], #password', "AdminPassword123!")
    with page.expect_navigation(wait_until="domcontentloaded"):
        page.click('button[type="submit"]')
    page.goto(f"{base_url}/live-studio", wait_until="domcontentloaded")
    page.wait_for_selector("#unifiedWorkspace")


def _attach_error_collectors(page):
    page_errors = []
    console_errors = []
    bad_responses = []

    def on_pageerror(err):
        page_errors.append(str(err))

    def on_console(msg):
        if msg.type == "error":
            text = msg.text or ""
            # 로컬 에이전트(127.0.0.1:5000) 프로브 실패는 테스트 환경상 허용 가능
            if "127.0.0.1:5000" in text or "ERR_CONNECTION_REFUSED" in text:
                return
            console_errors.append(text)

    def on_response(resp):
        url = resp.url or ""
        # 외부 폰트/아이콘/로컬에이전트(5000) 외 내부 요청에서 5xx 또는 예기치 않은 4xx 차단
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


def _inspect_tabs_single_row(page, container_selector: str):
    return page.evaluate(
        """(sel) => {
            const btns = Array.from(document.querySelectorAll(`${sel} .tab-btn`));
            const rows = btns.map((btn) => {
                const r = btn.getBoundingClientRect();
                const span = btn.querySelector('span');
                const sr = span ? span.getBoundingClientRect() : null;
                return {
                    tab: btn.getAttribute('data-studio-tab') || '',
                    active: btn.classList.contains('active'),
                    top: r.top,
                    bottom: r.bottom,
                    left: r.left,
                    right: r.right,
                    width: r.width,
                    height: r.height,
                    btnSw: btn.scrollWidth,
                    btnCw: btn.clientWidth,
                    spanSw: span ? span.scrollWidth : 0,
                    spanCw: span ? span.clientWidth : 0,
                    spanOut: sr ? (sr.left < r.left - 1 || sr.right > r.right + 1) : false,
                };
            });
            const tops = rows.map((x) => x.top);
            return {
                count: rows.length,
                activeCount: rows.filter((x) => x.active).length,
                topDelta: rows.length ? (Math.max(...tops) - Math.min(...tops)) : 0,
                rows,
            };
        }""",
        container_selector,
    )


@pytest.mark.parametrize("viewport", [(1280, 800), (1440, 900)])
def test_pc_viewport_50_50_split_no_overflow_and_no_overlap(live_server_url, viewport):
    width, height = viewport
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": width, "height": height})
        page = context.new_page()
        page_errors, console_errors, bad_responses = _attach_error_collectors(page)
        try:
            _login_as_admin(page, live_server_url)
            page.wait_for_timeout(350)

            assert not page.locator("#mobilePaneTabs").is_visible()
            left_pane = page.locator("#panelBroadcastTower")
            right_pane = page.locator("#panelObsStudio")
            assert left_pane.is_visible()
            assert right_pane.is_visible()

            left_box = left_pane.bounding_box()
            right_box = right_pane.bounding_box()
            assert left_box and right_box
            assert abs(left_box["width"] - right_box["width"]) <= 14, (
                f"50:50 분할 편차 초과: left={left_box['width']}, right={right_box['width']}"
            )
            assert right_box["x"] >= left_box["x"] + left_box["width"] - 1, (
                f"좌/우 패널 겹침 발생: left={left_box}, right={right_box}"
            )

            overflow = page.evaluate(
                "() => ({ sw: document.documentElement.scrollWidth, iw: window.innerWidth })"
            )
            assert overflow["sw"] <= overflow["iw"], f"PC 가로 넘침 발생: {overflow}"

            # 상단 빠른 화면 제어 바 + 카메라 제어 바 + 좌측 카메라 1(위)/2(아래) + 우측 미리보기 좌우 배치 검증
            quick_box = page.locator("#obsQuickOverlayBar").bounding_box()
            strip_box = page.locator("#camQuickControlStrip").bounding_box()
            ws_box = page.locator("#monitorWorkspaceRow").bounding_box()
            dock_box = page.locator("#dualCamMultiviewDock").bounding_box()
            right_col_box = page.locator(".monitor-right-column").bounding_box()
            cam1_box = page.locator("#multiviewCardCam1").bounding_box()
            cam2_box = page.locator("#multiviewCardCam2").bounding_box()
            assert quick_box and strip_box and ws_box and dock_box and right_col_box and cam1_box and cam2_box
            assert quick_box["y"] < dock_box["y"], (
                f"PC #obsQuickOverlayBar가 #dualCamMultiviewDock 위에 있지 않음: quick={quick_box}, dock={dock_box}"
            )
            assert quick_box["y"] + quick_box["height"] <= strip_box["y"] + 2, (
                f"PC #obsQuickOverlayBar가 #camQuickControlStrip 위에 있지 않음: quick={quick_box}, strip={strip_box}"
            )
            assert strip_box["y"] + strip_box["height"] <= ws_box["y"] + 2, (
                f"PC #camQuickControlStrip가 #monitorWorkspaceRow 위에 있지 않음: strip={strip_box}, ws={ws_box}"
            )
            assert dock_box["x"] + dock_box["width"] <= right_col_box["x"] + 2, (
                f"PC 좌측 카메라 도크와 우측 미리보기 좌우 배치 오류: dock={dock_box}, right={right_col_box}"
            )
            assert cam1_box["y"] + cam1_box["height"] <= cam2_box["y"] + 2, (
                f"PC 카메라 1(위)/2(아래) 세로 배치 오류: cam1={cam1_box}, cam2={cam2_box}"
            )

            # 우측 현재 방송 미리보기(#viewportBox) 9:16 세로 비율 유지 검증
            vp_box = page.locator("#viewportBox").bounding_box()
            assert vp_box and vp_box["width"] > 0 and vp_box["height"] > 0, f"viewportBox 크기 오류: {vp_box}"
            assert vp_box["height"] > vp_box["width"], (
                f"PC #viewportBox가 세로형이 아님: {vp_box}"
            )
            vp_ratio = vp_box["width"] / vp_box["height"]
            assert abs(vp_ratio - (9 / 16)) <= 0.04, (
                f"PC #viewportBox 9:16 비율 이탈: ratio={vp_ratio:.4f}, box={vp_box}"
            )

            # 우측 하단 .controls-pane 초기 중립 상태(4탭 1줄, .active 없음, #studioControlModal 닫힘) 및 1280x800 뷰포트 내 노출 검증
            assert not page.locator("#studioControlModal").is_visible()
            assert page.locator("#studioControlModal").get_attribute("aria-hidden") == "true"
            ctrl_box = page.locator("#panelObsStudio .controls-pane").bounding_box()
            assert ctrl_box and (ctrl_box["y"] + ctrl_box["height"]) <= height + 1, (
                f"PC {width}x{height} .controls-pane 이 뷰포트 아래로 밀림: {ctrl_box}"
            )
            bottom_tabs = _inspect_tabs_single_row(page, "#panelObsStudio .controls-pane .studio-tabs")
            assert bottom_tabs["count"] == 4
            assert bottom_tabs["activeCount"] == 0, f"초기 하단 탭이 중립 상태가 아님: {bottom_tabs}"
            assert bottom_tabs["topDelta"] <= 4, f"PC 하단 4대 탭이 1줄이 아님: {bottom_tabs}"
            for row in bottom_tabs["rows"]:
                assert row["btnSw"] <= row["btnCw"] + 1 and row["spanSw"] <= row["spanCw"] + 1, (
                    f"PC 하단 탭 텍스트 잘림: {row}"
                )

            # 한국어 표기 및 구 영문 UI 미노출 검증
            body_text = page.locator("body").inner_text()
            for expected_ko in ("통합 방송실", "실시간 채팅", "송출·카메라", "상품·타이머", "자막·디자인", "방송 진단"):
                assert expected_ko in body_text, f"한국어 레이블 누락: {expected_ko}"
            for forbidden_en in ("Live Output Preview", "MAIN: CAM 1", "Auto-Pin"):
                assert forbidden_en not in body_text, f"구 영문 UI 노출: {forbidden_en}"

            assert page_errors == [], f"pageerror 발생: {page_errors}"
            assert console_errors == [], f"console.error 발생: {console_errors}"
            assert bad_responses == [], f"비정상 HTTP 응답: {bad_responses}"
        finally:
            context.close()
            browser.close()


@pytest.mark.parametrize("viewport", [(768, 1024), (390, 844)])
def test_mobile_and_tablet_tab_switching_and_no_zero_iframe(live_server_url, viewport):
    width, height = viewport
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": width, "height": height})
        page = context.new_page()
        page_errors, console_errors, bad_responses = _attach_error_collectors(page)
        try:
            _login_as_admin(page, live_server_url)
            page.wait_for_timeout(350)

            assert page.locator("#mobilePaneTabs").is_visible()
            assert page.locator("#panelBroadcastTower").is_visible()
            assert not page.locator("#panelObsStudio").is_visible()

            # 좌측 관제탑 3단 탭(채팅 -> 쇼호스트 지시 -> 접속자·도구) 전환 및 넘침 확인
            for tab_key, check_selector in [
                ("directing", "#pdCueInput"),
                ("tools", "#sideYtSearchInput"),
                ("chat", "#liveChatMessageInput"),
            ]:
                page.click(f'[data-bc-tab-btn="{tab_key}"]')
                assert page.locator(check_selector).is_visible()

            ov_bc = page.evaluate(
                "() => ({ sw: document.documentElement.scrollWidth, iw: window.innerWidth })"
            )
            assert ov_bc["sw"] <= ov_bc["iw"], f"모바일 관제탑 탭 가로 넘침: {ov_bc}"

            # 우측 OBS 스튜디오 탭 전환 및 0px 축소 방어 확인
            page.click("#btnMobilePaneObs")
            page.wait_for_timeout(250)
            assert page.locator("#panelObsStudio").is_visible()
            assert not page.locator("#panelBroadcastTower").is_visible()

            vp_box = page.locator("#viewportBox").bounding_box()
            iframe_box = page.locator("#overlayIframe").bounding_box()
            assert vp_box and vp_box["width"] > 0 and vp_box["height"] > 0, f"viewportBox 0px 오류: {vp_box}"
            assert iframe_box and iframe_box["width"] > 0 and iframe_box["height"] > 0, f"overlayIframe 0px 오류: {iframe_box}"
            assert vp_box["height"] > vp_box["width"], (
                f"모바일/태블릿 #viewportBox가 세로형이 아님: {vp_box}"
            )
            vp_ratio = vp_box["width"] / vp_box["height"]
            assert abs(vp_ratio - (9 / 16)) <= 0.04, (
                f"모바일/태블릿 #viewportBox 9:16 비율 이탈: ratio={vp_ratio:.4f}, box={vp_box}"
            )

            # 모바일/태블릿에서도 상단 빠른 화면 제어 바 + 1줄 제어 바 + 좌측 카메라 1(위)/2(아래) + 우측 미리보기 좌우 배치 유지 검증
            quick_box = page.locator("#obsQuickOverlayBar").bounding_box()
            strip_box = page.locator("#camQuickControlStrip").bounding_box()
            ws_box = page.locator("#monitorWorkspaceRow").bounding_box()
            dock_box = page.locator("#dualCamMultiviewDock").bounding_box()
            right_col_box = page.locator(".monitor-right-column").bounding_box()
            cam1_box = page.locator("#multiviewCardCam1").bounding_box()
            cam2_box = page.locator("#multiviewCardCam2").bounding_box()
            assert quick_box and strip_box and ws_box and dock_box and right_col_box and cam1_box and cam2_box
            assert quick_box["y"] < dock_box["y"], (
                f"모바일 #obsQuickOverlayBar가 #dualCamMultiviewDock 위에 있지 않음: quick={quick_box}, dock={dock_box}"
            )
            assert quick_box["y"] + quick_box["height"] <= strip_box["y"] + 2, (
                f"모바일 #obsQuickOverlayBar가 #camQuickControlStrip 위에 있지 않음: quick={quick_box}, strip={strip_box}"
            )
            assert strip_box["y"] + strip_box["height"] <= ws_box["y"] + 2, (
                f"모바일 #camQuickControlStrip가 #monitorWorkspaceRow 위에 있지 않음: strip={strip_box}, ws={ws_box}"
            )
            assert dock_box["x"] + dock_box["width"] <= right_col_box["x"] + 2, (
                f"모바일 좌측 카메라 도크와 우측 미리보기 좌우 배치 오류: dock={dock_box}, right={right_col_box}"
            )
            assert cam1_box["y"] + cam1_box["height"] <= cam2_box["y"] + 2, (
                f"모바일 카메라 1(위)/2(아래) 세로 배치 오류: cam1={cam1_box}, cam2={cam2_box}"
            )

            # OBS 하단 메뉴 초기 닫힘(4탭 중립 1줄, 390x844 텍스트 잘림 0px) 확인
            assert not page.locator("#studioControlModal").is_visible()
            assert page.locator("#studioControlModal").get_attribute("aria-hidden") == "true"
            bottom_tabs = _inspect_tabs_single_row(page, "#panelObsStudio .controls-pane .studio-tabs")
            assert bottom_tabs["count"] == 4
            assert bottom_tabs["activeCount"] == 0, f"모바일 초기 하단 탭 중립 위반: {bottom_tabs}"
            assert bottom_tabs["topDelta"] <= 4, f"모바일 하단 4대 탭이 1줄이 아님: {bottom_tabs}"
            for row in bottom_tabs["rows"]:
                assert row["btnSw"] <= row["btnCw"] + 1 and row["spanSw"] <= row["spanCw"] + 1, (
                    f"{width}x{height} 하단 탭 텍스트 잘림 발생: {row}"
                )

            # OBS 4대 탭 모두 접근 및 표시 확인 (팝업 열림 + 상단/하단 동기화 + 닫기 복귀)
            for tab_id, target_sel in [
                ("tab-widgets", "#productSelect"),
                ("tab-ticker", "#tickerInput"),
                ("tab-monitoring", "#monTopCardVideo"),
                ("tab-screen", "#youtubeDirectCard"),
            ]:
                page.evaluate(f"() => window.switchTab('{tab_id}')")
                assert page.locator("#studioControlModal").is_visible()
                assert page.locator(target_sel).is_visible()

            page.click("#btnCloseStudioControlModal")
            assert not page.locator("#studioControlModal").is_visible()
            assert page.locator("#panelObsStudio .controls-pane .studio-tabs .tab-btn.active").count() == 0

            ov_obs = page.evaluate(
                "() => ({ sw: document.documentElement.scrollWidth, iw: window.innerWidth })"
            )
            assert ov_obs["sw"] <= ov_obs["iw"], f"모바일 OBS 탭 가로 넘침: {ov_obs}"

            assert page_errors == [], f"pageerror 발생: {page_errors}"
            assert console_errors == [], f"console.error 발생: {console_errors}"
            assert bad_responses == [], f"비정상 HTTP 응답: {bad_responses}"
        finally:
            context.close()
            browser.close()


def test_unified_studio_interactive_flows_and_error_free(live_server_url):
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        page = context.new_page()
        page_errors, console_errors, bad_responses = _attach_error_collectors(page)
        try:
            _login_as_admin(page, live_server_url)
            page.wait_for_timeout(400)

            # 1. 초보자 가이드 접기/펼치기
            page.click("#btnToggleBeginnerGuide")
            assert "is-collapsed" in (page.locator("#beginnerGuideBar").get_attribute("class") or "")
            page.click("#btnToggleBeginnerGuide")
            assert "is-collapsed" not in (page.locator("#beginnerGuideBar").get_attribute("class") or "")

            # 2. 채팅 필터 전환 및 채팅 메시지 전송
            page.click('.filter-tabs .tab-btn[data-filter="ORDER"]')
            page.click('.filter-tabs .tab-btn[data-filter="ALL"]')
            page.fill("#liveChatMessageInput", "E2E 테스트 공지 채팅입니다.")
            page.click("#btnSendLiveChat")
            page.wait_for_timeout(250)

            # 3. 쇼호스트 지시(PD Cue) 입력 및 전송
            page.click('[data-bc-tab-btn="directing"]')
            page.fill("#pdCueInput", "1번 상품 핏 강조해 주세요")
            page.click("#btnSendPDCue")
            page.wait_for_timeout(250)

            # 4. OBS 4대 탭 전환 + 상품 선택/핀/해제 + 자막 입력/적용
            page.evaluate("() => window.switchTab('tab-widgets')")
            page.wait_for_selector("#productSelect option[value='1']", state="attached")
            page.select_option("#productSelect", "1")
            page.click("#btnPinProduct")
            page.wait_for_timeout(200)
            page.click("#btnClearPin")
            page.wait_for_timeout(200)

            page.evaluate("() => window.switchTab('tab-ticker')")
            page.fill("#tickerInput", "E2E 통합 스튜디오 실시간 자막")
            page.evaluate("() => window.sendTickerMessage()")
            page.wait_for_timeout(200)

            # 4-1. 상단 빠른 화면 제어 바(#obsQuickOverlayBar) ↔ 탭 내 토글 양방향 동기화
            assert page.locator("#obsQuickOverlayBar").is_visible()
            page.locator("#toggleProductQuick").evaluate("el => el.click()")
            page.wait_for_timeout(150)
            assert not page.locator("#toggleProductQuick").is_checked()
            assert not page.locator("#togglePinnedQuick").is_checked()
            assert not page.locator("#togglePinnedShow").is_checked()
            assert "숨김" in page.locator("#productQuickStatusBadge").inner_text()
            assert "숨김" in page.locator("#pinnedVisStatusBadge").inner_text()

            page.evaluate("() => window.switchTab('tab-widgets')")
            page.locator("#togglePinnedQuick").evaluate("el => el.click()")
            page.wait_for_timeout(150)
            assert page.locator("#togglePinnedQuick").is_checked()
            assert page.locator("#toggleProductQuick").is_checked()
            assert "표시 중" in page.locator("#productQuickStatusBadge").inner_text()

            page.locator("#toggleTickerQuick").evaluate("el => el.click()")
            page.wait_for_timeout(150)
            assert not page.locator("#toggleTickerQuick").is_checked()
            assert not page.locator("#toggleTicker").is_checked()
            assert not page.locator("#toggleTickerStyle").is_checked()
            assert "숨김" in page.locator("#tickerQuickStatusBadge").inner_text()
            assert "숨김" in page.locator("#tickerStatusBadge").inner_text()

            page.evaluate("() => window.switchTab('tab-ticker')")
            page.locator("#toggleTicker").evaluate("el => el.click()")
            page.wait_for_timeout(150)
            assert page.locator("#toggleTicker").is_checked()
            assert page.locator("#toggleTickerQuick").is_checked()
            assert "송출 중" in page.locator("#tickerQuickStatusBadge").inner_text()
            assert "송출 중" in page.locator("#tickerStatusBadge").inner_text()

            page.evaluate("() => window.switchTab('tab-monitoring')")
            assert page.locator("#monTopCardVideo").is_visible()
            page.evaluate("() => window.switchTab('tab-screen')")
            assert page.locator("#youtubeDirectCard").is_visible()

            # 모달 닫기 후 하단 .active 중립 복귀 및 배경/헤더 인터랙션 허용
            page.click("#btnCloseStudioControlModal")
            page.wait_for_selector("#studioControlModal", state="hidden")
            assert page.locator("#panelObsStudio .controls-pane .studio-tabs .tab-btn.active").count() == 0

            # 4-2. 상단 빠른 제어 바 퀵 제품 선택 팝업 (#btnQuickProductPicker -> #quickProductPickerModal)
            assert page.locator("#btnQuickProductPicker").is_visible()
            page.click("#btnQuickProductPicker")
            page.wait_for_selector("#quickProductPickerModal", state="visible")
            assert page.locator("#quickProductSearchInput").is_visible()
            assert page.locator("#quickProductPickerGrid .quick-product-card").count() >= 2

            # 검색 필터링 ("데님") -> 1건만 남음 -> 클릭 시 선택·고정·모달 닫힘·라벨 동기화
            page.fill("#quickProductSearchInput", "데님")
            page.wait_for_timeout(100)
            assert page.locator("#quickProductPickerGrid .quick-product-card").count() == 1
            page.locator("#quickProductPickerGrid .quick-product-card").first.click()
            page.wait_for_selector("#quickProductPickerModal", state="hidden")
            assert page.locator("#productSelect").input_value() == "2"
            assert "데님" in page.locator("#quickSelectedProductLabel").inner_text()

            # 5. 새 방송 / 이전 기록 / QR 모달 열기·닫기
            page.click("#btnStartNewBroadcast")
            assert page.locator("#newBroadcastModal").is_visible()
            page.evaluate("() => window.closeNewBroadcastModal()")

            page.click("#btnOpenBroadcastHistory")
            assert page.locator("#broadcastHistoryModal").is_visible()
            page.evaluate("() => window.closeBroadcastHistoryModal()")

            page.evaluate("() => window.openQrModal(1)")
            assert page.locator("#qrModal").is_visible()
            page.evaluate("() => window.closeQrModal()")

            # 6. 화면 공유 API 미지원 환경(모바일 등)에서 TypeError 대신 토스트 가드 동작 확인
            page.evaluate(
                """() => {
                    if (navigator.mediaDevices) {
                        Object.defineProperty(navigator.mediaDevices, 'getDisplayMedia', {
                            configurable: true,
                            value: undefined
                        });
                    }
                    window.startScreenShare();
                }"""
            )
            page.wait_for_timeout(150)
            toast_text = page.locator("#toastMsg").inner_text()
            assert "화면 공유" in toast_text or "카메라" in toast_text

            assert page_errors == [], f"pageerror 발생: {page_errors}"
            assert console_errors == [], f"console.error 발생: {console_errors}"
            assert bad_responses == [], f"비정상 HTTP 응답: {bad_responses}"
        finally:
            context.close()
            browser.close()


@pytest.mark.parametrize("viewport,max_stats_h,min_visible", [((1280, 800), 44, 7), ((1440, 900), 44, 8)])
def test_compact_kpi_audio_bar_and_chat_density(live_server_url, viewport, max_stats_h, min_visible):
    width, height = viewport
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": width, "height": height})
        page = context.new_page()
        page_errors, console_errors, bad_responses = _attach_error_collectors(page)
        try:
            _login_as_admin(page, live_server_url)
            page.wait_for_timeout(350)

            stats_box = page.locator(".stats-grid").bounding_box()
            assert stats_box and stats_box["height"] <= max_stats_h, (
                f"KPI .stats-grid 높이 초과({viewport}): {stats_box}, max={max_stats_h}"
            )

            audio_box = page.locator("#studioAudioQuickBar").bounding_box()
            assert audio_box and audio_box["height"] <= 64, (
                f"#studioAudioQuickBar 높이 초과({viewport}): {audio_box}"
            )

            overflow = page.evaluate(
                """() => {
                    const sg = document.querySelector('.stats-grid');
                    const ab = document.getElementById('studioAudioQuickBar');
                    return {
                        docSw: document.documentElement.scrollWidth,
                        docIw: window.innerWidth,
                        sgSw: sg ? sg.scrollWidth : 0,
                        sgCw: sg ? sg.clientWidth : 0,
                        abSw: ab ? ab.scrollWidth : 0,
                        abCw: ab ? ab.clientWidth : 0,
                    };
                }"""
            )
            assert overflow["docSw"] <= overflow["docIw"], f"문서 가로 넘침: {overflow}"
            assert overflow["sgSw"] <= overflow["sgCw"] + 1, f"KPI 가로 넘침: {overflow}"
            assert overflow["abSw"] <= overflow["abCw"] + 1, f"오디오 바 가로 넘침: {overflow}"

            # 12건의 샘플 채팅 주입 후 폰트 크기(13px) 및 한 화면 고밀도 표시 수 확인
            metrics = page.evaluate(
                """() => {
                    const list = document.querySelector('.chat-stream-list');
                    if (!list) return null;
                    list.innerHTML = Array.from({ length: 12 }, (_, i) => `
                        <div class="chat-row">
                            <div class="chat-row-header">
                                <div class="chat-row-user">
                                    <span class="platform-badge badge-youtube">YT</span>
                                    <span class="chat-username">시청자${i + 1}</span>
                                    <span class="chat-time">12:0${i % 10}</span>
                                    <span class="cat-tag cat-chat">채팅</span>
                                </div>
                                <button type="button" class="btn-reply-trigger">답장</button>
                            </div>
                            <div class="chat-row-message">사이즈 문의드립니다 블랙 M 재고 있나요? (${i + 1})</div>
                        </div>
                    `).join('');
                    const firstMsg = list.querySelector('.chat-row-message');
                    const firstRow = list.querySelector('.chat-row');
                    const listRect = list.getBoundingClientRect();
                    const rowRect = firstRow.getBoundingClientRect();
                    const gap = parseFloat(getComputedStyle(list).rowGap || getComputedStyle(list).gap || '0') || 0;
                    const visibleCapacity = Math.floor((list.clientHeight + gap) / (rowRect.height + gap));
                    return {
                        fontSize: getComputedStyle(firstMsg).fontSize,
                        rowHeight: rowRect.height,
                        listHeight: list.clientHeight,
                        listTop: listRect.top,
                        visibleCapacity,
                        statsCards: Array.from(document.querySelectorAll('.stats-grid .stat-card')).map((el) => {
                            const r = el.getBoundingClientRect();
                            return { w: r.width, h: r.height, sw: el.scrollWidth, cw: el.clientWidth };
                        }),
                    };
                }"""
            )
            assert metrics is not None, ".chat-stream-list 요소를 찾을 수 없음"
            assert metrics["fontSize"] == "13px", f"기본 채팅 폰트 크기 불일치: {metrics}"
            assert metrics["rowHeight"] <= 56, f"채팅 행 높이 과다: {metrics}"
            assert metrics["visibleCapacity"] >= min_visible, (
                f"한 화면 표시 가능 채팅 수 부족({viewport}): {metrics}, min={min_visible}"
            )

            assert page_errors == [], f"pageerror 발생: {page_errors}"
            assert console_errors == [], f"console.error 발생: {console_errors}"
            assert bad_responses == [], f"비정상 HTTP 응답: {bad_responses}"
        finally:
            context.close()
            browser.close()


def test_studio_control_modal_open_switch_close_and_scroll_reset(live_server_url):
    """[R1/R2] 하단 4탭 중립 -> 클릭/함수 호출 오픈 -> 상·하단 .active 동기화 -> 모달 내 4탭 전환(스크롤 초기화) -> X/배경/ESC 닫기."""
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 1280, "height": 800})
        page = context.new_page()
        page_errors, console_errors, bad_responses = _attach_error_collectors(page)
        try:
            _login_as_admin(page, live_server_url)
            page.wait_for_timeout(300)

            # 1) 초기 닫힘 & 하단 4탭 중립 상태
            assert not page.locator("#studioControlModal").is_visible()
            assert page.locator("#studioControlModal").get_attribute("aria-hidden") == "true"
            assert page.locator(".studio-tabs .tab-btn.active").count() == 0
            assert page.locator("#panelObsStudio .tab-content.active").count() == 0

            # 2) 하단 4개 버튼 각각 클릭 시 모달 오픈 + 해당 탭 활성화 + 상/하단 동기화 -> 3가지 닫기 경로 검증
            tab_cases = [
                ("tab-screen", "#youtubeDirectCard", "close_btn"),
                ("tab-widgets", "#productSelect", "backdrop"),
                ("tab-ticker", "#tickerInput", "escape"),
                ("tab-monitoring", "#monTopCardVideo", "close_btn"),
            ]
            for tab_id, target_sel, close_via in tab_cases:
                page.click(f"#panelObsStudio .controls-pane .studio-tabs .tab-btn[data-studio-tab='{tab_id}']")
                page.wait_for_selector("#studioControlModal", state="visible")
                assert page.locator("#studioControlModal").get_attribute("aria-hidden") == "false"
                assert page.locator(target_sel).is_visible()
                assert page.locator(f"#panelObsStudio .controls-pane .tab-btn.active[data-studio-tab='{tab_id}']").count() == 1
                assert page.locator(f"#studioControlModal .studio-control-modal-tabs .tab-btn.active[data-studio-tab='{tab_id}']").count() == 1
                assert page.locator(".studio-tabs .tab-btn.active").count() == 2

                if close_via == "close_btn":
                    page.click("#btnCloseStudioControlModal")
                elif close_via == "backdrop":
                    page.mouse.click(8, 8)
                else:
                    page.keyboard.press("Escape")

                page.wait_for_selector("#studioControlModal", state="hidden")
                assert page.locator("#studioControlModal").get_attribute("aria-hidden") == "true"
                assert page.locator(".studio-tabs .tab-btn.active").count() == 0
                assert page.locator("#panelObsStudio .tab-content.active").count() == 0

            # 3) 모달을 닫지 않고 상단 탭으로 4개 탭 연속 전환 + .obs-tab-scroll.scrollTop 리셋 확인
            page.click("#panelObsStudio .controls-pane .studio-tabs .tab-btn[data-studio-tab='tab-screen']")
            page.wait_for_selector("#studioControlModal", state="visible")
            for next_tab, next_sel in [
                ("tab-widgets", "#productSelect"),
                ("tab-ticker", "#tickerInput"),
                ("tab-monitoring", "#monTopCardVideo"),
                ("tab-screen", "#youtubeDirectCard"),
            ]:
                page.evaluate("() => { const s = document.querySelector('#studioControlModal .obs-tab-scroll'); if (s) s.scrollTop = 180; }")
                page.click(f"#studioControlModal .studio-control-modal-tabs .tab-btn[data-studio-tab='{next_tab}']")
                assert page.locator("#studioControlModal").is_visible()
                assert page.locator(next_sel).is_visible()
                scroll_top = page.evaluate("() => document.querySelector('#studioControlModal .obs-tab-scroll')?.scrollTop ?? -1")
                assert scroll_top == 0, f"탭 전환({next_tab}) 후 스크롤 상단 리셋 누락: scrollTop={scroll_top}"
                assert page.locator(f"#panelObsStudio .controls-pane .tab-btn.active[data-studio-tab='{next_tab}']").count() == 1

            page.keyboard.press("Escape")
            page.wait_for_selector("#studioControlModal", state="hidden")

            # 4) scrollToYouTubeDirectCard() & openMonitoringTab() 호출 시 자동 모달 오픈 및 동기화
            page.evaluate("() => window.scrollToYouTubeDirectCard()")
            page.wait_for_selector("#studioControlModal", state="visible")
            assert page.locator("#youtubeDirectCard").is_visible()
            assert page.locator("#panelObsStudio .controls-pane .tab-btn.active[data-studio-tab='tab-screen']").count() == 1

            page.evaluate("() => window.openMonitoringTab('all')")
            assert page.locator("#studioControlModal").is_visible()
            assert page.locator("#monTopCardVideo").is_visible()
            assert page.locator("#panelObsStudio .controls-pane .tab-btn.active[data-studio-tab='tab-monitoring']").count() == 1

            page.click("#btnCloseStudioControlModal")
            page.wait_for_selector("#studioControlModal", state="hidden")

            assert page_errors == [], f"pageerror 발생: {page_errors}"
            assert console_errors == [], f"console.error 발생: {console_errors}"
            assert bad_responses == [], f"비정상 HTTP 응답: {bad_responses}"
        finally:
            context.close()
            browser.close()


def test_studio_control_modal_layering_and_escape_isolation(live_server_url):
    """[R2/R3] #studioControlModal(19000) < #audioManagerModal(20000) < #qrModal(20020) 레이어링 및 ESC 최상위 모달만 닫기."""
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 1280, "height": 800})
        page = context.new_page()
        page_errors, console_errors, bad_responses = _attach_error_collectors(page)
        try:
            _login_as_admin(page, live_server_url)
            page.wait_for_timeout(300)

            page.click("#panelObsStudio .controls-pane .studio-tabs .tab-btn[data-studio-tab='tab-screen']")
            page.wait_for_selector("#studioControlModal", state="visible")

            page.evaluate("() => window.openAudioManagerModal()")
            page.wait_for_selector("#audioManagerModal", state="visible")

            page.evaluate("() => window.openQrModal(1)")
            page.wait_for_selector("#qrModal", state="visible")

            z_layers = page.evaluate(
                """() => ({
                    studioZ: parseInt(getComputedStyle(document.getElementById('studioControlModal')).zIndex || '0', 10),
                    audioZ: parseInt(getComputedStyle(document.getElementById('audioManagerModal')).zIndex || '0', 10),
                    qrZ: parseInt(getComputedStyle(document.getElementById('qrModal')).zIndex || '0', 10),
                })"""
            )
            assert z_layers["studioZ"] == 19000
            assert z_layers["audioZ"] == 20000
            assert z_layers["qrZ"] == 20020
            assert z_layers["studioZ"] < z_layers["audioZ"] < z_layers["qrZ"]

            # 1차 ESC -> 최상위 #qrModal만 닫히고 #audioManagerModal·#studioControlModal 유지
            page.keyboard.press("Escape")
            page.wait_for_selector("#qrModal", state="hidden")
            assert page.locator("#audioManagerModal").is_visible()
            assert page.locator("#studioControlModal").is_visible()

            # 2차 ESC -> #audioManagerModal만 닫히고 #studioControlModal 유지
            page.keyboard.press("Escape")
            page.wait_for_selector("#audioManagerModal", state="hidden")
            assert page.locator("#studioControlModal").is_visible()

            # 3차 ESC -> #studioControlModal 닫힘 및 하단 탭 중립 복귀
            page.keyboard.press("Escape")
            page.wait_for_selector("#studioControlModal", state="hidden")
            assert page.locator(".studio-tabs .tab-btn.active").count() == 0

            assert page_errors == [], f"pageerror 발생: {page_errors}"
            assert console_errors == [], f"console.error 발생: {console_errors}"
            assert bad_responses == [], f"비정상 HTTP 응답: {bad_responses}"
        finally:
            context.close()
            browser.close()


@pytest.mark.parametrize("viewport", [(1280, 800), (390, 844)])
def test_studio_control_modal_viewport_geometry(live_server_url, viewport):
    """[R3/R4] 1280x800 및 390x844 에서 초기 닫힘(4탭 1줄 중립) 및 모달 오픈(뷰포트 내 배치·상단 4탭 잘림 0px) 검증."""
    width, height = viewport
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": width, "height": height})
        page = context.new_page()
        page_errors, console_errors, bad_responses = _attach_error_collectors(page)
        try:
            _login_as_admin(page, live_server_url)
            page.wait_for_timeout(300)

            if width <= 1279:
                page.click("#btnMobilePaneObs")
                page.wait_for_timeout(200)

            # 초기 닫힘 상태 하단 4탭 1줄 & 넘침/잘림 0px
            bottom_tabs = _inspect_tabs_single_row(page, "#panelObsStudio .controls-pane .studio-tabs")
            assert bottom_tabs["count"] == 4 and bottom_tabs["activeCount"] == 0
            assert bottom_tabs["topDelta"] <= 4
            for row in bottom_tabs["rows"]:
                assert row["btnSw"] <= row["btnCw"] + 1 and row["spanSw"] <= row["spanCw"] + 1, row

            # 모달 오픈 후 카드 뷰포트 경계 + 상단 4탭 1줄/비잘림 + 헤더·스크롤 영역 비중첩 검증
            page.click("#panelObsStudio .controls-pane .studio-tabs .tab-btn[data-studio-tab='tab-screen']")
            page.wait_for_selector("#studioControlModal", state="visible")
            page.wait_for_timeout(150)

            geom = page.evaluate(
                """() => {
                    const card = document.querySelector('#studioControlModal .studio-control-modal-card').getBoundingClientRect();
                    const header = document.querySelector('#studioControlModal .studio-control-modal-header').getBoundingClientRect();
                    const closeBtn = document.getElementById('btnCloseStudioControlModal').getBoundingClientRect();
                    const scrollBox = document.querySelector('#studioControlModal .obs-tab-scroll').getBoundingClientRect();
                    return {
                        iw: window.innerWidth,
                        ih: window.innerHeight,
                        docSw: document.documentElement.scrollWidth,
                        card: { left: card.left, top: card.top, right: card.right, bottom: card.bottom, width: card.width, height: card.height },
                        headerBottom: header.bottom,
                        closeRight: closeBtn.right,
                        scrollTop: scrollBox.top,
                        scrollHeight: scrollBox.height,
                    };
                }"""
            )
            assert geom["docSw"] <= geom["iw"], geom
            assert geom["card"]["left"] >= -1 and geom["card"]["top"] >= -1
            assert geom["card"]["right"] <= geom["iw"] + 1 and geom["card"]["bottom"] <= geom["ih"] + 1, geom
            assert geom["closeRight"] <= geom["card"]["right"] + 1, geom
            assert geom["headerBottom"] <= geom["scrollTop"] + 1, geom
            assert geom["scrollHeight"] > 120, geom
            if width >= 1280:
                assert geom["card"]["width"] <= 781
                assert geom["card"]["height"] <= height * 0.82 + 2

            modal_tabs = _inspect_tabs_single_row(page, "#studioControlModal .studio-control-modal-tabs")
            assert modal_tabs["count"] == 4 and modal_tabs["activeCount"] == 1
            assert modal_tabs["topDelta"] <= 4, modal_tabs
            for row in modal_tabs["rows"]:
                assert row["btnSw"] <= row["btnCw"] + 1 and row["spanSw"] <= row["spanCw"] + 1, (
                    f"{width}x{height} 모달 상단 탭 텍스트 잘림: {row}"
                )

            if width <= 1279:
                # 모바일 관제탑 탭으로 전환 시 #studioControlModal 자동 닫힘 동기화
                page.evaluate("() => window.switchMobilePane('broadcast')")
                assert page.locator("#studioControlModal").get_attribute("aria-hidden") == "true"
                assert page.locator(".studio-tabs .tab-btn.active").count() == 0
            else:
                page.click("#btnCloseStudioControlModal")
                page.wait_for_selector("#studioControlModal", state="hidden")

            assert page_errors == [], f"pageerror 발생: {page_errors}"
            assert console_errors == [], f"console.error 발생: {console_errors}"
            assert bad_responses == [], f"비정상 HTTP 응답: {bad_responses}"
        finally:
            context.close()
            browser.close()
