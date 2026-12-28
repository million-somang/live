# -*- coding: utf-8 -*-
"""
라이브 커머스 호스트 보조 기능(R1~R6) Playwright 실제 브라우저 E2E 테스트 (5단계 방송 준비 마법사 포함):
- R1: 레거시 pre-broadcast UI 완전 제거, #studioRehearsalClipCard(9:16 하이라이트 클립) 보존,
      상단 '방송 준비 마법사'(#btnOpenPrepWizard) + 5단계 마법사(#broadcastPrepWizardModal)
      단계별 엄격 게이팅(①~④ 미충족 시 다음/탭 이동/방송 시작 차단, 강제 우회 없음),
      각 단계 인라인 조치(카메라/마이크/핀 상품/입금 계좌), 세션 완료 추적 & 재게이팅 검증
- R2: 4종 장면 프리셋 버튼(대기/오프닝/상품 소개/마감 임박) 전환 및 /<slug>/obs/overlay?ov_token=... 반영 검증
- R3: #sfxPadGrid 1클릭 재생, #chkAutoDucking / #bgmVolumeSlider 조작, AutoDuckingEngine 감쇠/복귀, #audioManagerModal 업로드·교체·삭제
- R4: 마법사 Step 5 내장 10초 리허설 녹화/재생/다운로드 및 9:16 하이라이트 클립 저장(브라우저 다운로드 + 서버 업로드 + #clipArchiveModal)
- R5: /<slug>/obs/host/mobile(390x844) #mobileHostChatTipBadge 1줄 팁 표시, #mobileHostCamHint 비중첩, 2/3:1/3 비율, #mobilePromptChatTipBox, 닫기
- R6: 콘솔/페이지 오류 0건, 한국어 UI, /live-studio 본문 카드 고정 max-height + overflow-y 내부 스크롤 금지, 1280px 헤더 비중첩·비잘림 준수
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
import studio_assist_core
import tenant_provisioning
import tenant_runtime


FAKE_MEDIA_ARGS = [
    "--use-fake-ui-for-media-stream",
    "--use-fake-device-for-media-stream",
    "--autoplay-policy=no-user-gesture-required",
]


def _launch_e2e_browser(p):
    """Windows Playwright headless_shell의 captureStream/MediaRecorder 한계를 회피해 실제 브라우저 채널을 우선 사용합니다."""
    for ch in ("msedge", "chrome"):
        try:
            return p.chromium.launch(headless=True, channel=ch, args=FAKE_MEDIA_ARGS)
        except Exception:
            continue
    return p.chromium.launch(headless=True, args=FAKE_MEDIA_ARGS)


@pytest.fixture
def tenant_server(monkeypatch):
    tmp_dir = tempfile.mkdtemp(prefix="host_assist_e2e_")
    obs_db_path = os.path.join(tmp_dir, "live_commerce.db")
    mall_db_path = os.path.join(tmp_dir, "shopping_mall.db")

    monkeypatch.setattr(database, "DB_PATH", obs_db_path)
    database.init_db(reset=True, db_path=obs_db_path)
    database.ensure_default_studio_admin()

    monkeypatch.setattr(mall_database, "MALL_DB_PATH", mall_db_path)
    mall_database.init_mall_db(db_path=mall_db_path, create_default_admin=True)
    monkeypatch.setattr(tenant_provisioning, "PROJECT_ROOT", tmp_dir)

    tenant_runtime._tenant_token_epochs.clear()
    tenant_runtime._tenant_stream_stopped.clear()
    tenant_runtime._tenant_runtime_states.clear()
    live_commerce_server._cached_tenant_cam_tokens.clear()
    live_commerce_server._cached_tenant_ov_tokens.clear()
    security_core.rate_limiter._hits.clear()
    with database._assist_tables_lock:
        database._assist_tables_ready.clear()

    slug = "assist-e2e"
    username = "assist_e2e_owner"
    password = "SellerPassword123!"
    res = database.create_studio_user(
        username=username,
        email=f"{username}@example.com",
        password=password,
        display_name="E2E보조스토어",
        phone="010-1234-5678",
        tenant_slug=slug,
        require_slug=True,
    )
    assert res.get("ok"), res
    uid = res.get("user_id") or (res.get("user") or {}).get("id")
    prov = tenant_provisioning.provision_tenant_for_user(uid, base_dir=tmp_dir)
    assert prov.get("ok"), prov
    tenant_row = database.get_tenant_by_slug(slug)

    with database.tenant_obs_db_context(tenant_row["obs_db_path"], tenant_slug=slug):
        database.add_product({
            "num": 1,
            "name": "E2E 골라방 니트 가디건",
            "price": 39000,
            "consumer_price": 59000,
            "options": [
                {"color": "아이보리", "size": "M", "stock": 12},
                {"color": "네이비", "size": "L", "stock": 8},
            ],
            "specs": "울 블렌드 80% / 방송 특가",
        })
        database.set_overlay_state("pinned_product_num", 1)

    ov_tok = live_commerce_server.get_studio_overlay_token(force_new=True, tenant_slug=slug)
    live_commerce_server.app.config["TESTING"] = True
    server = make_server("127.0.0.1", 0, live_commerce_server.app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    try:
        yield {
            "base_url": base_url,
            "slug": slug,
            "username": username,
            "password": password,
            "tenant": tenant_row,
            "ov_token": ov_tok,
            "tmp_dir": tmp_dir,
        }
    finally:
        server.shutdown()
        server.server_close()
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _attach_error_collectors(page):
    page_errors = []
    console_errors = []
    bad_responses = []

    def on_pageerror(err):
        page_errors.append(str(err))

    def on_console(msg):
        if msg.type == "error":
            text = msg.text or ""
            loc_url = (msg.location or {}).get("url", "") if isinstance(msg.location, dict) else ""
            if "/favicon.ico" in loc_url:
                return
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


def _login_and_open_studio(page, env: dict):
    security_core.rate_limiter._hits.clear()
    base_url = env["base_url"]
    slug = env["slug"]
    page.goto(f"{base_url}/auth/login", wait_until="domcontentloaded")
    page.fill('input[name="login_id"], #login_id', env["username"])
    page.fill('input[name="password"], #password', env["password"])
    with page.expect_navigation(wait_until="domcontentloaded"):
        page.click('button[type="submit"]')
    page.goto(f"{base_url}/{slug}/obs/live-studio", wait_until="domcontentloaded")
    page.wait_for_selector("#unifiedWorkspace")
    page.wait_for_selector("#btnOpenPrepWizard")
    page.wait_for_selector("#studioRehearsalClipCard", state="attached")


def _satisfy_step1_camera(page):
    page.click("#btnWizardToggleWebcam")
    page.wait_for_function(
        """() => {
            const tab = document.getElementById('wizardStepTab_1');
            const next = document.getElementById('btnWizardNext');
            return tab && tab.classList.contains('is-ok') && next && !next.disabled;
        }""",
        timeout=10000,
    )


def _satisfy_step2_mic(page):
    page.click("#btnWizardTogglePcMic")
    page.wait_for_function(
        """() => {
            const btn = document.getElementById('btnWizardTogglePcMic');
            return btn && btn.classList.contains('active');
        }""",
        timeout=10000,
    )
    page.wait_for_timeout(400)
    page.click("#btnWizardRefreshMic")
    page.wait_for_function(
        """() => {
            const tab = document.getElementById('wizardStepTab_2');
            const next = document.getElementById('btnWizardNext');
            return tab && tab.classList.contains('is-ok') && next && !next.disabled;
        }""",
        timeout=10000,
    )


# =====================================================================
# R1 + R6: 레거시 UI 제거, 9:16 하이라이트 클립 카드, 본문 스크롤 금지 & 1280px 헤더
# =====================================================================

def test_r1_r6_removed_legacy_ui_clip_card_and_no_body_scroll(tenant_server):
    with sync_playwright() as p:
        browser = _launch_e2e_browser(p)
        context = browser.new_context(viewport={"width": 1440, "height": 900}, accept_downloads=True)
        page = context.new_page()
        errs = _attach_error_collectors(page)
        try:
            _login_and_open_studio(page, tenant_server)

            # 1) 상단 '방송 준비 마법사' 버튼 존재 확인
            wizard_btn = page.locator("#unifiedHeader .header-actions #btnOpenPrepWizard")
            assert wizard_btn.count() == 1
            assert wizard_btn.is_visible()
            assert "방송 준비 마법사" in wizard_btn.inner_text()

            # 2) 제거된 레거시 Pre-flight / 리허설 모달 DOM & JS 전역 완전 부재 확인
            legacy_ids = [
                "preflightCheckCard",
                "preflightWarningModal",
                "preflightPaymentModal",
                "btnOpenRehearsalModal",
                "btnStartRehearsalCard",
                "rehearsalModal",
                "btnPreflightForceStart",
                "pfOverallBadge",
                "btnOpenPaymentAccountModal",
                "btnRefreshPreflight",
                "pfItem_camera",
                "pfItem_mic",
                "pfItem_pinned_product",
                "pfItem_payment_account",
                "preflightWarningList",
                "btnPreflightResolveIssue",
                "preflightPaymentForm",
                "pfBankNameInput",
                "pfAccountNumberInput",
                "pfAccountHolderInput",
                "pfGuideTextInput",
                "btnSavePreflightPayment",
            ]
            present_legacy_ids = page.evaluate(
                "(ids) => ids.filter((id) => document.getElementById(id) !== null)",
                legacy_ids,
            )
            assert present_legacy_ids == [], f"제거되어야 할 레거시 DOM ID 잔존: {present_legacy_ids}"

            legacy_globals = [
                "renderPreflightCard",
                "navigateToPreflightFix",
                "openPreflightPaymentModal",
                "closePreflightPaymentModal",
                "savePreflightPaymentAccount",
                "openPreflightWarningModal",
                "closePreflightWarningModal",
                "goToFirstPreflightFix",
                "forceStartBroadcastBypassPreflight",
                "openRehearsalModal",
                "closeRehearsalModal",
            ]
            present_legacy_globals = page.evaluate(
                """(names) => {
                    const found = [];
                    for (const n of names) {
                        if (typeof window[n] !== 'undefined') found.push('window.' + n);
                        if (window.StudioAssist && typeof window.StudioAssist[n] !== 'undefined') {
                            found.push('StudioAssist.' + n);
                        }
                        if (window.StudioClipRecorder && typeof window.StudioClipRecorder[n] !== 'undefined') {
                            found.push('StudioClipRecorder.' + n);
                        }
                    }
                    return found;
                }""",
                legacy_globals,
            )
            assert present_legacy_globals == [], f"제거되어야 할 레거시 JS 전역 잔존: {present_legacy_globals}"

            # 3) #studioRehearsalClipCard 는 순수 9:16 하이라이트 클립 카드로만 유지
            page.evaluate("() => window.switchTab('tab-screen')")
            page.wait_for_selector("#studioControlModal", state="visible")
            clip_card = page.locator("#studioRehearsalClipCard")
            assert clip_card.is_visible()
            clip_card_text = clip_card.inner_text()
            for expected_ko in ("9:16 하이라이트 클립", "저장 구간", "9:16 클립 저장", "클립 보관함"):
                assert expected_ko in clip_card_text, f"9:16 클립 카드 문구 누락: {expected_ko}"
            assert "10초 리허설" not in clip_card_text, "#studioRehearsalClipCard 에 '10초 리허설' 문구 잔존"
            for kept_id in (
                "clipBufferStatusBadge",
                "clipWindowSecSelect",
                "btnSaveHighlightClip",
                "btnOpenClipArchiveModal",
                "btnQuickSaveClip",
                "clipArchiveModal",
                "clipVerticalCanvas",
            ):
                assert page.locator(f"#{kept_id}").count() == 1, f"보존 대상 ID 누락: #{kept_id}"

            # 4) R6: /live-studio 본문 카드들에 고정 max-height + overflow-y: auto/scroll 금지 검증
            body_scroll_violations = page.evaluate(
                """() => {
                    const ids = [
                        'studioRehearsalClipCard',
                        'scenePresetBar',
                        'studioAudioQuickBar',
                        'studioSfxBgmCard',
                        'studioAudioConsoleCard',
                        'studioChatTipBanner'
                    ];
                    const bad = [];
                    for (const id of ids) {
                        const el = document.getElementById(id);
                        if (!el) continue;
                        const st = getComputedStyle(el);
                        const oy = st.overflowY;
                        const mh = st.maxHeight;
                        if ((oy === 'auto' || oy === 'scroll') && mh && mh !== 'none') {
                            bad.push({ id, overflowY: oy, maxHeight: mh });
                        }
                    }
                    return bad;
                }"""
            )
            assert body_scroll_violations == [], f"본문 카드 내부 세로 스크롤 위반: {body_scroll_violations}"
            page.evaluate("() => window.closeStudioControlModal()")
            page.wait_for_selector("#studioControlModal", state="hidden")

            # 5) 1280x720 뷰포트에서 #btnOpenPrepWizard 포함 헤더 버튼 겹침·오른쪽 잘림 0px 검증
            page.set_viewport_size({"width": 1280, "height": 720})
            header_layout = page.evaluate(
                """() => {
                    const vw = window.innerWidth;
                    const btns = Array.from(document.querySelectorAll('#unifiedHeader .header-actions > button, #unifiedHeader .header-actions > a'))
                        .filter((el) => getComputedStyle(el).display !== 'none');
                    const rects = btns.map((el) => {
                        const r = el.getBoundingClientRect();
                        return { id: el.id || el.innerText.trim(), left: r.left, right: r.right, top: r.top, bottom: r.bottom };
                    });
                    const overlaps = [];
                    for (let i = 0; i < rects.length; i++) {
                        for (let j = i + 1; j < rects.length; j++) {
                            const a = rects[i], b = rects[j];
                            const xOverlap = !(a.right <= b.left + 0.5 || a.left >= b.right - 0.5);
                            const yOverlap = !(a.bottom <= b.top + 0.5 || a.top >= b.bottom - 0.5);
                            if (xOverlap && yOverlap) overlaps.push([a.id, b.id]);
                        }
                    }
                    const clipped = rects.filter((r) => r.right > vw + 0.5 || r.left < -0.5);
                    return { vw, overlaps, clipped };
                }"""
            )
            assert header_layout["overlaps"] == [], f"1280px 헤더 버튼 겹침 발생: {header_layout}"
            assert header_layout["clipped"] == [], f"1280px 헤더 오른쪽 잘림 발생: {header_layout}"

            _assert_no_errors(*errs, label="R1-R6-clean")
        finally:
            context.close()
            browser.close()


# =====================================================================
# R1 + R2(Wizard): 5단계 방송 준비 마법사 엄격 게이팅, 인라인 조치 & 세션 가드
# =====================================================================

def test_r1_r2_5step_wizard_strict_gating_inline_remediation_and_session_guard(tenant_server):
    # 4가지 필수 항목 모두 미충족 상태에서 시작하도록 핀 상품 초기화
    with database.tenant_obs_db_context(tenant_server["tenant"]["obs_db_path"], tenant_slug=tenant_server["slug"]):
        database.set_overlay_state("pinned_product_num", None)

    with sync_playwright() as p:
        browser = _launch_e2e_browser(p)
        context = browser.new_context(viewport={"width": 1440, "height": 900}, accept_downloads=True)
        page = context.new_page()
        errs = _attach_error_collectors(page)
        try:
            _login_and_open_studio(page, tenant_server)

            # 1) 첫 방송 시작 클릭 시 자동 마법사 실행 (스트림 키 토스트 미발생 = 실제 방송 시작 차단)
            page.evaluate("() => window.switchTab('tab-screen')")
            page.wait_for_selector("#studioControlModal", state="visible")
            page.click("#btnStartSimulcastRtmp")
            page.wait_for_selector("#broadcastPrepWizardModal", state="visible")
            stepper_text = page.locator("#prepWizardStepper").inner_text()
            for step_lbl in ("카메라", "마이크", "핀 상품", "입금 계좌", "10초 리허설", "바로 방송 시작"):
                assert step_lbl in stepper_text, f"마법사 스텝 라벨 누락: {step_lbl}"
            assert "0/4" in page.locator("#prepWizardSummaryBadge").inner_text()
            assert "스트림 키" not in (page.locator("#toastMsg").inner_text() or "")

            # 2) Step 1 엄격 게이팅: 미충족 시 #btnWizardNext 비활성 & 탭/JS 점프 차단 (우회 불가)
            assert page.locator("#wizardStepPanel_1").is_visible()
            assert page.locator("#btnWizardNext").is_disabled()
            for locked_step in (2, 3, 4, 5):
                assert page.locator(f"#wizardStepTab_{locked_step}").is_disabled()
            jump_res = page.evaluate(
                """() => ({
                    to2: window.StudioAssist.goToWizardStep(2),
                    to5: window.StudioAssist.goToWizardStep(5),
                    step: window.StudioAssist.getWizardState().currentStep
                })"""
            )
            assert jump_res["to2"] is False
            assert jump_res["to5"] is False
            assert jump_res["step"] == 1

            # Step 1 내 QR 모달 z-index 스태킹 확인 후 웹캠 켜기 인라인 조치 -> Step 1 통과
            page.click("#btnWizardOpenQrCam")
            page.wait_for_selector("#qrModal", state="visible")
            z_check = page.evaluate(
                """() => {
                    const wizZ = parseInt(getComputedStyle(document.getElementById('broadcastPrepWizardModal')).zIndex || '0', 10);
                    const qrZ = parseInt(getComputedStyle(document.getElementById('qrModal')).zIndex || '0', 10);
                    return { wizZ, qrZ };
                }"""
            )
            assert z_check["qrZ"] > z_check["wizZ"], f"#qrModal z-index 가 마법사보다 높아야 함: {z_check}"
            page.click("#qrModal button:has-text('닫기')")
            page.wait_for_selector("#qrModal", state="hidden")

            _satisfy_step1_camera(page)
            assert page.locator("#wizardStepStatus_camera").evaluate("el => el.classList.contains('is-ok')")

            # 3) Step 2 이동 -> 미충족 시 다음/Step3 차단 -> PC 마이크 + 실시간 VU 미터 확인 후 통과
            page.click("#btnWizardNext")
            page.wait_for_selector("#wizardStepPanel_2", state="visible")
            assert page.locator("#btnWizardNext").is_disabled()
            assert page.evaluate("() => window.StudioAssist.goToWizardStep(3)") is False
            assert page.locator("#wizardMicVuTrack .yt-vu-seg").count() == 18
            assert page.locator("#wizardMicDbText").is_visible()

            _satisfy_step2_mic(page)
            assert page.locator("#wizardStepStatus_mic").evaluate("el => el.classList.contains('is-ok')")

            # 4) Step 3 이동 -> 미충족 시 다음/Step4 차단 -> 상품 드롭다운 선택 + 핀 고정 후 통과
            page.click("#btnWizardNext")
            page.wait_for_selector("#wizardStepPanel_3", state="visible")
            assert page.locator("#btnWizardNext").is_disabled()
            assert page.evaluate("() => window.StudioAssist.goToWizardStep(4)") is False

            page.select_option("#wizardProductSelect", "1")
            page.click("#btnWizardPinProduct")
            page.wait_for_function(
                """() => {
                    const tab = document.getElementById('wizardStepTab_3');
                    const next = document.getElementById('btnWizardNext');
                    const txt = document.getElementById('wizardPinnedProductText')?.innerText || '';
                    return tab && tab.classList.contains('is-ok') && next && !next.disabled && txt.includes('니트 가디건');
                }""",
                timeout=10000,
            )

            # 5) Step 4 이동 -> 미충족 시 다음/Step5 차단 -> 인라인 계좌 폼 저장 후 4/4 완료
            page.click("#btnWizardNext")
            page.wait_for_selector("#wizardStepPanel_4", state="visible")
            assert page.locator("#btnWizardNext").is_disabled()
            assert page.evaluate("() => window.StudioAssist.goToWizardStep(5)") is False

            page.fill("#wizardBankNameInput", "국민은행")
            page.fill("#wizardAccountNumberInput", "123456-01-789012")
            page.fill("#wizardAccountHolderInput", "홍길동")
            page.fill("#wizardGuideTextInput", "입금 후 성함을 채팅에 남겨주세요.")
            with page.expect_response(
                lambda r: r.url.endswith("/api/studio/preflight/payment-account") and r.request.method == "POST"
            ) as acct_resp:
                page.click("#btnWizardSavePayment")
            assert acct_resp.value.status == 200
            page.wait_for_function(
                """() => {
                    const tab = document.getElementById('wizardStepTab_4');
                    const next = document.getElementById('btnWizardNext');
                    const badge = document.getElementById('prepWizardSummaryBadge')?.innerText || '';
                    return tab && tab.classList.contains('is-ok') && next && !next.disabled && badge.includes('4/4');
                }""",
                timeout=10000,
            )
            assert page.locator("#wizardPaymentConfiguredNote").is_visible()

            # 6) Step 5 이동 (선택 사항/건너뛰기 가능) -> 바로 방송 시작 버튼 활성화 및 pending 콜백 실행
            page.click("#btnWizardNext")
            page.wait_for_selector("#wizardStepPanel_5", state="visible")
            for reh_id in ("btnStartRehearsal", "btnStopRehearsal", "btnDownloadRehearsal", "rehearsalPlaybackVideo", "rehearsalCountdownText"):
                assert page.locator(f"#wizardStepPanel_5 #{reh_id}").count() == 1
            assert not page.locator("#btnWizardStartBroadcast").is_disabled()

            page.click("#btnWizardStartBroadcast")
            page.wait_for_selector("#broadcastPrepWizardModal", state="hidden")
            assert page.evaluate("() => window.StudioAssist.isWizardSessionCompleted()") is True
            page.wait_for_function(
                "() => (document.getElementById('toastMsg')?.innerText || '').includes('스트림 키')"
            )

            # 7) 같은 세션 + ①~④ 충족 상태에서 다시 방송 시작 클릭 시 마법사 재오픈 없이 즉시 방송 시작 실행
            page.evaluate("() => { const t = document.getElementById('toastMsg'); if (t) t.textContent = ''; }")
            page.click("#btnStartSimulcastRtmp")
            page.wait_for_function(
                "() => (document.getElementById('toastMsg')?.innerText || '').includes('스트림 키')"
            )
            assert page.locator("#broadcastPrepWizardModal").is_hidden()

            # 8) 상단 '방송 준비 마법사' 버튼으로 수동 재실행 가능 확인 후 닫기
            page.evaluate("() => window.closeStudioControlModal()")
            page.wait_for_selector("#studioControlModal", state="hidden")
            page.click("#btnOpenPrepWizard")
            page.wait_for_selector("#broadcastPrepWizardModal", state="visible")
            page.click("#btnClosePrepWizard")
            page.wait_for_selector("#broadcastPrepWizardModal", state="hidden")

            # 9) 세션 완료 후에도 ①~④ 중 하나(카메라)가 미충족으로 바뀌면 방송 시작 클릭 시 해당 단계로 자동 재진입
            page.evaluate("() => window.toggleWebcam()")
            page.wait_for_function("() => !document.getElementById('btnWebcam')?.classList.contains('active')")
            page.evaluate("() => window.switchTab('tab-screen')")
            page.wait_for_selector("#studioControlModal", state="visible")
            page.click("#btnStartSimulcastRtmp")
            page.wait_for_selector("#broadcastPrepWizardModal", state="visible")
            page.wait_for_selector("#wizardStepPanel_1", state="visible")
            assert page.locator("#btnWizardNext").is_disabled()

            # 다른 방송 시작 진입점(startYouTubeDirectRtmp)도 동일하게 미충족 시 마법사로 게이팅됨을 확인
            page.click("#btnClosePrepWizard")
            page.wait_for_selector("#broadcastPrepWizardModal", state="hidden")
            page.evaluate("() => window.startYouTubeDirectRtmp()")
            page.wait_for_selector("#broadcastPrepWizardModal", state="visible")
            page.wait_for_selector("#wizardStepPanel_1", state="visible")

            _assert_no_errors(*errs, label="R1-R2-wizard")
        finally:
            context.close()
            browser.close()


# =====================================================================
# R2: 장면(Scene) 원클릭 프리셋 전환 & /<slug>/obs/overlay 반영 검증
# =====================================================================

def test_r2_scene_preset_buttons_sync_studio_and_overlay(tenant_server):
    with sync_playwright() as p:
        browser = _launch_e2e_browser(p)
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        studio_page = context.new_page()
        overlay_page = context.new_page()
        studio_errs = _attach_error_collectors(studio_page)
        overlay_errs = _attach_error_collectors(overlay_page)
        try:
            _login_and_open_studio(studio_page, tenant_server)
            ov_url = f"{tenant_server['base_url']}/{tenant_server['slug']}/obs/overlay?ov_token={tenant_server['ov_token']}"
            overlay_page.goto(ov_url, wait_until="domcontentloaded")
            overlay_page.wait_for_selector("#scenePresetPill", state="attached")

            cases = [
                ("waiting", "대기", "neon-dark", False, False),
                ("opening", "오프닝", "modern-white", True, True),
                ("showcase", "상품 소개", "neon-dark", True, False),
                ("closing", "마감 임박", "vivid-pink", True, True),
            ]
            for sid, label, theme, show_pinned, show_timer in cases:
                studio_page.click("#btnScenePresetPopover")
                studio_page.wait_for_selector("#scenePresetBar.open", state="visible")
                with studio_page.expect_response(
                    lambda r: r.url.endswith("/api/studio/scene") and r.request.method == "POST"
                ) as sc_resp:
                    studio_page.click(f"#btnScene_{sid}")
                assert sc_resp.value.status == 200

                studio_page.wait_for_function(
                    f"""() => {{
                        const pop = document.getElementById('scenePresetBar');
                        const btn = document.getElementById('btnScene_{sid}');
                        return btn?.classList.contains('active') && pop && !pop.classList.contains('open');
                    }}"""
                )
                assert label in studio_page.locator("#activeSceneBadge").inner_text()
                assert studio_page.locator("#themeSelect").input_value() == theme
                assert studio_page.locator("#togglePinnedQuick").is_checked() is show_pinned
                assert studio_page.locator("#toggleTimerQuick").is_checked() is show_timer

                # 오버레이(?ov_token=...)에 즉시 또는 폴링으로 반영 확인
                overlay_page.evaluate("() => { if (typeof fetchOverlayData === 'function') fetchOverlayData(); }")
                expected_pinned_js = "true" if show_pinned else "false"
                expected_timer_js = "true" if show_timer else "false"
                overlay_page.wait_for_function(
                    f"""() => {{
                        const pillOk = document.body.classList.contains('scene-{sid}') && (document.getElementById('scenePresetPillText')?.innerText || '').includes('{label}');
                        const card = document.getElementById('pinnedCard');
                        const pinnedVis = card ? getComputedStyle(card).display !== 'none' : false;
                        const timer = document.getElementById('timerBanner');
                        const timerVis = timer ? getComputedStyle(timer).display !== 'none' : false;
                        return pillOk && pinnedVis === {expected_pinned_js} && timerVis === {expected_timer_js};
                    }}"""
                )
                ov_state = overlay_page.evaluate(
                    """() => ({
                        bodyCls: document.body.className,
                        pill: document.getElementById('scenePresetPillText')?.innerText || '',
                        pinnedVisible: getComputedStyle(document.getElementById('pinnedCard')).display !== 'none',
                        timerVisible: getComputedStyle(document.getElementById('timerBanner')).display !== 'none',
                        tickerText: document.getElementById('tickerBar')?.innerText || ''
                    })"""
                )
                assert f"theme-{theme}" in ov_state["bodyCls"]
                assert label in ov_state["pill"]
                assert ov_state["pinnedVisible"] is show_pinned
                assert ov_state["timerVisible"] is show_timer
                assert len(ov_state["tickerText"].strip()) > 0

            _assert_no_errors(*studio_errs, label="R2-studio")
            _assert_no_errors(*overlay_errs, label="R2-overlay")
        finally:
            context.close()
            browser.close()


# =====================================================================
# R3: SFX 패드, BGM 덕킹 & 음원 관리 모달 업로드/삭제
# =====================================================================

def test_r3_sfx_bgm_ducking_and_audio_manager_modal(tenant_server):
    with sync_playwright() as p:
        browser = _launch_e2e_browser(p)
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        page = context.new_page()
        errs = _attach_error_collectors(page)
        try:
            _login_and_open_studio(page, tenant_server)
            page.click('[data-bc-tab-btn="directing"]')
            page.wait_for_selector("#sfxPadGrid [data-sound-slot='sfx_clap']")

            # 1) 1클릭 효과음 패드 클릭 및 BGM 볼륨/덕킹 체크박스 조작
            page.click("#sfxPadGrid [data-sound-slot='sfx_clap']")
            page.locator("#bgmVolumeSlider").fill("50")
            page.locator("#bgmVolumeSlider").dispatch_event("change")
            assert page.locator("#chkAutoDucking").is_checked()

            # 2) 브라우저 내 AutoDuckingEngine 실시간 감쇠 및 복귀 검증
            duck_res = page.evaluate(
                """() => {
                    const mixer = window.StudioAudioMixer;
                    mixer.setBgmVolume(0.5, false);
                    mixer.setDuckingEnabled(true, false);
                    const t0 = 10000;
                    const idle = mixer.updateSpeechLevelDb(-60, t0);
                    const duckStart = mixer.updateSpeechLevelDb(-15, t0 + 50);
                    const duckSettled = mixer.updateSpeechLevelDb(-15, t0 + 250);
                    const badgeDucked = document.getElementById('duckingStatusBadge')?.innerText || '';
                    mixer.updateSpeechLevelDb(-60, t0 + 2000);
                    const recovered = mixer.updateSpeechLevelDb(-60, t0 + 2700);
                    const badgeIdle = document.getElementById('duckingStatusBadge')?.innerText || '';
                    return { idle, duckStart, duckSettled, badgeDucked, recovered, badgeIdle };
                }"""
            )
            assert duck_res["idle"]["isDucked"] is False
            assert duck_res["duckSettled"]["isDucked"] is True
            assert duck_res["duckSettled"]["gain"] < duck_res["idle"]["baseVolume"]
            assert "감소" in duck_res["badgeDucked"] or "발화" in duck_res["badgeDucked"]
            assert duck_res["recovered"]["isDucked"] is False
            assert duck_res["recovered"]["gain"] == pytest.approx(0.5, abs=1e-3)

            # 3) #audioManagerModal 열기 -> 작은따옴표(') 포함 라벨 업로드 -> [🔄 교체] 버튼 클릭/교체 -> 삭제
            page.click("#btnOpenAudioManagerModal")
            page.wait_for_selector("#audioManagerModal", state="visible")

            wav_bytes = studio_assist_core.generate_builtin_wav_bytes("sfx_order_thanks")
            quote_label = "라이브'박수"
            page.set_input_files(
                "#audioUploadFileInput",
                {"name": "e2e_custom.wav", "mimeType": "audio/wav", "buffer": wav_bytes},
            )
            page.fill("#audioUploadLabelInput", quote_label)
            with page.expect_response(
                lambda r: r.url.endswith("/api/studio/audio/upload") and r.request.method == "POST"
            ) as up_resp:
                page.click("#btnSubmitAudioUpload")
            assert up_resp.value.status == 201
            page.wait_for_function(
                """(lbl) => {
                    const lib = document.getElementById('audioLibraryList')?.innerText || '';
                    const pad = document.getElementById('sfxPadGrid')?.innerText || '';
                    return lib.includes(lbl) && pad.includes(lbl);
                }""",
                arg=quote_label,
            )

            # [🔄 교체] 버튼 클릭 시 따옴표(') 포함 라벨이 JS SyntaxError 없이 폼에 바인딩되고 교체(200) 완료됨을 검증
            replace_row = page.locator("#audioLibraryList .ax-audio-lib-row", has_text=quote_label)
            with page.expect_file_chooser() as fc_info:
                replace_row.locator("button[data-audio-action='replace']").click()
            wav_rep = studio_assist_core.generate_builtin_wav_bytes("sfx_clap")
            fc_info.value.set_files(
                {"name": "e2e_replaced.wav", "mimeType": "audio/wav", "buffer": wav_rep}
            )
            assert page.locator("#audioUploadLabelInput").input_value() == quote_label
            with page.expect_response(
                lambda r: r.url.endswith("/api/studio/audio/upload") and r.request.method == "POST"
            ) as rep_resp:
                page.click("#btnSubmitAudioUpload")
            assert rep_resp.value.status == 200
            page.wait_for_function(
                "() => (document.getElementById('audioLibraryList')?.innerText || '').includes('e2e_replaced.wav')"
            )

            page.once("dialog", lambda d: d.accept())
            with page.expect_response(
                lambda r: "/api/studio/audio/" in r.url and r.request.method == "DELETE"
            ) as del_resp:
                page.locator(
                    "#audioLibraryList .ax-audio-lib-row",
                    has_text=quote_label,
                ).locator("button:has-text('삭제')").click()
            assert del_resp.value.status == 200
            page.wait_for_function(
                "(lbl) => !(document.getElementById('audioLibraryList')?.innerText || '').includes(lbl)",
                arg=quote_label,
            )

            page.click("#audioManagerModal button:has-text('닫기')")
            _assert_no_errors(*errs, label="R3")
        finally:
            context.close()
            browser.close()


# =====================================================================
# R4: 10초 리허설 녹화/재생 & 9:16 하이라이트 클립 다운로드 + 서버 보관함
# =====================================================================

def test_r4_rehearsal_recording_and_vertical_clip_archive_e2e(tenant_server):
    with database.tenant_obs_db_context(tenant_server["tenant"]["obs_db_path"], tenant_slug=tenant_server["slug"]):
        studio_assist_core.save_payment_account(
            bank_name="국민은행",
            account_number="123456-01-789012",
            account_holder="홍길동",
            guide_text="",
        )

    with sync_playwright() as p:
        browser = _launch_e2e_browser(p)
        context = browser.new_context(viewport={"width": 1440, "height": 900}, accept_downloads=True)
        page = context.new_page()
        errs = _attach_error_collectors(page)
        try:
            _login_and_open_studio(page, tenant_server)

            # 1) 마법사 열기 -> Step 1(웹캠)·Step 2(마이크) 통과 -> Step 5 내장 10초 리허설 녹화/재생/다운로드 확인
            page.click("#btnOpenPrepWizard")
            page.wait_for_selector("#broadcastPrepWizardModal", state="visible")
            _satisfy_step1_camera(page)
            page.click("#btnWizardNext")
            page.wait_for_selector("#wizardStepPanel_2", state="visible")
            _satisfy_step2_mic(page)
            # Step 3(핀 상품) & Step 4(입금 계좌)가 이미 충족되어 있으므로 Step 5로 이동
            page.click("#wizardStepTab_5")
            page.wait_for_selector("#wizardStepPanel_5", state="visible")

            page.click("#btnStartRehearsal")
            page.wait_for_timeout(1200)
            page.click("#btnStopRehearsal")
            page.wait_for_function(
                """() => {
                    const v = document.getElementById('rehearsalPlaybackVideo');
                    const dl = document.getElementById('btnDownloadRehearsal');
                    return v && v.src && v.src.startsWith('blob:') && dl && !dl.disabled;
                }""",
                timeout=15000,
            )
            with page.expect_download() as reh_dl:
                page.click("#btnDownloadRehearsal")
            assert reh_dl.value.suggested_filename.startswith("golabang_rehearsal_")
            assert os.path.getsize(reh_dl.value.path()) > 0
            page.click("#btnClosePrepWizard")
            page.wait_for_selector("#broadcastPrepWizardModal", state="hidden")

            # 2) 라이브 9:16 하이라이트 클립 저장 -> 브라우저 즉시 다운로드 + POST /api/studio/clips(201)
            page.evaluate("() => window.switchTab('tab-screen')")
            page.wait_for_selector("#studioControlModal", state="visible")
            with page.expect_download(timeout=20000) as clip_dl:
                with page.expect_response(
                    lambda r: r.url.endswith("/api/studio/clips") and r.request.method == "POST",
                    timeout=20000,
                ) as clip_up:
                    page.click("#btnSaveHighlightClip")
            assert clip_dl.value.suggested_filename.startswith("golabang_clip_")
            assert os.path.getsize(clip_dl.value.path()) > 0
            assert clip_up.value.status == 201
            clip_json = clip_up.value.json()
            assert (clip_json.get("clip") or {}).get("file_size", 0) > 0

            # 3) #clipArchiveModal 목록 조회 및 서버 재다운로드 링크 확인
            page.click("#btnOpenClipArchiveModal")
            page.wait_for_selector("#clipArchiveModal", state="visible")
            page.wait_for_function(
                "() => document.querySelectorAll('#clipArchiveList .ax-clip-archive-row').length >= 1"
            )
            archive_text = page.locator("#clipArchiveList").inner_text()
            assert "9:16 (720×1280)" in archive_text
            dl_href = page.locator("#clipArchiveList .ax-clip-archive-row a[download]").first.get_attribute("href")
            assert dl_href and "/api/studio/clips/" in dl_href

            _assert_no_errors(*errs, label="R4")
        finally:
            context.close()
            browser.close()


# =====================================================================
# R5: 모바일 호스트(/host/mobile) 실시간 채팅 1줄 팁 배지, 팝업 & 레이아웃 불변성
# =====================================================================

def test_r5_mobile_host_chat_tip_badge_popup_and_layout_invariant(tenant_server):
    slug = tenant_server["slug"]
    obs_db_path = tenant_server["tenant"]["obs_db_path"]

    # 사이즈(M/L) 질문 버스트 시드
    with database.tenant_obs_db_context(obs_db_path, tenant_slug=slug):
        database.save_chat("YOUTUBE", "구매자1", "1번 상품 M 사이즈 품이 어떤가요?", category="CHAT", dedup_window_sec=0)
        database.save_chat("YOUTUBE", "구매자2", "L 사이즈랑 M 사이즈 기장 차이 궁금해요", category="CHAT", dedup_window_sec=0)
        database.save_chat("TIKTOK", "구매자3", "키 166인데 M 맞을까요?", category="CHAT", dedup_window_sec=0)

    with sync_playwright() as p:
        browser = _launch_e2e_browser(p)
        context = browser.new_context(viewport={"width": 390, "height": 844}, has_touch=True)
        page = context.new_page()
        errs = _attach_error_collectors(page)
        try:
            security_core.rate_limiter._hits.clear()
            page.goto(f"{tenant_server['base_url']}/auth/login", wait_until="domcontentloaded")
            page.fill('input[name="login_id"], #login_id', tenant_server["username"])
            page.fill('input[name="password"], #password', tenant_server["password"])
            with page.expect_navigation(wait_until="domcontentloaded"):
                page.click('button[type="submit"]')

            page.goto(f"{tenant_server['base_url']}/{slug}/obs/host/mobile", wait_until="domcontentloaded")
            page.wait_for_selector("#mobileHostShell")

            # 1) #mobileHostChatTipBadge 자동 표시 대기 및 한국어 1줄 팁 확인
            page.wait_for_selector("#mobileHostChatTipBadge", state="visible", timeout=10000)
            tip_text = page.locator("#mobileHostChatTipText").inner_text()
            assert "사이즈" in tip_text

            # 2) #mobileHostCamHint 와 비중첩 및 2/3 : 1/3 레이아웃 불변성 검증
            page.evaluate(
                """() => {
                    if (navigator.mediaDevices && navigator.mediaDevices.getUserMedia) {
                        Object.defineProperty(navigator.mediaDevices, 'getUserMedia', {
                            configurable: true,
                            value: () => Promise.reject(new DOMException('No device', 'NotFoundError'))
                        });
                    }
                }"""
            )
            page.click("#btnMobileHostCamToggle")
            page.wait_for_selector("#mobileHostCamHint", state="visible")

            layout = page.evaluate(
                """() => {
                    const vh = window.innerHeight;
                    const vw = window.innerWidth;
                    const vSec = document.getElementById('mobileHostVideoSection');
                    const bSec = document.getElementById('mobileHostBottomSection');
                    const tip = document.getElementById('mobileHostChatTipBadge').getBoundingClientRect();
                    const camHint = document.getElementById('mobileHostCamHint').getBoundingClientRect();
                    const overlap = !(tip.right <= camHint.left || tip.left >= camHint.right || tip.bottom <= camHint.top || tip.top >= camHint.bottom);
                    return {
                        scrollHeight: document.documentElement.scrollHeight,
                        scrollWidth: document.documentElement.scrollWidth,
                        innerHeight: vh,
                        innerWidth: vw,
                        videoRatio: vSec.getBoundingClientRect().height / vh,
                        bottomRatio: bSec.getBoundingClientRect().height / vh,
                        overlap
                    };
                }"""
            )
            assert layout["scrollHeight"] <= layout["innerHeight"]
            assert layout["scrollWidth"] <= layout["innerWidth"]
            assert 0.63 <= layout["videoRatio"] <= 0.70
            assert 0.30 <= layout["bottomRatio"] <= 0.37
            assert layout["overlap"] is False, f"#mobileHostChatTipBadge 와 #mobileHostCamHint 겹침 발생: {layout}"

            # 3) #hostPromptModal 열기 -> #mobilePromptChatTipBox 팁 표시 확인 후 닫기
            page.click("#btnOpenHostPromptPopup")
            page.wait_for_selector("#hostPromptModal", state="visible")
            prompt_tip_text = page.locator("#mobilePromptChatTipBox").inner_text()
            assert "사이즈" in prompt_tip_text
            page.click("#btnCloseHostPromptPopup")
            page.wait_for_selector("#hostPromptModal", state="hidden")

            # 4) 배지 닫기 버튼(#btnDismissMobileChatTip) 클릭 시 깔끔히 숨김
            page.click("#btnDismissMobileChatTip")
            page.wait_for_selector("#mobileHostChatTipBadge", state="hidden")

            _assert_no_errors(*errs, label="R5-mobile")
        finally:
            context.close()
            browser.close()
