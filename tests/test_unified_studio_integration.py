# -*- coding: utf-8 -*-
"""
통합 웹방송관제탑 · OBS 스튜디오 백엔드 라우팅, 테넌트 격리, GNB/포털 통합 및 DOM 계약 검증.
"""

import os
import re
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
import tenant_core
import tenant_provisioning
import tenant_runtime


@pytest.fixture
def isolated_env(monkeypatch):
    tmp_dir = tempfile.mkdtemp(prefix="unified_studio_int_")
    obs_db_path = os.path.join(tmp_dir, "live_commerce.db")
    mall_db_path = os.path.join(tmp_dir, "shopping_mall.db")

    monkeypatch.setattr(database, "DB_PATH", obs_db_path)
    database.init_db(reset=True, db_path=obs_db_path)
    database.ensure_default_studio_admin()

    admin_res = database.create_studio_user_by_admin(
        username="unified_admin",
        email="unified_admin@example.com",
        password="AdminPassword123!",
        display_name="통합관리자",
        role="ADMIN",
        status="APPROVED",
    )
    assert admin_res.get("ok"), admin_res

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
    try:
        yield {
            "tmp_dir": tmp_dir,
            "admin_user": database.get_studio_user_by_id(admin_res["user_id"]),
        }
    finally:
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


def test_live_studio_reserved_slug_protected(isolated_env):
    assert "live-studio" in tenant_core.RESERVED_SLUGS
    ok, msg = tenant_core.validate_tenant_slug("live-studio")
    assert not ok
    assert msg


@pytest.mark.parametrize(
    ("path", "expected_entry_mode"),
    [
        ("/live-studio", "unified"),
        ("/broadcast", "broadcast"),
        ("/overlay/studio", "obs"),
        ("/studio", "obs"),
        ("/obs-studio", "obs"),
    ],
)
def test_admin_unified_routes_render_200_without_redirect_loop(isolated_env, path, expected_entry_mode):
    client = live_commerce_server.app.test_client()

    # 비로그인 상태에서는 로그인 페이지로 리다이렉트(302)되어야 함
    unauth = client.get(path, follow_redirects=False)
    assert unauth.status_code == 302
    assert "/auth/login" in (unauth.headers.get("Location") or "")

    # 관리자 로그인 세션으로 접속 시 리다이렉트 없이 HTTP 200 직접 응답
    _set_studio_session(client, isolated_env["admin_user"])
    resp = client.get(path, follow_redirects=False)
    assert resp.status_code == 200, f"{path} returned {resp.status_code}"
    html = resp.get_data(as_text=True)
    assert "<title>웹방송 관제탑 · OBS 스튜디오 | Live Bridge</title>" in html
    assert f'data-entry-mode="{expected_entry_mode}"' in html
    assert 'id="unifiedWorkspace"' in html


def test_tenant_unified_routes_and_legacy_302_redirect(isolated_env):
    tenant_user = _create_approved_tenant("hana-live", "hana_owner", isolated_env["tmp_dir"])
    client = live_commerce_server.app.test_client()
    _set_studio_session(client, tenant_user)

    # 1. 승인된 분양 회원이 루트 통합/기존 경로 접근 시 /<slug>/obs/...로 쿼리스트링 유지 302 리다이렉트
    redirect_cases = [
        ("/live-studio?mode=window", "/hana-live/obs/live-studio?mode=window"),
        ("/broadcast?mode=window", "/hana-live/obs/broadcast?mode=window"),
        ("/overlay/studio", "/hana-live/obs/studio"),
        ("/studio", "/hana-live/obs/studio"),
        ("/obs-studio", "/hana-live/obs/obs-studio"),
    ]
    for src_path, expected_suffix in redirect_cases:
        resp = client.get(src_path, follow_redirects=False)
        assert resp.status_code == 302, f"{src_path} -> {resp.status_code}"
        assert (resp.headers.get("Location") or "").endswith(expected_suffix)

    # 2. 테넌트 전용 통합 경로 200 OK 및 테넌트 심·아이프레임 경로 확인
    for tenant_path, expected_mode in [
        ("/hana-live/obs/live-studio", "unified"),
        ("/hana-live/obs/broadcast", "broadcast"),
        ("/hana-live/obs/studio", "obs"),
        ("/hana-live/obs/obs-studio", "obs"),
    ]:
        r = client.get(tenant_path, follow_redirects=False)
        assert r.status_code == 200, f"{tenant_path} -> {r.status_code}"
        html = r.get_data(as_text=True)
        assert f'data-entry-mode="{expected_mode}"' in html
        assert '<meta name="obs-base-url" content="/hana-live/obs">' in html
        assert "window.__OBS_BASE_URL__=b" in html
        assert 'src="/hana-live/obs/overlay?mode=monitor"' in html
        assert 'href="/hana-live/mall/live"' in html


def test_unified_studio_dom_contract_no_duplicates_and_korean_labels(isolated_env):
    client = live_commerce_server.app.test_client()
    _set_studio_session(client, isolated_env["admin_user"])

    resp = client.get("/live-studio")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)

    # 필수 통합 구조 및 SPEC §5.3 필수 DOM ID 전체 존재 검증
    required_ids = [
        "unifiedStudioShell",
        "unifiedHeader",
        "beginnerGuideBar",
        "mobilePaneTabs",
        "unifiedWorkspace",
        "panelBroadcastTower",
        "workspaceResizer",
        "panelObsStudio",
        "fullscreenToggleBtn",
        "studioCloudMallLink",
        "btnLocalAgentZeroTrafficBadge",
        "btnStartNewBroadcast",
        "btnOpenBroadcastHistory",
        "historyCountBadge",
        "headerSimulcastBtnLabel",
        "statTotalChats",
        "statTotalOrders",
        "statTotalQuestions",
        "statTotalStock",
        "statYoutubeMembers",
        "chatStreamList",
        "liveChatMessageInput",
        "btnSendLiveChat",
        "pdCueInput",
        "pdCuePriority",
        "btnSendPDCue",
        "lotteryModal",
        "broadcastYtMembersModal",
        "studioControlModal",
        "btnCloseStudioControlModal",
        "tabBtnMonitoring",
        "viewportBox",
        "overlayIframe",
        "monitorVideo",
        "monitorStreamImg",
        "monitorVdoIframe",
        "dualCamMultiviewDock",
        "camQuickControlStrip",
        "dualCamControlsWrap",
        "btnCamLayout_single",
        "btnCamLayout_pip",
        "btnCamLayout_split_v",
        "btnCamLayout_split_h",
        "pipPositionConfigRow",
        "pipPositionSelect",
        "dualCamPreviewGrid",
        "multiviewCardCam1",
        "multiviewCardCam2",
        "monitorWorkspaceRow",
        "btnWebcam",
        "btnMobileCam",
        "qrModal",
        "vdoNinjaModal",
        "productSelect",
        "visualProductPickerList",
        "selectedProductStockCard",
        "stockCardTotalTag",
        "stockCardOptionsList",
        "togglePinnedQuick",
        "toggleAutoPin",
        "obsQuickOverlayBar",
        "btnQuickProductPicker",
        "quickSelectedProductLabel",
        "quickProductPickerModal",
        "quickProductSearchInput",
        "quickProductPickerGrid",
        "btnCloseQuickProductPicker",
        "toggleProductQuick",
        "productQuickStatusBadge",
        "toggleTickerQuick",
        "tickerQuickStatusBadge",
        "tickerInput",
        "toggleTicker",
        "themeSelect",
        "productPosSelect",
        "ytChannelInput",
        "ytStreamKeyInput",
        "btnStartSimulcastRtmp",
        "btnStopSimulcastRtmp",
    ]
    for dom_id in required_ids:
        assert f'id="{dom_id}"' in html, f"필수 DOM ID 누락: #{dom_id}"

    # 제거·단일화된 중복 ID 미존재 확인
    removed_duplicate_ids = [
        "btnTopSwitchCam1",
        "btnTopSwitchCam2",
        "btnShowPinnedLive",
        "btnHidePinnedLive",
        "togglePinnedBottomQuick",
        "pinProductSelect",
        "broadcastYtMembersBar",
        "stockQuickList",
        "productScaleSliderTab2",
        "monAudioGainSlider",
    ]
    for dup_id in removed_duplicate_ids:
        assert f'id="{dup_id}"' not in html, f"제거 대상 중복 ID가 남아 있음: #{dup_id}"

    # 외부 CSS/JS 모듈 연결 확인
    assert "/static/css/unified_studio.css" in html
    # 카메라 제어 바가 미리보기 작업 행 상단에 배치되었는지 확인
    strip_idx = html.index('id="camQuickControlStrip"')
    controls_idx = html.index('id="dualCamControlsWrap"')
    ws_idx = html.index('id="monitorWorkspaceRow"')
    dock_idx = html.index('id="dualCamMultiviewDock"')
    assert strip_idx < controls_idx < ws_idx < dock_idx
    assert "/static/js/unified_studio_shell.js" in html
    assert "/static/js/unified_studio_broadcast.js" in html
    assert "/static/js/unified_studio_obs.js" in html

    # 한국어 UI 표기 및 구 영문 UI 미노출 확인
    for ko_text in (
        "통합 방송실",
        "실시간 송출 미리보기",
        "송출·카메라",
        "상품·타이머",
        "자막·디자인",
        "방송 진단",
        "선택 시 바로 화면 표시",
    ):
        assert ko_text in html, f"필수 한국어 UI 문구 누락: {ko_text}"

    for legacy_en in ("Live Output Preview", "MAIN: CAM 1", "Auto-Pin", "Bit-Exact"):
        assert legacy_en not in html, f"구 영문 라벨 잔존: {legacy_en}"

    # #studioControlModal 구조·초기 중립 상태·CSS 계약(z-index: 19000, max-width: 780px, max-height: 82vh) 검증
    panel_obs_start = html.index('id="panelObsStudio"')
    modal_start = html.index('id="studioControlModal"')
    tab_scroll_idx = html.index('class="obs-tab-scroll"')
    tab_screen_idx = html.index('id="tab-screen"')
    tab_widgets_idx = html.index('id="tab-widgets"')
    tab_ticker_idx = html.index('id="tab-ticker"')
    tab_monitoring_idx = html.index('id="tab-monitoring"')
    assert panel_obs_start < modal_start < tab_scroll_idx < tab_screen_idx < tab_widgets_idx < tab_ticker_idx < tab_monitoring_idx

    modal_tag_match = re.search(r'<div[^>]*id="studioControlModal"[^>]*>', html)
    assert modal_tag_match, "#studioControlModal 태그를 찾을 수 없음"
    modal_tag = modal_tag_match.group(0)
    assert 'role="dialog"' in modal_tag
    assert 'aria-modal="true"' in modal_tag
    assert 'aria-hidden="true"' in modal_tag

    aside_match = re.search(r'<aside class="controls-pane">(.*?)</aside>', html, re.S)
    assert aside_match, ".controls-pane 마크업 누락"
    aside_html = aside_match.group(1)
    bottom_btns = re.findall(r'<button[^>]*class="([^"]*)"[^>]*>', aside_html)
    assert len(bottom_btns) == 4, f"하단 .controls-pane 탭 버튼 수 불일치: {len(bottom_btns)}"
    for btn_cls in bottom_btns:
        assert "active" not in btn_cls.split(), f"초기 하단 탭 버튼에 .active 잔존: {btn_cls}"
    assert 'class="tab-content" id="tab-screen"' in html, "초기 #tab-screen 에 .active 가 남아 있음"

    css_path = os.path.join(ROOT_DIR, "static", "css", "unified_studio.css")
    with open(css_path, "r", encoding="utf-8") as f:
        css_text = f.read()
    modal_backdrop_match = re.search(r'\.studio-control-modal-backdrop\s*\{([^}]*)\}', css_text)
    assert modal_backdrop_match, ".studio-control-modal-backdrop CSS 누락"
    assert "z-index: 19000" in modal_backdrop_match.group(1)
    modal_card_match = re.search(r'\.studio-control-modal-card\s*\{([^}]*)\}', css_text)
    assert modal_card_match, ".studio-control-modal-card CSS 누락"
    assert "max-width: 780px" in modal_card_match.group(1)
    assert "max-height: 82vh" in modal_card_match.group(1)


def test_gnb_and_portal_consolidated_while_preserving_monitor_layout(isolated_env):
    client = live_commerce_server.app.test_client()
    _set_studio_session(client, isolated_env["admin_user"])

    portal_resp = client.get("/portal")
    assert portal_resp.status_code == 200
    portal_html = portal_resp.get_data(as_text=True)

    # GNB 단일 메뉴 확인 (중복 분리 메뉴 제거)
    assert re.search(
        r'href="/live-studio"[^>]*class="nav-item[^"]*"[^>]*>\s*📡 통합 방송·OBS 스튜디오',
        portal_html,
    )
    assert "🖥️ OBS 오버레이" not in portal_html
    assert "📡 웹방송 관제탑" not in portal_html

    # 포털 서비스 카드 단일 통합 확인
    assert "통합 방송·OBS 스튜디오" in portal_html
    assert 'href="/live-studio" class="service-card"' in portal_html
    assert "OBS 오버레이 스튜디오" not in portal_html

    # 다중 모니터 배치 패널(#monitorLayoutPanel) 및 3-프로그램 셀렉트 보존 확인
    for monitor_id in (
        "monitorLayoutPanel",
        "selectMonitorObsStudio",
        "selectMonitorBroadcastChat",
        "selectMonitorHostPrompter",
    ):
        assert f'id="{monitor_id}"' in portal_html


def test_tenant_mobile_host_camera_frame_connects_to_studio(isolated_env):
    tenant_user = _create_approved_tenant("cam-live", "cam_owner", isolated_env["tmp_dir"])
    client = live_commerce_server.app.test_client()
    _set_studio_session(client, tenant_user)

    # 1. /<slug>/obs/live-studio HTML의 멀티뷰 img src에 테넌트 프리픽스 포함 확인
    studio_resp = client.get("/cam-live/obs/live-studio")
    assert studio_resp.status_code == 200
    studio_html = studio_resp.get_data(as_text=True)
    assert 'id="cam1MultiviewImg" src="/cam-live/obs/api/camera/latest-frame?cam=1"' in studio_html
    assert 'id="cam2MultiviewImg" src="/cam-live/obs/api/camera/latest-frame?cam=2"' in studio_html

    # 2. 모바일 호스트가 /<slug>/obs/api/camera/frame으로 프레임 업로드
    dummy_jpeg = b"\xff\xd8\xff\xe0TENANT_CAM1_FRAME\xff\xd9"
    upload_resp = client.post(
        "/cam-live/obs/api/camera/frame?cam=1&seq=1",
        data=dummy_jpeg,
        content_type="image/jpeg",
    )
    assert upload_resp.status_code == 200

    # 3. /<slug>/obs/api/camera/host-info에서 cam1_active=True 확인
    info_resp = client.get("/cam-live/obs/api/camera/host-info")
    assert info_resp.status_code == 200
    info_data = info_resp.get_json()
    assert info_data["cam1_active"] is True

    # 4. /<slug>/obs/api/camera/latest-frame?cam=1에서 업로드한 프레임 조회 확인
    frame_resp = client.get("/cam-live/obs/api/camera/latest-frame?cam=1")
    assert frame_resp.status_code == 200
    assert frame_resp.data == dummy_jpeg

    # 5. /<slug>/obs/api/host/broadcast-frame.jpg 정상 JPEG 응답 확인
    bcast_resp = client.get("/cam-live/obs/api/host/broadcast-frame.jpg")
    assert bcast_resp.status_code == 200
    assert bcast_resp.data.startswith(b"\xff\xd8\xff")
