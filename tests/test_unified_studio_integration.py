# -*- coding: utf-8 -*-
"""
통합 웹방송관제탑 · OBS 스튜디오 백엔드 라우팅, 테넌트 격리, GNB/포털 통합 및 DOM 계약 검증.
"""

import math
import os
import re
import shutil
import struct
import subprocess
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
import studio_assist_core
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
        "btnScenePresetPopover",
        "scenePresetBar",
        "activeSceneBadge",
        "btnSceneClearAllOverlays",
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
        "beginnerGuideBar",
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
        r'href="/live-studio"[^>]*class="nav-item[^"]*"[^>]*>\s*📡 OBS 스튜디오',
        portal_html,
    )
    assert "🌐 홍보 홈" not in portal_html
    assert "🏢 메인 포털" not in portal_html
    assert "🖥️ OBS 오버레이" not in portal_html
    assert "📡 웹방송 관제탑" not in portal_html

    # 포털 서비스 카드 단일 통합 확인
    assert "통합 방송·OBS 스튜디오" in portal_html
    assert 'href="/live-studio" class="service-card"' in portal_html
    assert "OBS 오버레이 스튜디오" not in portal_html

    # 다중 모니터 배치 패널(#monitorLayoutPanel) 및 2-프로그램 셀렉트/배지 보존 확인
    for monitor_id in (
        "monitorLayoutPanel",
        "selectMonitorUnifiedStudio",
        "badgeUnifiedStudio",
        "selectMonitorHostPrompter",
        "badgeHostPrompter",
    ):
        assert f'id="{monitor_id}"' in portal_html

    for legacy_id in ("selectMonitorObsStudio", "selectMonitorBroadcastChat"):
        assert f'id="{legacy_id}"' not in portal_html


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


def _extract_csrf_meta(html: str) -> str:
    m = re.search(r'<meta\s+name="csrf-token"\s+content="([^"]+)"', html)
    return m.group(1) if m else ""


def test_monitor_layout_api_legacy_db_migration_and_validation(isolated_env):
    client = live_commerce_server.app.test_client()
    admin_user = isolated_env["admin_user"]
    _set_studio_session(client, admin_user)
    state_key = f"portal_monitor_layout_u{admin_user['id']}"

    # 1. 초기 기본 레이아웃은 2창 구조(unified_studio, host_prompter) 반환
    r_init = client.get("/api/portal/monitor-layout")
    assert r_init.status_code == 200
    init_layout = r_init.get_json()["layout"]
    assert init_layout["configured"] is False
    assert set(init_layout["assignments"].keys()) == {"unified_studio", "host_prompter"}
    assert init_layout["assignments"]["unified_studio"] == "unassigned"
    assert init_layout["assignments"]["host_prompter"] == "unassigned"

    # 2. DB에 구버전 obs_studio + broadcast_chat + host_prompter 저장 시 obs_studio 우선으로 unified_studio 마이그레이션
    database.set_overlay_state(
        state_key,
        {
            "configured": True,
            "monitors": [
                {"key": "mon_obs|0,0,1920x1080|P#0", "index": 0, "width": 1920, "height": 1080, "left": 0, "top": 0},
                {"key": "corrupt_monitor_without_dimensions"},
            ],
            "assignments": {
                "obs_studio": "mon_obs|0,0,1920x1080|P#0",
                "broadcast_chat": "mon_chat|1920,0,2560x1440|S#0",
                "host_prompter": "mon_host|4480,0,1920x1080|S#0",
            },
            "updated_at": "2026-12-20 12:00:00",
        },
    )
    r_mig1 = client.get("/api/portal/monitor-layout")
    assert r_mig1.status_code == 200
    l1 = r_mig1.get_json()["layout"]
    assert len(l1["monitors"]) == 1  # 손상된 모니터 엔트리는 안전하게 제거
    assert set(l1["assignments"].keys()) == {"unified_studio", "host_prompter"}
    assert l1["assignments"]["unified_studio"] == "mon_obs|0,0,1920x1080|P#0"
    assert l1["assignments"]["host_prompter"] == "mon_host|4480,0,1920x1080|S#0"

    # 3. obs_studio가 unassigned이거나 손상(invalid)된 경우 broadcast_chat으로 폴백
    for bad_obs in ("unassigned", 12345, {"monitorKey": ""}):
        database.set_overlay_state(
            state_key,
            {
                "configured": True,
                "monitors": [],
                "assignments": {
                    "obs_studio": bad_obs,
                    "broadcast_chat": "mon_chat|1920,0,2560x1440|S#0",
                    "host_prompter": "unassigned",
                },
            },
        )
        r_fb = client.get("/api/portal/monitor-layout")
        assert r_fb.status_code == 200
        fb_assign = r_fb.get_json()["layout"]["assignments"]
        assert set(fb_assign.keys()) == {"unified_studio", "host_prompter"}
        assert fb_assign["unified_studio"] == "mon_chat|1920,0,2560x1440|S#0"

    # 4. 명시적 unified_studio: "unassigned"가 있는 경우 구버전 obs_studio로 덮어쓰지 않고 보존
    database.set_overlay_state(
        state_key,
        {
            "configured": True,
            "monitors": [],
            "assignments": {
                "unified_studio": "unassigned",
                "obs_studio": "mon_obs|0,0,1920x1080|P#0",
                "host_prompter": "unassigned",
            },
        },
    )
    r_pres = client.get("/api/portal/monitor-layout")
    assert r_pres.status_code == 200
    assert r_pres.get_json()["layout"]["assignments"]["unified_studio"] == "unassigned"

    # 5. POST /api/portal/monitor-layout 검증: CSRF, 구버전 키 호환 저장, 구버전 키 오입력 시 400
    portal_html = client.get("/portal").get_data(as_text=True)
    csrf_token = _extract_csrf_meta(portal_html)
    assert csrf_token
    headers = {"X-CSRF-Token": csrf_token}

    # 5-a. 구버전 키 POST 시 2창 키로 정규화 저장
    r_post_legacy = client.post(
        "/api/portal/monitor-layout",
        headers=headers,
        json={
            "monitors": [{"key": "mon_a|0,0,1920x1080|P#0", "index": 0, "width": 1920, "height": 1080, "left": 0, "top": 0}],
            "assignments": {
                "obs_studio": "unassigned",
                "broadcast_chat": "mon_a|0,0,1920x1080|P#0",
                "host_prompter": "unassigned",
            },
        },
    )
    assert r_post_legacy.status_code == 200
    saved_legacy = r_post_legacy.get_json()["layout"]["assignments"]
    assert set(saved_legacy.keys()) == {"unified_studio", "host_prompter"}
    assert saved_legacy["unified_studio"] == "mon_a|0,0,1920x1080|P#0"

    # 5-b. 구버전 키에 잘못된 값이 들어가면 unified_studio가 정상이어도 400 거부
    r_post_bad_legacy = client.post(
        "/api/portal/monitor-layout",
        headers=headers,
        json={
            "monitors": [],
            "assignments": {
                "unified_studio": "unassigned",
                "obs_studio": 99999,
                "host_prompter": "unassigned",
            },
        },
    )
    assert r_post_bad_legacy.status_code == 400

    # 5-c. 허용되지 않은 키 -> 400, CSRF 누락 -> 403
    assert client.post(
        "/api/portal/monitor-layout",
        headers=headers,
        json={"monitors": [], "assignments": {"unknown_app": "m1"}},
    ).status_code == 400
    assert client.post(
        "/api/portal/monitor-layout",
        json={"monitors": [], "assignments": {"unified_studio": "unassigned", "host_prompter": "unassigned"}},
    ).status_code == 403


def test_portal_astryx_bento_contract_admin_and_tenant(isolated_env, monkeypatch):
    # 1. 정적 템플릿 계약: light_theme.css 미포함, 본문 max-height+overflow-y:auto/scroll 부재, header.html 무결성
    portal_tpl_path = os.path.join(ROOT_DIR, "templates", "main_portal.html")
    with open(portal_tpl_path, "r", encoding="utf-8") as f:
        portal_tpl = f.read()
    assert "light_theme.css" not in portal_tpl.split("{% include 'components/header.html' %}")[0]
    assert not re.search(r"max-height\s*:[^;]+;[^}]*overflow-y\s*:\s*(?:auto|scroll)", portal_tpl, re.IGNORECASE | re.DOTALL)
    assert not re.search(r"overflow-y\s*:\s*(?:auto|scroll)[^}]*;[^}]*max-height\s*:", portal_tpl, re.IGNORECASE | re.DOTALL)

    # 상품 1건 + 최근 주문 1건 시드 (임시 DB만 사용, 엑셀/쇼핑몰 동기화 무효화)
    monkeypatch.setattr(database, "sync_to_shopping_mall", lambda *a, **kw: True)
    monkeypatch.setattr(database, "export_orders_to_excel", lambda *a, **kw: True)
    database.add_product(
        {
            "num": 1,
            "name": "Astryx 테스트 캐시미어 니트",
            "price": 49000,
            "consumer_price": 69000,
            "options": [{"color": "인디고", "size": "F", "stock": 15}],
        }
    )
    database.create_order(
        {
            "platform": "YOUTUBE",
            "buyer_name": "김테스터",
            "item_name": "1번 Astryx 테스트 캐시미어 니트",
            "color": "인디고",
            "size": "F",
            "quantity": 2,
            "unit_price": 49000,
            "status": "CONFIRMED",
        }
    )

    # 2. ADMIN 세션 (/portal): 4 KPI, 6개 서비스 카드, /live-studio & /host 경로, 하단 상품/주문 퀵뷰
    admin_client = live_commerce_server.app.test_client()
    _set_studio_session(admin_client, isolated_env["admin_user"])
    r_admin = admin_client.get("/portal")
    assert r_admin.status_code == 200
    admin_html = r_admin.get_data(as_text=True)

    assert 'class="ax-portal-body"' in admin_html
    assert admin_html.count("ax-portal-kpi-card is-") == 4
    assert len(re.findall(r'class="service-card"', admin_html)) == 8
    assert 'href="/admin/mall-sso?next=/" target="_blank"' in admin_html
    assert 'href="/admin/mall-sso?next=/admin" target="_blank"' in admin_html
    assert 'id="portalCardMobileHost"' in admin_html
    assert 'target="_blank"' in re.search(r'<a[^>]*id="portalCardMobileHost"[^>]*>', admin_html).group(0)
    assert _extract_csrf_meta(admin_html)
    assert 'id="obsHeaderBootstrap"' in admin_html
    assert 'class="quick-mall-btn' not in admin_html
    assert 'class="quick-mall-admin-btn' not in admin_html
    assert 'class="quick-live-btn' in admin_html
    assert "/live-studio" in admin_html
    assert "/host" in admin_html
    assert "Astryx 테스트 캐시미어 니트" in admin_html
    assert "김테스터님" in admin_html

    # 3. APPROVED 테넌트 세션 (/<slug>/obs): 4 KPI, 8개 서비스 카드(독립 쇼핑몰 포함), 테넌트 프리픽스 경로
    tenant_user = _create_approved_tenant("bento-shop", "bento_owner", isolated_env["tmp_dir"])
    t_client = live_commerce_server.app.test_client()
    _set_studio_session(t_client, tenant_user)
    r_tenant = t_client.get("/bento-shop/obs")
    assert r_tenant.status_code == 200
    t_html = r_tenant.get_data(as_text=True)

    assert t_html.count("ax-portal-kpi-card is-") == 4
    assert len(re.findall(r'class="service-card"', t_html)) == 8
    assert 'href="/bento-shop/obs/live-studio" class="service-card"' in t_html
    assert 'href="/bento-shop/obs/host" target="_blank" class="service-card"' in t_html
    assert 'href="/bento-shop/mall" target="_blank"' in t_html
    assert 'href="/bento-shop/mall/admin" target="_blank"' in t_html
    assert "/bento-shop/obs/live-studio · 실시간 방송 관제 · OBS 송출 스튜디오" in t_html
    assert "/bento-shop/obs/host · 쇼호스트 텔레프롬프터" in t_html
    assert _extract_csrf_meta(t_html)


@pytest.mark.parametrize(
    "viewport",
    [(1440, 900), (1280, 800), (1025, 800), (1024, 800), (900, 800), (390, 844)],
)
def test_portal_tenant_astryx_playwright_responsive_audit(isolated_env, monkeypatch, viewport):
    import threading
    from playwright.sync_api import sync_playwright
    from werkzeug.serving import make_server

    monkeypatch.setattr(database, "sync_to_shopping_mall", lambda *a, **kw: True)
    tenant_user = _create_approved_tenant("bento-e2e", "bento_e2e_owner", isolated_env["tmp_dir"])

    server = make_server("127.0.0.1", 0, live_commerce_server.app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"

    width, height = viewport
    page_errors = []
    console_errors = []
    bad_responses = []

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(viewport={"width": width, "height": height})
            page = context.new_page()
            page.on("pageerror", lambda err: page_errors.append(str(err)))
            page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)

            def _on_resp(resp):
                if resp.url.startswith(base_url) and resp.status >= 400 and "/favicon.ico" not in resp.url:
                    bad_responses.append(f"{resp.status} {resp.url}")

            page.on("response", _on_resp)

            security_core.rate_limiter._hits.clear()
            page.goto(f"{base_url}/auth/login", wait_until="domcontentloaded")
            page.fill('input[name="login_id"], #login_id', tenant_user["username"])
            page.fill('input[name="password"], #password', "SellerPassword123!")
            with page.expect_navigation(wait_until="domcontentloaded"):
                page.click('button[type="submit"]')

            assert "/bento-e2e/obs" in page.url
            page.wait_for_selector("#monitorLayoutPanel")
            page.wait_for_timeout(300)

            audit = page.evaluate(
                """() => {
                    const doc = document.documentElement;
                    const bodyStyle = window.getComputedStyle(document.body);
                    const gnb = document.getElementById('studioGnb') || document.querySelector('.gnb');
                    const gnbStyle = gnb ? window.getComputedStyle(gnb) : null;
                    const brand = gnb ? gnb.querySelector('.brand-logo') : null;
                    const navLinks = gnb ? gnb.querySelector('.nav-links') : null;
                    const utils = gnb ? gnb.querySelector('.gnb-utils') : null;
                    const menuBtn = document.getElementById('gnbMobileMenuBtn');
                    const drawer = document.getElementById('gnbMobileDrawer');
                    const navItems = Array.from(document.querySelectorAll('.gnb .nav-links .nav-item'));
                    const heroCopy = document.querySelector('.ax-hero-copy');
                    const heroActions = document.querySelector('.hero-actions');
                    const cta = document.querySelector('.quick-live-btn');
                    const ctaStyle = cta ? window.getComputedStyle(cta) : null;
                    const scrollContainers = [];
                    document.querySelectorAll('body *').forEach((el) => {
                        const st = window.getComputedStyle(el);
                        if (st.maxHeight !== 'none' && (st.overflowY === 'auto' || st.overflowY === 'scroll')) {
                            scrollContainers.push(el.tagName + '#' + el.id + '.' + el.className);
                        }
                    });
                    const rectObj = (el) => {
                        if (!el) return null;
                        const r = el.getBoundingClientRect();
                        return { left: r.left, right: r.right, top: r.top, bottom: r.bottom, width: r.width, height: r.height };
                    };
                    return {
                        scrollWidth: doc.scrollWidth,
                        innerWidth: window.innerWidth,
                        bodyBg: bodyStyle.backgroundColor,
                        ctaBg: ctaStyle ? ctaStyle.backgroundColor : '',
                        kpis: document.querySelectorAll('.ax-portal-kpi-card').length,
                        serviceCards: document.querySelectorAll('.service-card').length,
                        obsBase: window.__OBS_BASE_URL__ || '',
                        mallBase: window.__MALL_BASE_URL__ || '',
                        scrollContainers,
                        quickMallCount: document.querySelectorAll('.quick-mall-btn, .quick-mall-admin-btn').length,
                        quickLiveCount: document.querySelectorAll('.quick-live-btn').length,
                        gnbOverflowX: gnbStyle ? gnbStyle.overflowX : '',
                        gnbScrollWidth: gnb ? gnb.scrollWidth : 0,
                        gnbClientWidth: gnb ? gnb.clientWidth : 0,
                        gnbRect: rectObj(gnb),
                        brandRect: rectObj(brand),
                        navLinksRect: rectObj(navLinks),
                        utilsRect: rectObj(utils),
                        navItemCount: navItems.length,
                        navItemTops: navItems.map((el) => Math.round(el.getBoundingClientRect().top)),
                        menuBtnVisible: menuBtn ? window.getComputedStyle(menuBtn).display !== 'none' : false,
                        menuBtnRect: rectObj(menuBtn),
                        drawerOpenClass: drawer ? drawer.classList.contains('is-open') : false,
                        drawerVisible: drawer ? window.getComputedStyle(drawer).display !== 'none' : false,
                        heroCopyRect: rectObj(heroCopy),
                        heroActionsRect: rectObj(heroActions),
                        ctaRect: rectObj(cta),
                    };
                }"""
            )

            assert audit["scrollWidth"] <= audit["innerWidth"], f"Horizontal overflow at {width}x{height}: {audit}"
            assert audit["scrollContainers"] == []
            assert audit["bodyBg"] == "rgb(248, 250, 252)"
            assert audit["ctaBg"] == "rgb(79, 70, 229)"
            assert audit["kpis"] == 4
            assert audit["serviceCards"] == 8
            assert audit["obsBase"] == "/bento-e2e/obs"
            assert audit["mallBase"] == "/bento-e2e/mall"
            assert audit["quickMallCount"] == 0
            assert audit["quickLiveCount"] == 1
            assert audit["gnbOverflowX"] != "auto"
            assert audit["gnbScrollWidth"] <= audit["gnbClientWidth"], f"GNB overflow at {width}x{height}: {audit}"
            assert audit["gnbRect"] and audit["gnbRect"]["right"] <= audit["innerWidth"] + 1
            assert audit["navItemCount"] == 6

            if width >= 1025:
                assert audit["menuBtnVisible"] is False
                assert audit["brandRect"] and audit["navLinksRect"] and audit["utilsRect"]
                assert audit["brandRect"]["right"] <= audit["navLinksRect"]["left"] + 1
                assert audit["navLinksRect"]["right"] <= audit["utilsRect"]["left"] + 1
                assert max(audit["navItemTops"]) - min(audit["navItemTops"]) <= 4, f"GNB wrapped at {width}: {audit['navItemTops']}"
            else:
                assert audit["menuBtnVisible"] is True
                assert round(audit["menuBtnRect"]["width"]) == 44
                assert round(audit["menuBtnRect"]["height"]) == 44
                assert audit["drawerOpenClass"] is False
                assert audit["drawerVisible"] is False

                # Open drawer -> verify visible, 0px overflow, then close via Escape
                page.click("#gnbMobileMenuBtn")
                page.wait_for_selector("#gnbMobileDrawer.is-open", state="visible")
                drawer_open_audit = page.evaluate(
                    """() => {
                        const doc = document.documentElement;
                        const dr = document.getElementById('gnbMobileDrawer');
                        const drRect = dr.getBoundingClientRect();
                        return {
                            scrollWidth: doc.scrollWidth,
                            innerWidth: window.innerWidth,
                            drawerScrollWidth: dr.scrollWidth,
                            drawerClientWidth: dr.clientWidth,
                            drawerRight: drRect.right,
                        };
                    }"""
                )
                assert drawer_open_audit["scrollWidth"] <= drawer_open_audit["innerWidth"], drawer_open_audit
                assert drawer_open_audit["drawerScrollWidth"] <= drawer_open_audit["drawerClientWidth"], drawer_open_audit
                assert drawer_open_audit["drawerRight"] <= drawer_open_audit["innerWidth"] + 1, drawer_open_audit

                page.keyboard.press("Escape")
                page.wait_for_function("() => !document.getElementById('gnbMobileDrawer').classList.contains('is-open')")

                # Open again -> close via outside click
                page.click("#gnbMobileMenuBtn")
                page.wait_for_selector("#gnbMobileDrawer.is-open", state="visible")
                page.locator(".ax-hero-title").click()
                page.wait_for_function("() => !document.getElementById('gnbMobileDrawer').classList.contains('is-open')")

            if width > 860:
                assert audit["heroActionsRect"]["left"] >= audit["heroCopyRect"]["right"] - 2
                assert audit["heroActionsRect"]["top"] < audit["heroCopyRect"]["bottom"]
            else:
                assert audit["heroActionsRect"]["top"] >= audit["heroCopyRect"]["bottom"] - 2
                assert abs(audit["ctaRect"]["width"] - audit["heroActionsRect"]["width"]) <= 2

            assert page_errors == []
            assert console_errors == []
            assert bad_responses == []

            context.close()
            browser.close()
    finally:
        server.shutdown()
        server.server_close()


def test_gnb_subpage_active_indigo_and_drawer_link_close_playwright(isolated_env, monkeypatch):
    import threading
    from playwright.sync_api import sync_playwright
    from werkzeug.serving import make_server

    monkeypatch.setattr(database, "sync_to_shopping_mall", lambda *a, **kw: True)
    tenant_user = _create_approved_tenant("gnb-sub-e2e", "gnb_sub_owner", isolated_env["tmp_dir"])

    server = make_server("127.0.0.1", 0, live_commerce_server.app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)

            # 1) Desktop lower boundary (1025x800): /inventory GNB single-row & #4f46e5 active
            ctx_desktop = browser.new_context(viewport={"width": 1025, "height": 800})
            page_d = ctx_desktop.new_page()
            security_core.rate_limiter._hits.clear()
            page_d.goto(f"{base_url}/auth/login", wait_until="domcontentloaded")
            page_d.fill('input[name="login_id"], #login_id', tenant_user["username"])
            page_d.fill('input[name="password"], #password', "SellerPassword123!")
            with page_d.expect_navigation(wait_until="domcontentloaded"):
                page_d.click('button[type="submit"]')

            page_d.goto(f"{base_url}/gnb-sub-e2e/obs/inventory", wait_until="domcontentloaded")
            page_d.wait_for_selector("#studioGnb")
            inv_audit = page_d.evaluate(
                """() => {
                    const gnb = document.getElementById('studioGnb');
                    const active = gnb.querySelector('.nav-item.active');
                    return {
                        overflowX: window.getComputedStyle(gnb).overflowX,
                        gnbScrollWidth: gnb.scrollWidth,
                        gnbClientWidth: gnb.clientWidth,
                        gnbRight: gnb.getBoundingClientRect().right,
                        innerWidth: window.innerWidth,
                        activeBg: active ? window.getComputedStyle(active).backgroundColor : '',
                        activeText: active ? active.textContent.trim() : '',
                    };
                }"""
            )
            assert inv_audit["overflowX"] != "auto"
            assert inv_audit["gnbScrollWidth"] <= inv_audit["gnbClientWidth"]
            assert inv_audit["gnbRight"] <= inv_audit["innerWidth"] + 1
            assert inv_audit["activeBg"] == "rgb(79, 70, 229)"
            assert "재고 관리" in inv_audit["activeText"]
            ctx_desktop.close()

            # 2) Mobile (390x844): drawer link click closes drawer & navigates
            ctx_mobile = browser.new_context(viewport={"width": 390, "height": 844})
            page_m = ctx_mobile.new_page()
            security_core.rate_limiter._hits.clear()
            page_m.goto(f"{base_url}/auth/login", wait_until="domcontentloaded")
            page_m.fill('input[name="login_id"], #login_id', tenant_user["username"])
            page_m.fill('input[name="password"], #password', "SellerPassword123!")
            with page_m.expect_navigation(wait_until="domcontentloaded"):
                page_m.click('button[type="submit"]')

            page_m.goto(f"{base_url}/gnb-sub-e2e/obs/inventory", wait_until="domcontentloaded")
            page_m.click("#gnbMobileMenuBtn")
            page_m.wait_for_selector("#gnbMobileDrawer.is-open", state="visible")
            page_m.eval_on_selector(
                '#gnbMobileDrawer a[href*="/cs"]',
                "el => el.addEventListener('click', (e) => e.preventDefault(), { once: true })",
            )
            page_m.click('#gnbMobileDrawer a[href*="/cs"]')
            page_m.wait_for_function("() => !document.getElementById('gnbMobileDrawer').classList.contains('is-open')")
            ctx_mobile.close()

            browser.close()
    finally:
        server.shutdown()
        server.server_close()


# =====================================================================
# M3. 테넌트 카메라 URL 해석, 캐시 버스터, MJPEG 스트림 격리 & E2E 연동
# =====================================================================

def test_unified_studio_cache_busters_present(isolated_env):
    """/live-studio, /guest1/obs/live-studio, /host, /guest1/obs/host HTML이 정적 자산 캐시 버스터(?v=...)를 포함하는지 검증."""
    import re
    admin_client = live_commerce_server.app.test_client()
    _set_studio_session(admin_client, isolated_env["admin_user"])
    r_root = admin_client.get("/live-studio")
    assert r_root.status_code == 200
    root_html = r_root.get_data(as_text=True)
    assert "/static/js/local_agent_bridge.js?v=20261230j" in root_html
    assert "/static/js/unified_studio_obs.js?v=20261230q" in root_html
    assert re.search(r"/static/js/studio_assist\.js\?v=[0-9a-zA-Z]+", root_html)
    assert "/static/js/unified_studio_broadcast.js?v=20261230j" in root_html
    assert "/static/css/unified_studio.css?v=20261230m" in root_html

    r_root_host = admin_client.get("/host")
    assert r_root_host.status_code == 200
    assert "/static/js/local_agent_bridge.js?v=20261229d" in r_root_host.get_data(as_text=True)

    tenant_user = _create_approved_tenant("guest1", "guest1_owner", isolated_env["tmp_dir"])
    t_client = live_commerce_server.app.test_client()
    _set_studio_session(t_client, tenant_user)
    r_tenant = t_client.get("/guest1/obs/live-studio")
    assert r_tenant.status_code == 200
    tenant_html = r_tenant.get_data(as_text=True)
    assert "/static/js/local_agent_bridge.js?v=20261230j" in tenant_html
    assert "/static/js/unified_studio_obs.js?v=20261230q" in tenant_html
    assert re.search(r"/static/js/studio_assist\.js\?v=[0-9a-zA-Z]+", tenant_html)
    assert "/static/js/unified_studio_broadcast.js?v=20261230j" in tenant_html
    assert "/static/css/unified_studio.css?v=20261230m" in tenant_html

    r_tenant_host = t_client.get("/guest1/obs/host")
    assert r_tenant_host.status_code == 200
    assert "/static/js/local_agent_bridge.js?v=20261229d" in r_tenant_host.get_data(as_text=True)


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js runtime required for local_agent_bridge.js VM check")
def test_local_agent_bridge_resolve_studio_camera_url_via_node():
    """local_agent_bridge.js window.resolveStudioCameraUrl()의 테넌트 프리픽스 및 로컬 에이전트 라우팅 계약 검증."""
    common_js_path = os.path.join(ROOT_DIR, "static", "js", "studio_common.js")
    bridge_js_path = os.path.join(ROOT_DIR, "static", "js", "local_agent_bridge.js")

    js_probe = r"""
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

function loadBridge({ hostname, pathname, obsBase }) {
    const sandbox = {
        console, URL, Date, Math, Number, String, Boolean, Array, Object, Set, Map,
        setTimeout: () => 0,
        clearTimeout: () => {},
        setInterval: () => 0,
        clearInterval: () => {},
        fetch: async () => ({ ok: false, status: 503, json: async () => ({}) }),
        navigator: {},
        document: {
            querySelector: (sel) => (
                sel === 'meta[name="obs-base-url"]' && obsBase
                    ? { getAttribute: () => obsBase }
                    : null
            ),
            querySelectorAll: () => [],
            getElementById: () => null,
            addEventListener: () => {},
            visibilityState: 'visible',
        },
        location: {
            hostname,
            pathname,
            origin: `http://${hostname}:5000`,
            protocol: 'http:',
        },
        __OBS_BASE_URL__: obsBase,
    };
    sandbox.window = sandbox;
    sandbox.globalThis = sandbox;
    vm.runInNewContext(fs.readFileSync(process.env.COMMON_JS_PATH, 'utf8'), sandbox);
    vm.runInNewContext(fs.readFileSync(process.env.BRIDGE_JS_PATH, 'utf8'), sandbox);
    return sandbox;
}

// 1) 로컬호스트 + 테넌트(/guest1/obs/live-studio): !isRemoteCloudHost -> withObsBase(relPath)
const localTenant = loadBridge({
    hostname: '127.0.0.1',
    pathname: '/guest1/obs/live-studio',
    obsBase: '/guest1/obs',
});
assert.equal(localTenant.__ZERO_TRAFFIC_AGENT_BRIDGE__.isRemoteCloudHost, false);
assert.equal(
    localTenant.resolveStudioCameraUrl('/api/camera/latest-frame?cam=1&t=123', 1),
    '/guest1/obs/api/camera/latest-frame?cam=1&t=123'
);
assert.equal(
    localTenant.resolveStudioCameraUrl('/api/camera/stream?t=123', 1),
    '/guest1/obs/api/camera/stream?t=123'
);
assert.equal(
    localTenant.resolveStudioCameraUrl('/guest1/obs/api/camera/latest-frame?cam=1', 1),
    '/guest1/obs/api/camera/latest-frame?cam=1'
);
assert.equal(localTenant.resolveStudioCameraUrl('', 1), '');
assert.equal(localTenant.resolveStudioCameraUrl('https://cdn.example.com/a.jpg', 1), 'https://cdn.example.com/a.jpg');
assert.equal(localTenant.resolveStudioCameraUrl('data:image/jpeg;base64,AAA', 1), 'data:image/jpeg;base64,AAA');

// 2) 원격 클라우드 + 미연결(connected=false) -> withObsBase(relPath)
const remoteDisconnected = loadBridge({
    hostname: 'live.example.com',
    pathname: '/guest1/obs/live-studio',
    obsBase: '/guest1/obs',
});
assert.equal(remoteDisconnected.__ZERO_TRAFFIC_AGENT_BRIDGE__.isRemoteCloudHost, true);
assert.equal(remoteDisconnected.__ZERO_TRAFFIC_AGENT_BRIDGE__.connected, false);
assert.equal(
    remoteDisconnected.resolveStudioCameraUrl('/api/camera/latest-frame?cam=1&t=456', 1),
    '/guest1/obs/api/camera/latest-frame?cam=1&t=456'
);
assert.equal(
    remoteDisconnected.resolveStudioCameraUrl('/api/camera/stream?t=456', 1),
    '/guest1/obs/api/camera/stream?t=456'
);

// 3) 원격 클라우드 + 연결됨(connected=true) + local 슬롯 -> 127.0.0.1:5000 로컬 에이전트 URL 보존
remoteDisconnected.__ZERO_TRAFFIC_AGENT_BRIDGE__.connected = true;
remoteDisconnected.__ZERO_TRAFFIC_AGENT_BRIDGE__.camSourceServer[1] = 'local';
remoteDisconnected.__ZERO_TRAFFIC_AGENT_BRIDGE__.camSourceServer[2] = 'cloud';
assert.equal(
    remoteDisconnected.resolveStudioCameraUrl('/api/camera/latest-frame?cam=1&t=789', 1),
    'http://127.0.0.1:5000/api/camera/latest-frame?cam=1&t=789&agent_bridge=1&slot=guest1'
);
assert.equal(
    remoteDisconnected.resolveStudioCameraUrl('/api/camera/latest-frame?cam=2&t=789', 2),
    '/guest1/obs/api/camera/latest-frame?cam=2&t=789'
);

// 4) 루트(/live-studio, obsBase='') -> relPath 그대로 반환
const localRoot = loadBridge({
    hostname: '127.0.0.1',
    pathname: '/live-studio',
    obsBase: '',
});
assert.equal(
    localRoot.resolveStudioCameraUrl('/api/camera/latest-frame?cam=1&t=1', 1),
    '/api/camera/latest-frame?cam=1&t=1'
);
console.log('BRIDGE_RESOLVE_OK');
"""
    env = dict(os.environ, COMMON_JS_PATH=common_js_path, BRIDGE_JS_PATH=bridge_js_path)
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", js_probe],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=15,
    )
    assert proc.returncode == 0, f"Node bridge probe failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}"
    assert "BRIDGE_RESOLVE_OK" in proc.stdout


def _read_first_mjpeg_frame(client, url: str) -> bytes:
    resp = client.get(url, buffered=False)
    assert resp.status_code == 200, f"{url} returned {resp.status_code}"
    buf = bytearray()
    try:
        for chunk in resp.response:
            if chunk:
                buf.extend(chunk)
            header_end = buf.find(b"\r\n\r\n")
            if header_end != -1:
                eoi = buf.find(b"\xff\xd9", header_end + 4)
                if eoi != -1:
                    return bytes(buf[header_end + 4 : eoi + 2])
            if len(buf) > 2 * 1024 * 1024:
                break
    finally:
        resp.close()
    raise AssertionError(f"MJPEG 첫 프레임을 읽지 못했습니다: url={url}, bytes={len(buf)}")


def test_tenant_camera_stream_mjpeg_isolation(isolated_env):
    """/<slug>/obs/api/camera/stream 제너레이터 내부 테넌트 컨텍스트 보존 및 루트/타 테넌트 간 프레임 격리 검증."""
    guest1 = _create_approved_tenant("guest1", "guest1_owner", isolated_env["tmp_dir"])
    other = _create_approved_tenant("other", "other_owner", isolated_env["tmp_dir"])

    c_admin = live_commerce_server.app.test_client()
    c_guest1 = live_commerce_server.app.test_client()
    c_other = live_commerce_server.app.test_client()
    _set_studio_session(c_admin, isolated_env["admin_user"])
    _set_studio_session(c_guest1, guest1)
    _set_studio_session(c_other, other)

    root_jpeg = b"\xff\xd8\xff\xe0ROOT_ONLY_MJPEG_FRAME\xff\xd9"
    guest1_jpeg = b"\xff\xd8\xff\xe0GUEST1_ONLY_MJPEG_FRAME\xff\xd9"
    other_jpeg = b"\xff\xd8\xff\xe0OTHER_ONLY_MJPEG_FRAME\xff\xd9"

    # 1) root 및 guest1 프레임 업로드 (other는 아직 미업로드)
    assert c_admin.post("/api/camera/frame?cam=1&seq=1", data=root_jpeg, content_type="image/jpeg").status_code == 200
    assert c_guest1.post("/guest1/obs/api/camera/frame?cam=1&seq=1", data=guest1_jpeg, content_type="image/jpeg").status_code == 200

    # 2) guest1 스트림(cam=1 및 메인 스트림)은 정확히 guest1_jpeg 수신
    assert _read_first_mjpeg_frame(c_guest1, "/guest1/obs/api/camera/stream?cam=1") == guest1_jpeg
    assert _read_first_mjpeg_frame(c_guest1, "/guest1/obs/api/camera/stream") == guest1_jpeg

    # 3) root 스트림은 root_jpeg 유지 (guest1 오염 없음)
    assert _read_first_mjpeg_frame(c_admin, "/api/camera/stream?cam=1") == root_jpeg
    assert _read_first_mjpeg_frame(c_admin, "/api/camera/stream") == root_jpeg

    # 4) other 스트림은 guest1 및 root 프레임을 절대 수신하지 않아야 함 (대기 프레임 반환)
    other_initial = _read_first_mjpeg_frame(c_other, "/other/obs/api/camera/stream")
    assert other_initial != guest1_jpeg
    assert other_initial != root_jpeg
    assert other_initial.startswith(b"\xff\xd8\xff")

    # 5) other 업로드 후 상호 격리 및 교차 테넌트 403 확인
    assert c_other.post("/other/obs/api/camera/frame?cam=1&seq=1", data=other_jpeg, content_type="image/jpeg").status_code == 200
    assert _read_first_mjpeg_frame(c_other, "/other/obs/api/camera/stream?cam=1") == other_jpeg
    assert _read_first_mjpeg_frame(c_guest1, "/guest1/obs/api/camera/stream?cam=1") == guest1_jpeg
    assert c_other.post("/guest1/obs/api/camera/frame?cam=1&seq=1", data=other_jpeg, content_type="image/jpeg").status_code == 403
    cross_stream_resp = c_other.get(
        "/guest1/obs/api/camera/stream?cam=1",
        environ_base={"REMOTE_ADDR": "203.0.113.10"},
        buffered=False,
    )
    try:
        assert cross_stream_resp.status_code == 403
    finally:
        cross_stream_resp.close()


def test_tenant_upload_first_does_not_leak_to_root_or_other_tenant(isolated_env):
    """[M3 회귀] root/other 프레임이 없는 상태에서 guest1이 먼저 업로드해도 root 및 other의
    /api/camera/stream, /api/camera/latest-frame 으로 누출되지 않으며, root 업로드 후에도 other로 누출되지 않음을 검증."""
    with live_commerce_server.latest_camera_cond:
        live_commerce_server.latest_camera_frame = None
        live_commerce_server.latest_camera_timestamp = 0.0
        live_commerce_server.latest_camera_source = ""
        for slot in (1, 2):
            live_commerce_server.camera_channels[slot]["frame"] = None
            live_commerce_server.camera_channels[slot]["timestamp"] = 0.0
            live_commerce_server.camera_channels[slot]["seq"] = 0

    guest1 = _create_approved_tenant("guest1", "guest1_first", isolated_env["tmp_dir"])
    other = _create_approved_tenant("other", "other_first", isolated_env["tmp_dir"])

    c_admin = live_commerce_server.app.test_client()
    c_guest1 = live_commerce_server.app.test_client()
    c_other = live_commerce_server.app.test_client()
    _set_studio_session(c_admin, isolated_env["admin_user"])
    _set_studio_session(c_guest1, guest1)
    _set_studio_session(c_other, other)

    guest1_jpeg = b"\xff\xd8\xff\xe0GUEST1_UPLOAD_FIRST\xff\xd9"
    root_jpeg = b"\xff\xd8\xff\xe0ROOT_UPLOAD_SECOND\xff\xd9"

    # 1) root와 other가 비어있는 상태에서 guest1이 먼저 업로드
    up_g1 = c_guest1.post(
        "/guest1/obs/api/camera/frame?cam=1&seq=1&src=mobile_host",
        data=guest1_jpeg,
        content_type="image/jpeg",
    )
    assert up_g1.status_code == 200

    # 2) guest1은 ?cam= 유무와 무관하게 본인 프레임 수신
    assert _read_first_mjpeg_frame(c_guest1, "/guest1/obs/api/camera/stream") == guest1_jpeg
    assert _read_first_mjpeg_frame(c_guest1, "/guest1/obs/api/camera/stream?cam=1") == guest1_jpeg
    r_g1_latest = c_guest1.get("/guest1/obs/api/camera/latest-frame")
    assert r_g1_latest.status_code == 200 and r_g1_latest.data == guest1_jpeg
    r_g1_latest_c1 = c_guest1.get("/guest1/obs/api/camera/latest-frame?cam=1")
    assert r_g1_latest_c1.status_code == 200 and r_g1_latest_c1.data == guest1_jpeg

    # 3) root와 other(미업로드 상태)는 ?cam= 없이 조회해도 guest1 프레임을 받지 않고 대기 프레임 반환
    root_stream_0 = _read_first_mjpeg_frame(c_admin, "/api/camera/stream")
    assert root_stream_0 != guest1_jpeg and root_stream_0.startswith(b"\xff\xd8\xff")
    r_root_latest_0 = c_admin.get("/api/camera/latest-frame")
    assert r_root_latest_0.status_code == 200
    assert r_root_latest_0.data != guest1_jpeg and r_root_latest_0.data.startswith(b"\xff\xd8\xff")

    other_stream_0 = _read_first_mjpeg_frame(c_other, "/other/obs/api/camera/stream")
    assert other_stream_0 != guest1_jpeg and other_stream_0.startswith(b"\xff\xd8\xff")
    r_other_latest_0 = c_other.get("/other/obs/api/camera/latest-frame")
    assert r_other_latest_0.status_code == 200
    assert r_other_latest_0.data != guest1_jpeg and r_other_latest_0.data.startswith(b"\xff\xd8\xff")

    # 4) 이후 root가 프레임 업로드 -> root만 수신, other는 root/guest1 모두 미수신, guest1은 기존 프레임 유지
    up_root = c_admin.post(
        "/api/camera/frame?cam=1&seq=1&src=mobile_host",
        data=root_jpeg,
        content_type="image/jpeg",
    )
    assert up_root.status_code == 200

    assert _read_first_mjpeg_frame(c_admin, "/api/camera/stream") == root_jpeg
    assert _read_first_mjpeg_frame(c_admin, "/api/camera/stream?cam=1") == root_jpeg
    assert c_admin.get("/api/camera/latest-frame").data == root_jpeg
    assert c_admin.get("/api/camera/latest-frame?cam=1").data == root_jpeg

    other_stream_1 = _read_first_mjpeg_frame(c_other, "/other/obs/api/camera/stream")
    assert other_stream_1 not in (root_jpeg, guest1_jpeg) and other_stream_1.startswith(b"\xff\xd8\xff")
    r_other_latest_1 = c_other.get("/other/obs/api/camera/latest-frame")
    assert r_other_latest_1.status_code == 200
    assert r_other_latest_1.data not in (root_jpeg, guest1_jpeg) and r_other_latest_1.data.startswith(b"\xff\xd8\xff")

    assert _read_first_mjpeg_frame(c_guest1, "/guest1/obs/api/camera/stream") == guest1_jpeg
    assert c_guest1.get("/guest1/obs/api/camera/latest-frame").data == guest1_jpeg


def test_tenant_mobile_host_to_live_studio_e2e_playwright(isolated_env, monkeypatch):
    """[M3 E2E] /guest1/obs/host/mobile 카메라 켜기 -> hidden 상태에서도 /guest1/obs/api/camera/frame 송출 지속
    -> /guest1/obs/live-studio #cam1MultiviewImg/#monitorStreamImg가 /guest1/obs/api/camera/latest-frame으로
    실제 프레임을 수신·표시하고 StudioAssist.getClientMediaSignals().client_cam === '1'임을 검증."""
    import threading
    from playwright.sync_api import sync_playwright
    from werkzeug.serving import make_server

    monkeypatch.setattr(database, "sync_to_shopping_mall", lambda *a, **kw: True)
    tenant_user = _create_approved_tenant("guest1", "guest1_owner", isolated_env["tmp_dir"])

    server = make_server("127.0.0.1", 0, live_commerce_server.app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"

    page_errors = []
    console_errors = []
    bad_responses = []
    cam_post_urls = []
    latest_frame_urls = []

    def _attach(page):
        def _on_console(msg):
            if msg.type == "error":
                txt = msg.text or ""
                if "127.0.0.1:5000" in txt or "ERR_CONNECTION_REFUSED" in txt:
                    return
                console_errors.append(txt)

        def _on_resp(resp):
            url = resp.url or ""
            if not url.startswith(base_url):
                return
            if ":5000/" in url:
                return
            if "/guest1/obs/api/camera/frame" in url and resp.request.method == "POST" and resp.status == 200:
                cam_post_urls.append(url)
            if "/guest1/obs/api/camera/latest-frame" in url and resp.status == 200:
                latest_frame_urls.append(url)
            if resp.status >= 500 or (resp.status >= 400 and resp.status not in (404,)):
                bad_responses.append(f"{resp.status} {url}")
            elif resp.status == 404 and "/favicon.ico" not in url and "/uploads/" not in url:
                bad_responses.append(f"{resp.status} {url}")

        page.on("pageerror", lambda err: page_errors.append(str(err)))
        page.on("console", _on_console)
        page.on("response", _on_resp)

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(viewport={"width": 1280, "height": 800})
            try:
                mobile_page = context.new_page()
                _attach(mobile_page)

                security_core.rate_limiter._hits.clear()
                mobile_page.goto(f"{base_url}/auth/login", wait_until="domcontentloaded")
                mobile_page.fill('input[name="login_id"], #login_id', tenant_user["username"])
                mobile_page.fill('input[name="password"], #password', "SellerPassword123!")
                with mobile_page.expect_navigation(wait_until="domcontentloaded"):
                    mobile_page.click('button[type="submit"]')

                mobile_page.goto(f"{base_url}/guest1/obs/host/mobile", wait_until="domcontentloaded")
                mobile_page.wait_for_selector("#btnMobileHostCamToggle")

                # 가짜 9:16 카메라 스트림 + visibilityState 제어 주입
                mobile_page.evaluate(
                    """() => {
                        window.__mockVisState = 'visible';
                        Object.defineProperty(document, 'visibilityState', {
                            configurable: true,
                            get: () => window.__mockVisState,
                        });
                        const c = document.createElement('canvas');
                        c.width = 180;
                        c.height = 320;
                        const ctx = c.getContext('2d');
                        let n = 0;
                        const draw = () => {
                            n += 1;
                            ctx.fillStyle = '#0f172a';
                            ctx.fillRect(0, 0, 180, 320);
                            ctx.fillStyle = n % 2 === 0 ? '#4f46e5' : '#06b6d4';
                            ctx.fillRect(20, 40, 140, 240);
                        };
                        draw();
                        window.__fakeCamTimer = setInterval(draw, 80);
                        const stream = c.captureStream(15);
                        if (!navigator.mediaDevices) {
                            Object.defineProperty(navigator, 'mediaDevices', { configurable: true, value: {} });
                        }
                        Object.defineProperty(navigator.mediaDevices, 'getUserMedia', {
                            configurable: true,
                            value: async () => stream,
                        });
                    }"""
                )

                with mobile_page.expect_response(
                    lambda r: "/guest1/obs/api/camera/frame" in r.url and r.request.method == "POST" and r.status == 200,
                    timeout=6000,
                ):
                    mobile_page.click("#btnMobileHostCamToggle")

                # 모바일 호스트 탭이 hidden 상태로 전환되어도 업로드가 계속되는지 확인
                mobile_page.evaluate(
                    """() => {
                        window.__mockVisState = 'hidden';
                        document.dispatchEvent(new Event('visibilitychange'));
                    }"""
                )
                count_before_hidden = len(cam_post_urls)
                mobile_page.wait_for_timeout(700)
                assert len(cam_post_urls) > count_before_hidden, (
                    f"hidden 전환 후 /guest1/obs/api/camera/frame 업로드가 멈춤: before={count_before_hidden}, after={len(cam_post_urls)}"
                )

                # 두 번째 탭에서 /guest1/obs/live-studio 열기
                studio_page = context.new_page()
                _attach(studio_page)
                studio_page.goto(f"{base_url}/guest1/obs/live-studio", wait_until="domcontentloaded")
                studio_page.wait_for_selector("#unifiedWorkspace")

                resolved = studio_page.evaluate(
                    "() => window.resolveStudioCameraUrl('/api/camera/latest-frame?cam=1&t=1', 1)"
                )
                assert resolved == "/guest1/obs/api/camera/latest-frame?cam=1&t=1"

                studio_page.wait_for_function(
                    """() => {
                        const mv1 = document.getElementById('cam1MultiviewImg');
                        const mon = document.getElementById('monitorStreamImg');
                        const mv1Src = mv1 ? (mv1.getAttribute('src') || mv1.src || '') : '';
                        const monSrc = mon ? (mon.getAttribute('src') || mon.src || '') : '';
                        const mv1Meta = mv1 && mv1.dataset ? (mv1.dataset.frameSourceUrl || '') : '';
                        const monMeta = mon && mon.dataset ? (mon.dataset.frameSourceUrl || '') : '';
                        const mv1Ok = mv1Src.includes('/guest1/obs/api/camera/latest-frame') || (mv1Src.startsWith('blob:') && mv1Meta.includes('/guest1/obs/api/camera/latest-frame'));
                        const monOk = monSrc.includes('/guest1/obs/api/camera/latest-frame') || (monSrc.startsWith('blob:') && monMeta.includes('/guest1/obs/api/camera/latest-frame'));
                        const sig = window.StudioAssist && typeof window.StudioAssist.getClientMediaSignals === 'function'
                            ? window.StudioAssist.getClientMediaSignals()
                            : null;
                        return mv1 && mv1.complete && mv1.naturalWidth > 0 && mv1Ok
                            && mon && mon.complete && mon.naturalWidth > 0 && monOk
                            && sig && sig.client_cam === '1';
                    }""",
                    timeout=10000,
                )

                assert len(latest_frame_urls) >= 1
                assert page_errors == [], f"pageerror: {page_errors}"
                assert console_errors == [], f"console.error: {console_errors}"
                assert bad_responses == [], f"bad HTTP responses: {bad_responses}"

                mobile_page.evaluate("() => { if (window.__fakeCamTimer) clearInterval(window.__fakeCamTimer); }")
            finally:
                # 열린 MJPEG/폴링 커넥션이 server.shutdown()을 블로킹하지 않도록 context/browser 먼저 종료
                context.close()
                browser.close()
    finally:
        server.shutdown()
        server.server_close()


# =====================================================================
# M3. 모바일 호스트 오디오 테넌트 격리, 브릿지 프리픽스 스트립, VU/모니터/사전점검 E2E
# =====================================================================

def _make_pcm16_sine_bytes(freq_hz: float = 440.0, sample_rate: int = 48000, samples: int = 3840, amp: float = 0.35) -> bytes:
    frames = []
    for i in range(samples):
        val = int(max(-32767, min(32767, round(math.sin(2.0 * math.pi * freq_hz * i / sample_rate) * amp * 32767))))
        frames.append(val)
    return struct.pack("<" + "h" * len(frames), *frames)


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js runtime required for local_agent_bridge.js VM check")
def test_local_agent_bridge_extract_relative_api_path_tenant_prefix_via_node():
    """[M3] local_agent_bridge.js extractRelativeApiPath()가 /guest1/obs 프리픽스를 제거하여
    테넌트 스튜디오에서도 로컬 에이전트 전용(/api/camera/audio/pull 등)·이중 미러링(/api/overlay/*) 라우팅이 동작함을 검증."""
    common_js_path = os.path.join(ROOT_DIR, "static", "js", "studio_common.js")
    bridge_js_path = os.path.join(ROOT_DIR, "static", "js", "local_agent_bridge.js")

    js_probe = r"""
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const fetchCalls = [];
class FakeHeaders {
    constructor(init) {
        this._map = {};
        if (init && typeof init === 'object') {
            for (const [k, v] of Object.entries(init)) {
                this._map[k.toLowerCase()] = String(v);
            }
        }
    }
    set(k, v) { this._map[String(k).toLowerCase()] = String(v); }
    get(k) { return this._map[String(k).toLowerCase()] || null; }
}
class FakeResponse {
    constructor(body, init = {}) {
        this.body = body;
        this.status = init.status || 200;
        this.ok = this.status >= 200 && this.status < 300;
        this.headers = new FakeHeaders(init.headers || {});
    }
    async json() { return JSON.parse(this.body || '{}'); }
    async text() { return String(this.body || ''); }
}

const sandbox = {
    console, URL, Date, Math, Number, String, Boolean, Array, Object, Set, Map,
    Headers: FakeHeaders,
    Response: FakeResponse,
    setTimeout: () => 0,
    clearTimeout: () => {},
    setInterval: () => 0,
    clearInterval: () => {},
    fetch: async (url, init) => {
        fetchCalls.push({ url: String(url), init: init || {} });
        return new FakeResponse(JSON.stringify({ ok: true, status: 'ok' }), {
            status: 200,
            headers: { 'content-type': 'application/json' },
        });
    },
    navigator: {},
    document: {
        querySelector: (sel) => (
            sel === 'meta[name="obs-base-url"]'
                ? { getAttribute: () => '/guest1/obs' }
                : null
        ),
        querySelectorAll: () => [],
        getElementById: () => null,
        addEventListener: () => {},
        visibilityState: 'visible',
    },
    location: {
        hostname: 'live.example.com',
        pathname: '/guest1/obs/live-studio',
        origin: 'https://live.example.com',
        protocol: 'https:',
    },
    __OBS_BASE_URL__: '/guest1/obs',
};
sandbox.window = sandbox;
sandbox.globalThis = sandbox;
vm.runInNewContext(fs.readFileSync(process.env.COMMON_JS_PATH, 'utf8'), sandbox);
vm.runInNewContext(fs.readFileSync(process.env.BRIDGE_JS_PATH, 'utf8'), sandbox);

sandbox.__ZERO_TRAFFIC_AGENT_BRIDGE__.connected = true;
sandbox.__ZERO_TRAFFIC_AGENT_BRIDGE__.health = { cam_token: 'tok123' };

// 1) camSourceServer가 cloud일 때는 /guest1/obs/api/camera/audio/pull 이 클라우드 테넌트 경로 유지
fetchCalls.length = 0;
await sandbox.fetch('/guest1/obs/api/camera/audio/pull?after_seq=5&v=2');
assert.equal(fetchCalls.length, 1);
assert.equal(fetchCalls[0].url, '/guest1/obs/api/camera/audio/pull?after_seq=5&v=2');

// 2) camSourceServer[1]='local'일 때 테넌트 프리픽스가 붙은 /guest1/obs/api/camera/audio/pull -> 로컬 에이전트 127.0.0.1:5000 직결
sandbox.__ZERO_TRAFFIC_AGENT_BRIDGE__.camSourceServer[1] = 'local';
fetchCalls.length = 0;
await sandbox.fetch('/guest1/obs/api/camera/audio/pull?after_seq=5&v=2');
assert.equal(fetchCalls.length, 1);
assert.equal(fetchCalls[0].url, 'http://127.0.0.1:5000/api/camera/audio/pull?after_seq=5&v=2&agent_bridge=1&cam_token=tok123&slot=guest1');
assert.equal(fetchCalls[0].init.headers.get('x-local-agent-bridge'), '1');
assert.equal(fetchCalls[0].init.headers.get('x-broadcast-slot'), 'guest1');

// 3) 테넌트 프리픽스가 붙은 POST /guest1/obs/api/overlay/data -> 클라우드 + 로컬 에이전트 이중 미러링
fetchCalls.length = 0;
await sandbox.fetch('/guest1/obs/api/overlay/data', { method: 'POST', body: '{}' });
const urls = fetchCalls.map(c => c.url);
assert.ok(urls.includes('http://127.0.0.1:5000/api/overlay/data?agent_bridge=1&slot=guest1'), `로컬 에이전트 미러링 누락: ${urls}`);
assert.ok(urls.includes('/guest1/obs/api/overlay/data'), `클라우드 전송 누락: ${urls}`);

// 4) 테넌트 프리픽스가 붙은 GET /guest1/obs/api/camera/host-info (상대/절대 URL) -> 클라우드 + 로컬 에이전트 병합 조회
fetchCalls.length = 0;
await sandbox.fetch('https://live.example.com/guest1/obs/api/camera/host-info');
const hostInfoUrls = fetchCalls.map(c => c.url);
assert.ok(hostInfoUrls.includes('/guest1/obs/api/camera/host-info'), `클라우드 host-info 누락: ${hostInfoUrls}`);
assert.ok(hostInfoUrls.includes('http://127.0.0.1:5000/api/camera/host-info?agent_bridge=1&cam_token=tok123&slot=guest1'), `로컬 host-info 누락: ${hostInfoUrls}`);

console.log('BRIDGE_TENANT_STRIP_OK');
"""
    env = dict(os.environ, COMMON_JS_PATH=common_js_path, BRIDGE_JS_PATH=bridge_js_path)
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", js_probe],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=15,
    )
    assert proc.returncode == 0, f"Node tenant strip probe failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}"
    assert "BRIDGE_TENANT_STRIP_OK" in proc.stdout


def test_tenant_audio_isolation_access_control_and_admin_exemption(isolated_env):
    """[M3] 오디오/카메라/오버레이 테넌트 격리, 비-ADMIN 테넌트 사용자의 무프리픽스 HQ 우회 차단(루프백 포함),
    paired 세션 HQ 우회 차단, ADMIN의 /<slug>/obs/api/camera/* & /overlay/* 접근 허용을 검증."""
    guest1 = _create_approved_tenant("guest1", "guest1_owner", isolated_env["tmp_dir"])
    other = _create_approved_tenant("other", "other_owner", isolated_env["tmp_dir"])

    c_admin = live_commerce_server.app.test_client()
    c_guest1 = live_commerce_server.app.test_client()
    c_other = live_commerce_server.app.test_client()
    _set_studio_session(c_admin, isolated_env["admin_user"])
    _set_studio_session(c_guest1, guest1)
    _set_studio_session(c_other, other)

    g1_csrf = _extract_csrf_meta(c_guest1.get("/guest1/obs/host/mobile").get_data(as_text=True))
    assert g1_csrf

    pcm_payload = _make_pcm16_sine_bytes()

    # 1) guest1이 /guest1/obs/api/camera/audio?sr=48000&src=mobile_host&cam=1&seq=1 송출
    push_g1 = c_guest1.post(
        "/guest1/obs/api/camera/audio?sr=48000&src=mobile_host&cam=1&seq=1",
        data=pcm_payload,
        content_type="application/octet-stream",
        headers={"X-CSRF-Token": g1_csrf},
    )
    assert push_g1.status_code == 200

    # 2) guest1 본인만 풀(pull) 가능; other와 root(HQ)에는 전혀 누출되지 않아야 함
    pull_g1 = c_guest1.get("/guest1/obs/api/camera/audio/pull?after_seq=0&v=2")
    assert pull_g1.status_code == 200
    assert len(pull_g1.data) == len(pcm_payload)
    assert pull_g1.headers.get("X-Audio-Sample-Rate") == "48000"
    assert int(pull_g1.headers.get("X-Audio-Seq") or "0") >= 1

    pull_other = c_other.get("/other/obs/api/camera/audio/pull?after_seq=0&v=2")
    assert pull_other.status_code == 200
    assert pull_other.data == b""

    pull_root = c_admin.get("/api/camera/audio/pull?after_seq=0&v=2")
    assert pull_root.status_code == 200
    assert pull_root.data == b""

    # 3) other 사용자가 guest1 경로 push/pull 시도 -> 403
    remote_env = {"REMOTE_ADDR": "203.0.113.10"}
    assert c_other.post(
        "/guest1/obs/api/camera/audio?sr=48000&src=mobile_host&cam=1&seq=2",
        data=pcm_payload,
        content_type="application/octet-stream",
        environ_base=remote_env,
    ).status_code == 403
    assert c_other.get(
        "/guest1/obs/api/camera/audio/pull?after_seq=0&v=2",
        environ_base=remote_env,
    ).status_code == 403

    # 4) 비-ADMIN 테넌트 사용자가 프리픽스 없는 HQ 엔드포인트 호출 시 403 차단 (비루프백 및 루프백 127.0.0.1 모두 차단)
    for env_base in ({"REMOTE_ADDR": "203.0.113.10"}, {"REMOTE_ADDR": "127.0.0.1"}):
        assert c_guest1.post(
            "/api/camera/audio?sr=48000&src=mobile_host&cam=1&seq=3",
            data=pcm_payload,
            content_type="application/octet-stream",
            headers={"X-CSRF-Token": g1_csrf},
            environ_base=env_base,
        ).status_code == 403
        for blocked_get in (
            "/api/camera/audio/pull?after_seq=0&v=2",
            "/api/audio/scope?tap=raw",
            "/api/overlay/data",
            "/api/youtube/status",
            "/api/tiktok/status",
            "/api/instagram/status",
        ):
            r_blocked = c_guest1.get(blocked_get, environ_base=env_base)
            assert r_blocked.status_code == 403, f"{blocked_get} ({env_base}) -> {r_blocked.status_code}"

    # 5) cam_paired / overlay_paired 테넌트 세션으로도 무프리픽스 HQ 우회 불가
    c_paired = live_commerce_server.app.test_client()
    with c_paired.session_transaction() as sess:
        sess["cam_paired"] = True
        sess["cam_paired_tenant"] = "guest1"
        sess["cam_paired_epoch"] = tenant_runtime.get_tenant_token_epoch("guest1")
        sess["overlay_paired"] = True
        sess["overlay_paired_tenant"] = "guest1"
        sess["overlay_paired_epoch"] = tenant_runtime.get_tenant_token_epoch("guest1")

    assert c_paired.post(
        "/api/camera/audio?sr=48000&src=mobile_host&cam=1&seq=4",
        data=pcm_payload,
        content_type="application/octet-stream",
        environ_base={"REMOTE_ADDR": "203.0.113.10"},
    ).status_code in (401, 403)
    assert c_paired.get(
        "/api/camera/audio/pull?after_seq=0&v=2",
        environ_base={"REMOTE_ADDR": "203.0.113.10"},
    ).status_code in (401, 403)
    assert c_paired.get(
        "/api/overlay/data",
        environ_base={"REMOTE_ADDR": "203.0.113.10"},
    ).status_code in (401, 403)

    # 6) ADMIN은 비루프백 환경에서도 /guest1/obs/api/camera/* 및 /guest1/obs/api/overlay/* 접근 허용
    for admin_path in (
        "/guest1/obs/api/camera/host-info",
        "/guest1/obs/api/camera/audio/pull?after_seq=0&v=2",
        "/guest1/obs/api/overlay/data",
    ):
        r_adm = c_admin.get(admin_path, environ_base={"REMOTE_ADDR": "203.0.113.10"})
        assert r_adm.status_code == 200, f"ADMIN {admin_path} -> {r_adm.status_code}"


def test_mobile_host_audio_vu_meter_and_preflight_mic_detection(isolated_env):
    """[M3] src=mobile_host 48kHz PCM 수신 시 테넌트 스코프 youtube_direct_streamer VU 메트릭(audio_active, audio_source='mobile', audio_level_pct)과
    /api/studio/preflight 및 studio_assist_core.evaluate_preflight()의 mic_ok 감지가 격리·동작하는지 검증."""
    guest1 = _create_approved_tenant("guest1", "guest1_owner", isolated_env["tmp_dir"])
    other = _create_approved_tenant("other", "other_owner", isolated_env["tmp_dir"])

    c_admin = live_commerce_server.app.test_client()
    c_guest1 = live_commerce_server.app.test_client()
    c_other = live_commerce_server.app.test_client()
    _set_studio_session(c_admin, isolated_env["admin_user"])
    _set_studio_session(c_guest1, guest1)
    _set_studio_session(c_other, other)

    g1_csrf = _extract_csrf_meta(c_guest1.get("/guest1/obs/host/mobile").get_data(as_text=True))
    pcm_payload = _make_pcm16_sine_bytes(freq_hz=520.0, amp=0.45)

    for seq in (1, 2, 3):
        resp = c_guest1.post(
            f"/guest1/obs/api/camera/audio?sr=48000&src=mobile_host&cam=1&seq={seq}",
            data=pcm_payload,
            content_type="application/octet-stream",
            headers={"X-CSRF-Token": g1_csrf},
        )
        assert resp.status_code == 200

    # 1) guest1 상태에만 audio_active / audio_source='mobile' / VU level 반영
    g1_status = c_guest1.get("/guest1/obs/api/youtube/status").get_json()
    g1_rtmp = g1_status["rtmp"]
    assert g1_rtmp["audio_active"] is True
    assert g1_rtmp["audio_source"] == "mobile"
    assert g1_rtmp["audio_level_pct"] > 0.0
    assert g1_rtmp["audio_db"] > -55.0

    # 2) other 및 root(HQ)는 무음 상태 유지
    for cli, url in ((c_other, "/other/obs/api/youtube/status"), (c_admin, "/api/youtube/status")):
        st = cli.get(url).get_json()["rtmp"]
        assert st["audio_active"] is False
        assert st["audio_source"] == "none"
        assert st["audio_level_pct"] == 0.0

    # 3) /guest1/obs/api/studio/preflight -> mic ok=True (other/root -> mic ok=False)
    def _mic_check(client, url: str) -> dict:
        pf = client.get(url).get_json()
        checks = {c["id"]: c for c in pf.get("checks", [])}
        return checks["mic"]

    assert _mic_check(c_guest1, "/guest1/obs/api/studio/preflight")["ok"] is True
    assert _mic_check(c_other, "/other/obs/api/studio/preflight")["ok"] is False
    assert _mic_check(c_admin, "/api/studio/preflight")["ok"] is False

    # 4) studio_assist_core.evaluate_preflight 단위 검증
    pf_off = studio_assist_core.evaluate_preflight(
        camera_channels={},
        vdo_state={},
        audio_diagnostics={"source": "none", "stage1_mic_capture": {"source_code": "none", "packets_total": 0}, "sensitivity": {"level_pct": 0.0}},
        client_cam=False,
        client_mic=False,
        client_mic_db=-100.0,
    )
    assert next(c for c in pf_off["checks"] if c["id"] == "mic")["ok"] is False

    pf_on = studio_assist_core.evaluate_preflight(
        camera_channels={},
        vdo_state={},
        audio_diagnostics={"source": "mobile", "stage1_mic_capture": {"source_code": "mobile", "packets_total": 3}, "sensitivity": {"level_pct": 42.0}},
        client_cam=False,
        client_mic=False,
        client_mic_db=-100.0,
    )
    assert next(c for c in pf_on["checks"] if c["id"] == "mic")["ok"] is True


def test_tenant_mobile_host_audio_to_live_studio_e2e_playwright(isolated_env, monkeypatch):
    """[M3 E2E] /guest1/obs/host/mobile 48kHz PCM 오디오 송출 -> /guest1/obs/live-studio VU 미터(📱 폰 마이크),
    phoneAudioMonitorEnabled(/guest1/obs/api/camera/audio/pull), 사전 점검 마이크 감지(mic_ok) 및 음소거 중단 검증."""
    import threading
    from playwright.sync_api import sync_playwright
    from werkzeug.serving import make_server

    monkeypatch.setattr(database, "sync_to_shopping_mall", lambda *a, **kw: True)
    tenant_user = _create_approved_tenant("guest1", "guest1_owner", isolated_env["tmp_dir"])

    server = make_server("127.0.0.1", 0, live_commerce_server.app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"

    page_errors = []
    console_errors = []
    bad_responses = []
    audio_post_urls = []
    audio_pull_responses = []

    def _attach(page):
        def _on_console(msg):
            if msg.type == "error":
                txt = msg.text or ""
                if "127.0.0.1:5000" in txt or "ERR_CONNECTION_REFUSED" in txt:
                    return
                console_errors.append(txt)

        def _on_resp(resp):
            url = resp.url or ""
            if not url.startswith(base_url) or ":5000/" in url:
                return
            if "/guest1/obs/api/camera/audio/pull" in url and resp.status == 200:
                audio_pull_responses.append({"url": url, "status": resp.status, "seq": resp.headers.get("x-audio-seq")})
            elif "/guest1/obs/api/camera/audio" in url and resp.request.method == "POST" and resp.status == 200:
                audio_post_urls.append(url)
            if resp.status >= 500 or (resp.status >= 400 and resp.status not in (404,)):
                bad_responses.append(f"{resp.status} {url}")
            elif resp.status == 404 and "/favicon.ico" not in url and "/uploads/" not in url:
                bad_responses.append(f"{resp.status} {url}")

        page.on("pageerror", lambda err: page_errors.append(str(err)))
        page.on("console", _on_console)
        page.on("response", _on_resp)

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(viewport={"width": 1280, "height": 800})
            try:
                # 1) 탭 1: /guest1/obs/host/mobile 에서 합성 카메라 + 48kHz 마이크 송출 시작
                mobile_page = context.new_page()
                _attach(mobile_page)

                security_core.rate_limiter._hits.clear()
                mobile_page.goto(f"{base_url}/auth/login", wait_until="domcontentloaded")
                mobile_page.fill('input[name="login_id"], #login_id', tenant_user["username"])
                mobile_page.fill('input[name="password"], #password', "SellerPassword123!")
                with mobile_page.expect_navigation(wait_until="domcontentloaded"):
                    mobile_page.click('button[type="submit"]')

                mobile_page.goto(f"{base_url}/guest1/obs/host/mobile", wait_until="domcontentloaded")
                mobile_page.wait_for_selector("#btnMobileHostCamToggle")
                mobile_page.wait_for_selector("#btnMobileHostMicToggle")

                mobile_page.evaluate(
                    """() => {
                        const c = document.createElement('canvas');
                        c.width = 180;
                        c.height = 320;
                        const ctx = c.getContext('2d');
                        const draw = () => {
                            ctx.fillStyle = '#0f172a';
                            ctx.fillRect(0, 0, 180, 320);
                            ctx.fillStyle = '#4f46e5';
                            ctx.fillRect(30, 50, 120, 220);
                        };
                        draw();
                        window.__fakeCamTimer = setInterval(draw, 80);
                        const vStream = c.captureStream(15);

                        const AC = window.AudioContext || window.webkitAudioContext;
                        const ac = new AC({ sampleRate: 48000 });
                        if (ac.state === 'suspended') ac.resume().catch(() => {});
                        const osc = ac.createOscillator();
                        osc.frequency.value = 440;
                        const gain = ac.createGain();
                        gain.gain.value = 0.35;
                        const dest = ac.createMediaStreamDestination();
                        osc.connect(gain);
                        gain.connect(dest);
                        osc.start();
                        window.__synthAc = ac;
                        window.__synthOsc = osc;

                        const combined = new MediaStream();
                        vStream.getVideoTracks().forEach(t => combined.addTrack(t));
                        dest.stream.getAudioTracks().forEach(t => combined.addTrack(t));

                        if (!navigator.mediaDevices) {
                            Object.defineProperty(navigator, 'mediaDevices', { configurable: true, value: {} });
                        }
                        Object.defineProperty(navigator.mediaDevices, 'getUserMedia', {
                            configurable: true,
                            value: async (constraints) => {
                                if (constraints && constraints.audio === false) {
                                    return vStream;
                                }
                                return combined;
                            }
                        });
                    }"""
                )

                with mobile_page.expect_response(
                    lambda r: "/guest1/obs/api/camera/audio" in r.url and "/pull" not in r.url and r.request.method == "POST" and r.status == 200,
                    timeout=8000,
                ):
                    mobile_page.click("#btnMobileHostCamToggle")

                assert len(audio_post_urls) >= 1
                assert "src=mobile_host" in audio_post_urls[0]

                # 2) 탭 2: /guest1/obs/live-studio 에서 VU 미터, 폰 음성 듣기(pull), 사전점검 마이크 감지 확인
                studio_page = context.new_page()
                _attach(studio_page)
                studio_page.goto(f"{base_url}/guest1/obs/live-studio", wait_until="domcontentloaded")
                studio_page.wait_for_selector("#unifiedWorkspace")
                studio_page.wait_for_selector("#ytTelMicSourceBadge")
                studio_page.wait_for_selector("#btnQuickPhoneAudioMonitor")

                studio_page.wait_for_function(
                    """() => {
                        const badge = document.getElementById('ytTelMicSourceBadge');
                        const telVu = document.getElementById('ytTelVuTrack');
                        const cardVu = document.getElementById('ytCardVuTrack');
                        const tel = window.getStudioTelemetryState ? window.getStudioTelemetryState() : null;
                        const sig = window.StudioAssist && window.StudioAssist.getClientMediaSignals
                            ? window.StudioAssist.getClientMediaSignals()
                            : null;
                        const hasLitTel = !!(telVu && telVu.querySelector('.on-green, .on-yellow, .on-red'));
                        const hasLitCard = !!(cardVu && cardVu.querySelector('.on-green, .on-yellow, .on-red'));
                        return badge && badge.textContent.includes('폰 마이크')
                            && hasLitTel && hasLitCard
                            && tel && tel.micSource === 'mobile' && tel.audioLevelPct > 0
                            && sig && sig.client_mic === '1';
                    }""",
                    timeout=10000,
                )

                # phoneAudioMonitorEnabled 활성화 -> /guest1/obs/api/camera/audio/pull?after_seq=...&v=2 풀링 확인
                studio_page.click("#btnQuickPhoneAudioMonitor")
                studio_page.wait_for_function(
                    """() => {
                        const btn = document.getElementById('btnQuickPhoneAudioMonitor');
                        return btn && btn.textContent.includes('폰 음성 듣기 (');
                    }""",
                    timeout=5000,
                )
                for _ in range(50):
                    if len(audio_pull_responses) >= 1:
                        break
                    studio_page.wait_for_timeout(100)
                assert len(audio_pull_responses) >= 1, "/guest1/obs/api/camera/audio/pull 요청이 발생하지 않았습니다."
                assert "/guest1/obs/api/camera/audio/pull" in audio_pull_responses[0]["url"]

                # 사전 점검(preflight) 마이크 감지 확인
                preflight_res = studio_page.evaluate(
                    """async () => {
                        const sig = window.StudioAssist.getClientMediaSignals();
                        const qs = new URLSearchParams(sig).toString();
                        const r = await fetch('/guest1/obs/api/studio/preflight?' + qs);
                        return await r.json();
                    }"""
                )
                mic_chk = next(c for c in preflight_res["checks"] if c["id"] == "mic")
                assert mic_chk["ok"] is True, preflight_res

                # 3) 모바일 호스트에서 음소거 시 오디오 업로드 중단 확인
                mobile_page.click("#btnMobileHostMicToggle")
                mobile_page.wait_for_function(
                    "() => document.getElementById('btnMobileHostMicToggle').textContent.includes('마이크 꺼짐')",
                    timeout=4000,
                )
                posts_after_mute = len(audio_post_urls)
                mobile_page.wait_for_timeout(450)
                assert len(audio_post_urls) == posts_after_mute

                mobile_page.click("#btnMobileHostCamToggle")
                mobile_page.evaluate(
                    """() => {
                        if (window.__fakeCamTimer) clearInterval(window.__fakeCamTimer);
                        try { if (window.__synthOsc) window.__synthOsc.stop(); } catch (e) {}
                        try { if (window.__synthAc) window.__synthAc.close(); } catch (e) {}
                    }"""
                )
                assert page_errors == [], f"pageerror: {page_errors}"
                assert console_errors == [], f"console.error: {console_errors}"
                assert bad_responses == [], f"bad HTTP responses: {bad_responses}"
            finally:
                context.close()
                browser.close()
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js runtime required for local_agent_bridge.js VM check")
def test_local_agent_bridge_protocol_and_recheck_ux_via_node():
    """[P0-3] local_agent_bridge.js onTriggerLocalAgentProtocol() 및 checkLocalAgentHealthNow() UX/진단/중복방지 계약 검증."""
    common_js_path = os.path.join(ROOT_DIR, "static", "js", "studio_common.js")
    bridge_js_path = os.path.join(ROOT_DIR, "static", "js", "local_agent_bridge.js")

    js_probe = r"""
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

function makeEl(id, initialHtml = '') {
    return {
        id,
        innerHTML: initialHtml,
        title: '',
        disabled: false,
        dataset: {},
        style: {},
        attrs: {},
        setAttribute(k, v) { this.attrs[k] = String(v); },
        removeAttribute(k) { delete this.attrs[k]; },
    };
}

function createHarness({ protocol = 'http:', hostname = 'live.example.com', obsBase = '/guest1/obs' } = {}) {
    const toasts = [];
    const intervals = new Map();
    const clearedIntervals = [];
    let nextTimerId = 1;
    let fetchHandler = async () => ({ ok: false, status: 503, json: async () => ({}) });

    const elements = {
        btnLocalAgentZeroTrafficBadge: makeEl('btnLocalAgentZeroTrafficBadge'),
        localAgentZeroTrafficModal: makeEl('localAgentZeroTrafficModal'),
        localAgentModalStatusBox: makeEl('localAgentModalStatusBox'),
        localAgentModalActionHint: makeEl('localAgentModalActionHint'),
        btnTriggerLocalAgentProtocol: makeEl('btnTriggerLocalAgentProtocol', '🚀 로컬 에이전트 원클릭 실행 (golabang-agent://)'),
        btnRecheckLocalAgentHealth: makeEl('btnRecheckLocalAgentHealth', '🔄 연결 상태 다시 확인'),
    };
    elements.localAgentZeroTrafficModal.style.display = 'flex';
    elements.localAgentModalActionHint.style.display = 'none';

    const sandbox = {
        console, URL, Date, Math, Number, String, Boolean, Array, Object, Set, Map, Promise, AbortController,
        setTimeout: (fn, _ms) => {
            const id = nextTimerId++;
            return id;
        },
        clearTimeout: () => {},
        setInterval: (fn, ms) => {
            const id = nextTimerId++;
            intervals.set(id, { id, fn, ms });
            return id;
        },
        clearInterval: (id) => {
            if (intervals.has(id)) {
                intervals.delete(id);
                clearedIntervals.push(id);
            }
        },
        fetch: (url, init) => fetchHandler(String(url), init || {}),
        showToast: (msg) => { toasts.push(String(msg)); },
        navigator: {},
        document: {
            querySelector: (sel) => (
                sel === 'meta[name="obs-base-url"]' && obsBase
                    ? { getAttribute: () => obsBase }
                    : null
            ),
            querySelectorAll: () => [],
            getElementById: (id) => elements[id] || null,
            addEventListener: () => {},
            visibilityState: 'visible',
        },
        location: {
            hostname,
            pathname: `${obsBase}/live-studio`,
            origin: `${protocol}//${hostname}`,
            protocol,
        },
        __OBS_BASE_URL__: obsBase,
    };
    sandbox.window = sandbox;
    sandbox.globalThis = sandbox;
    vm.runInNewContext(fs.readFileSync(process.env.COMMON_JS_PATH, 'utf8'), sandbox);
    vm.runInNewContext(fs.readFileSync(process.env.BRIDGE_JS_PATH, 'utf8'), sandbox);

    return {
        sandbox,
        elements,
        toasts,
        intervals,
        clearedIntervals,
        setFetchHandler: (fn) => { fetchHandler = fn; },
        getProtocolTimers: () => Array.from(intervals.values()).filter(t => t.ms === 1200),
        tickInterval: async (timer) => { await timer.fn(); },
    };
}

// =========================================================
// A. onTriggerLocalAgentProtocol() 단위 검증
// =========================================================
{
    // A-1) 즉시 토스트 + 대기 표시 + 중복 클릭 시 이전 타이머 교체 + 성공 시 모달 닫기/복원/완료 토스트
    const h = createHarness({ protocol: 'http:' });
    let healthReady = false;
    h.setFetchHandler(async (url) => {
        if (healthReady && url.includes('127.0.0.1:5000/api/agent/health')) {
            return {
                ok: true,
                status: 200,
                json: async () => ({ status: 'ok', local_ip: '192.168.0.55', https_port: 5443, ffmpeg_available: true }),
            };
        }
        return { ok: false, status: 503, json: async () => ({}) };
    });

    h.sandbox.onTriggerLocalAgentProtocol();
    assert.equal(h.toasts.length, 1);
    assert.ok(h.toasts[0].includes('요청'), `즉시 토스트 누락: ${h.toasts[0]}`);
    assert.ok(h.elements.localAgentModalActionHint.innerHTML.includes('⏳'), '대기 힌트 누락');
    assert.ok(h.elements.btnTriggerLocalAgentProtocol.innerHTML.includes('⏳'), '버튼 대기 텍스트 누락');
    assert.equal(h.elements.btnTriggerLocalAgentProtocol.attrs['aria-busy'], 'true');
    assert.equal(h.elements.btnTriggerLocalAgentProtocol.dataset.origHtml, '🚀 로컬 에이전트 원클릭 실행 (golabang-agent://)');

    const firstTimers = h.getProtocolTimers();
    assert.equal(firstTimers.length, 1);
    const firstId = firstTimers[0].id;

    // 중복 클릭: 이전 폴러는 clearInterval 되고 단일 폴러만 유지, origHtml 보존
    h.sandbox.onTriggerLocalAgentProtocol();
    assert.ok(h.clearedIntervals.includes(firstId), '중복 클릭 시 이전 폴러가 정리되지 않음');
    const secondTimers = h.getProtocolTimers();
    assert.equal(secondTimers.length, 1);
    assert.notEqual(secondTimers[0].id, firstId);
    assert.equal(h.elements.btnTriggerLocalAgentProtocol.dataset.origHtml, '🚀 로컬 에이전트 원클릭 실행 (golabang-agent://)');

    // 1회 실패 후 2회차 성공
    await h.tickInterval(secondTimers[0]);
    assert.ok(h.elements.localAgentModalActionHint.innerHTML.includes('1/10'));
    healthReady = true;
    await h.tickInterval(secondTimers[0]);

    assert.equal(h.getProtocolTimers().length, 0, '성공 후 폴링 타이머가 정지되지 않음');
    assert.equal(h.elements.localAgentZeroTrafficModal.style.display, 'none', '성공 후 모달이 닫히지 않음');
    assert.equal(h.elements.btnTriggerLocalAgentProtocol.innerHTML, '🚀 로컬 에이전트 원클릭 실행 (golabang-agent://)');
    assert.equal(h.elements.btnTriggerLocalAgentProtocol.attrs['aria-busy'], undefined);
    assert.equal(h.sandbox.__ZERO_TRAFFIC_AGENT_BRIDGE__.connected, true);
    assert.ok(h.elements.btnLocalAgentZeroTrafficBadge.innerHTML.includes('로컬 직결'));
    assert.ok(h.toasts[h.toasts.length - 1].includes('완료'), `완료 토스트 누락: ${h.toasts[h.toasts.length - 1]}`);
}

{
    // A-2) 10회 타임아웃: 폴링 중단 + 버튼 복원 + 원인 진단 문구 + 경고 토스트
    const h = createHarness({ protocol: 'http:' });
    h.setFetchHandler(async () => ({ ok: false, status: 503, json: async () => ({}) }));

    h.sandbox.onTriggerLocalAgentProtocol();
    const timers = h.getProtocolTimers();
    assert.equal(timers.length, 1);
    for (let i = 0; i < 10; i++) {
        await h.tickInterval(timers[0]);
    }

    assert.equal(h.getProtocolTimers().length, 0, '10회 타임아웃 후 폴링이 중단되지 않음');
    assert.equal(h.elements.btnTriggerLocalAgentProtocol.innerHTML, '🚀 로컬 에이전트 원클릭 실행 (golabang-agent://)');
    assert.equal(h.elements.btnTriggerLocalAgentProtocol.attrs['aria-busy'], undefined);
    const hint = h.elements.localAgentModalActionHint.innerHTML;
    assert.ok(hint.includes('register_agent_protocol.bat'), `진단 안내(register_agent_protocol.bat) 누락: ${hint}`);
    assert.ok(hint.includes('start_local_agent.bat'), `진단 안내(start_local_agent.bat) 누락: ${hint}`);
    assert.ok(h.toasts[h.toasts.length - 1].includes('응답이 없습니다'), `경고 토스트 누락: ${h.toasts[h.toasts.length - 1]}`);
}

{
    // A-3) 모달 닫기 시 진행 중인 in-flight 프로브가 재오픈된 모달을 닫지 않는지 검증
    const h = createHarness({ protocol: 'http:' });
    let resolveProbe = null;
    h.setFetchHandler((url) => {
        if (url === '/guest1/obs/api/camera/host-info') {
            return Promise.resolve({
                ok: true,
                status: 200,
                json: async () => ({ local_bridge_connected: false }),
            });
        }
        return new Promise((resolve) => {
            resolveProbe = () => resolve({
                ok: true,
                status: 200,
                json: async () => ({ status: 'ok', local_ip: '192.168.0.77', ffmpeg_available: true }),
            });
        });
    });

    h.sandbox.onTriggerLocalAgentProtocol();
    const timer = h.getProtocolTimers()[0];
    const tickPromise = h.tickInterval(timer);

    // /api/camera/host-info 이후 127.0.0.1:5000 프로브 진입까지 마이크로태스크 대기
    for (let i = 0; i < 10 && !resolveProbe; i++) {
        await Promise.resolve();
    }
    assert.ok(resolveProbe, 'in-flight probe not initiated');

    // 응답 도착 전 모달 닫기 -> 폴링 취소 & 버튼 복원 -> 모달 재오픈
    h.sandbox.closeLocalAgentZeroTrafficModal();
    assert.equal(h.getProtocolTimers().length, 0);
    assert.equal(h.elements.btnTriggerLocalAgentProtocol.innerHTML, '🚀 로컬 에이전트 원클릭 실행 (golabang-agent://)');
    h.elements.localAgentZeroTrafficModal.style.display = 'flex';

    resolveProbe();
    await tickPromise;
    assert.equal(h.elements.localAgentZeroTrafficModal.style.display, 'flex', 'stale 프로브가 재오픈된 모달을 닫음');
}

// =========================================================
// B. checkLocalAgentHealthNow() 3가지 케이스 검증
// =========================================================
{
    // B-1) 미연결 케이스: 확인 중 버튼 disabled/'⏳ 확인 중...' -> 복원, 동시 재진입 차단, 상태박스/힌트/경고 토스트
    const h = createHarness({ protocol: 'http:' });
    let resolveFetch = null;
    let agentProbeCalls = 0;
    h.setFetchHandler((url) => {
        if (url === '/guest1/obs/api/camera/host-info') {
            return Promise.resolve({ ok: false, status: 503, json: async () => ({}) });
        }
        agentProbeCalls += 1;
        if (agentProbeCalls === 1) {
            return new Promise((resolve) => {
                resolveFetch = () => resolve({ ok: false, status: 503, json: async () => ({}) });
            });
        }
        return Promise.resolve({ ok: false, status: 503, json: async () => ({}) });
    });

    const p1 = h.sandbox.checkLocalAgentHealthNow();
    assert.equal(h.elements.btnRecheckLocalAgentHealth.disabled, true);
    assert.ok(h.elements.btnRecheckLocalAgentHealth.innerHTML.includes('⏳ 확인 중'));

    for (let i = 0; i < 10 && !resolveFetch; i++) {
        await Promise.resolve();
    }
    assert.ok(resolveFetch, 'agent health probe not initiated');

    // 동시 재진입 무시
    const p2 = h.sandbox.checkLocalAgentHealthNow();
    assert.equal(agentProbeCalls, 1);

    resolveFetch();
    await p1;
    await p2;

    assert.equal(h.elements.btnRecheckLocalAgentHealth.disabled, false);
    assert.equal(h.elements.btnRecheckLocalAgentHealth.innerHTML, '🔄 연결 상태 다시 확인');
    const st = h.sandbox.__ZERO_TRAFFIC_AGENT_BRIDGE__;
    assert.equal(st.connected, false);
    assert.equal(st.cloudBridgeActive, false);
    assert.ok(st.lastCheckTs > 0);
    const box = h.elements.localAgentModalStatusBox.innerHTML;
    assert.ok(box.includes('마지막 확인 시각'), `상태 박스 마지막 확인 누락: ${box}`);
    assert.ok(box.includes('register_agent_protocol.bat') && box.includes('start_local_agent.bat'), `복구 안내 누락: ${box}`);
    assert.ok(h.elements.localAgentModalActionHint.innerHTML.includes('start_local_agent.bat'));
    assert.ok(h.toasts[h.toasts.length - 1].includes('연결이 확인되지 않았습니다'));
}

{
    // B-2) 클라우드 역방향 브릿지 케이스 (http: 원격 호스트 + /api/camera/host-info -> local_bridge_connected: true)
    const h = createHarness({ protocol: 'http:' });
    let bridgeOk = true;
    h.setFetchHandler(async (url) => {
        if (url === '/guest1/obs/api/camera/host-info') {
            if (bridgeOk) {
                return {
                    ok: true,
                    status: 200,
                    json: async () => ({ local_bridge_connected: true, local_ip: '192.168.0.10', https_port: 5443 }),
                };
            }
            return { ok: true, status: 200, json: async () => ({ local_bridge_connected: false }) };
        }
        return { ok: false, status: 503, json: async () => ({}) };
    });

    await h.sandbox.checkLocalAgentHealthNow();
    const st = h.sandbox.__ZERO_TRAFFIC_AGENT_BRIDGE__;
    assert.equal(st.cloudBridgeActive, true);
    assert.equal(st.connected, false);
    assert.ok(h.elements.localAgentModalStatusBox.innerHTML.includes('클라우드 역방향 브릿지'));
    assert.ok(h.toasts[h.toasts.length - 1].includes('클라우드 역방향 브릿지'));

    // 이후 브릿지 끊김 시 cloudBridgeActive false로 초기화
    bridgeOk = false;
    await h.sandbox.checkLocalAgentHealthNow();
    assert.equal(st.cloudBridgeActive, false);
}

{
    // B-3) 로컬 직결 케이스 (http://127.0.0.1:5000/api/agent/health -> status: 'ok')
    const h = createHarness({ protocol: 'http:' });
    h.setFetchHandler(async (url) => {
        if (url === '/guest1/obs/api/camera/host-info') {
            return { ok: true, status: 200, json: async () => ({ local_bridge_connected: false }) };
        }
        if (url.startsWith('http://127.0.0.1:5000/api/agent/health')) {
            return {
                ok: true,
                status: 200,
                json: async () => ({ status: 'ok', local_ip: '192.168.0.20', https_port: 5443, ffmpeg_available: true }),
            };
        }
        return { ok: false, status: 404, json: async () => ({}) };
    });

    await h.sandbox.checkLocalAgentHealthNow();
    const st = h.sandbox.__ZERO_TRAFFIC_AGENT_BRIDGE__;
    assert.equal(st.connected, true);
    assert.equal(st.cloudBridgeActive, false);
    assert.ok(h.elements.localAgentModalStatusBox.innerHTML.includes('127.0.0.1:5000 직결'));
    assert.ok(h.toasts[h.toasts.length - 1].includes('127.0.0.1:5000'));
}

console.log('BRIDGE_PROTOCOL_RECHECK_OK');
"""
    env = dict(os.environ, COMMON_JS_PATH=common_js_path, BRIDGE_JS_PATH=bridge_js_path)
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", js_probe],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=15,
    )
    assert proc.returncode == 0, f"Node protocol/recheck probe failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}"
    assert "BRIDGE_PROTOCOL_RECHECK_OK" in proc.stdout
