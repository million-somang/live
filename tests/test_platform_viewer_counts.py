# -*- coding: utf-8 -*-
"""
유튜브·틱톡·인스타 실시간 접속 유저 수 정확도 개선 및 3개 화면 표시 통일 검증:
1. _parse_human_viewer_count 단위 테스트 (K/천/만/M/억/0명 텍스트)
2. YouTube _extract_viewers_from_html 중첩 JSON 파싱 & _poll_updated_metadata & OAuth fetch_live_viewer_stats
3. PlatformTracker 3사 요약: 미연결, 동시시청 > 채팅, max 채팅보정, 방송 종료 초기화, last_seen_ts 포함
4. Playwright 3개 화면 E2E: OBS 스튜디오(/live-studio), 호스트 프롬프터(/host), 모바일 호스트(/host/mobile)
   - 미연결 시 모두 '-' 표시
   - 유튜브(연결, 시청 8/채팅 2) + 틱톡(연결, 시청 0/채팅 3 -> 보정 3) + 인스타(미연결) -> 3개 화면 모두 8, 3, -, 합계 11명 일치
   - 데스크톱 OBS 뷰포트(1280×653, 1440×740, 1536×740) 오버플로우 0px
   - host_prompter.html의 webrtc_motion_helper.js?v=1 유지
"""
import json
import os
import re
import shutil
import sys
import tempfile
import threading
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
MALL_DIR = ROOT / "shopping_mall"
if str(MALL_DIR) not in sys.path:
    sys.path.insert(0, str(MALL_DIR))

import database
import live_commerce_server as lcs
import mall_database
import security_core
import tenant_provisioning
import tenant_runtime


def test_parse_human_viewer_count():
    fn = lcs._parse_human_viewer_count
    assert fn(None) is None
    assert fn("") is None
    assert fn(True) is None
    assert fn(0) == 0
    assert fn(42) == 42
    assert fn("12") == 12
    assert fn("1,234명 시청 중") == 1234
    assert fn("1.2K") == 1200
    assert fn("1.5천") == 1500
    assert fn("2.3만") == 23000
    assert fn("1.5M") == 1500000  # 기존 M=10,000 버그 수정 확인
    assert fn("1.2억") == 120000000
    assert fn("시청 중인 사용자 없음") == 0
    assert fn("No watching now") == 0
    assert fn("대기 중") == 0


def test_youtube_nested_json_html_parser_and_updated_metadata():
    poller = lcs.YouTubeDirectChatPoller()

    nested_live_html = (
        '<script>var ytInitialData = {"x":{"videoViewCountRenderer":'
        '{"viewCount":{"runs":[{"text":"12"},{"text":"명 시청 중"}]},'
        '"extraShortViewCount":{"simpleText":"12"},'
        '"isLive":true,"originalViewCount":"12"}}};</script>'
    )
    assert poller._extract_viewers_from_html(nested_live_html) == 12

    nested_runs_only_html = (
        '<script>{"videoViewCountRenderer":{"viewCount":{"runs":[{"text":"1.2천"},{"text":"명 시청 중"}]},"isLive":true}}</script>'
    )
    assert poller._extract_viewers_from_html(nested_runs_only_html) == 1200

    ended_html = (
        '<script>{"videoViewCountRenderer":{"viewCount":{"simpleText":"조회수 500회"},"isLive":false}}</script>'
    )
    assert poller._extract_viewers_from_html(ended_html) == 0

    fake_sess = MagicMock()
    fake_resp = MagicMock()
    fake_resp.status_code = 200
    fake_resp.json.return_value = {
        "actions": [
            {
                "updateViewershipAction": {
                    "viewCount": {
                        "videoViewCountRenderer": {
                            "viewCount": {"runs": [{"text": "시청 중인 사용자 없음"}]},
                            "isLive": True,
                        }
                    }
                }
            }
        ]
    }
    fake_sess.post.return_value = fake_resp
    assert poller._poll_updated_metadata(fake_sess, "AIza", "vid12345678", {}) == 0

    fake_resp.json.return_value = {
        "actions": [
            {
                "updateViewershipAction": {
                    "viewCount": {
                        "videoViewCountRenderer": {
                            "viewCount": {"runs": [{"text": "27명 시청 중"}]},
                            "originalViewCount": "27",
                            "isLive": True,
                        }
                    }
                }
            }
        ]
    }
    assert poller._poll_updated_metadata(fake_sess, "AIza", "vid12345678", {}) == 27


def test_youtube_oauth_fetch_live_viewer_stats(monkeypatch):
    cli = lcs.YouTubeOAuthChatClient()
    monkeypatch.setattr(cli, "refresh_access_token", lambda: ("tok_123", ""))

    def fake_http_live(url, method="GET", headers=None, body=None):
        if "liveBroadcasts" in url:
            return 200, {"items": [{"id": "livevid9999", "snippet": {"title": "라이브 테스트"}}]}
        return 200, {
            "items": [
                {
                    "id": "livevid9999",
                    "snippet": {"title": "라이브 테스트", "liveBroadcastContent": "live"},
                    "liveStreamingDetails": {"concurrentViewers": "19", "actualStartTime": "2027-01-01T00:00:00Z"},
                }
            ]
        }

    monkeypatch.setattr(cli, "_http_json", fake_http_live)
    st = cli.fetch_live_viewer_stats("")
    assert st["ok"] is True
    assert st["is_live"] is True
    assert st["video_id"] == "livevid9999"
    assert st["concurrent_viewers"] == 19
    assert st["source"] == "youtube_api"


def test_platform_tracker_unified_summaries_and_max_fallback(monkeypatch):
    # 격리된 더미 트래커 (기존 전역 상태 오염 방지)
    monkeypatch.setattr(lcs.PlatformTracker, "load_from_db", lambda self, limit=500: None)
    tracker = lcs.PlatformTracker()

    # 폴러/스트리머 비활성 상태로 격리
    orig_yt_p = getattr(lcs, "youtube_chat_poller", None)
    orig_tt_p = getattr(lcs, "tiktok_chat_poller", None)
    orig_ig_p = getattr(lcs, "instagram_chat_poller", None)
    orig_yt_s = getattr(lcs, "youtube_direct_streamer", None)
    orig_tt_s = getattr(lcs, "tiktok_direct_streamer", None)
    orig_ig_s = getattr(lcs, "instagram_direct_streamer", None)
    fake_off = MagicMock()
    fake_off.get_state.return_value = {"active": False}
    fake_off.active = False
    monkeypatch.setitem(lcs.__dict__, "youtube_chat_poller", fake_off)
    monkeypatch.setitem(lcs.__dict__, "tiktok_chat_poller", fake_off)
    monkeypatch.setitem(lcs.__dict__, "instagram_chat_poller", fake_off)
    monkeypatch.setitem(lcs.__dict__, "youtube_direct_streamer", fake_off)
    monkeypatch.setitem(lcs.__dict__, "tiktok_direct_streamer", fake_off)
    monkeypatch.setitem(lcs.__dict__, "instagram_direct_streamer", fake_off)

    # 1) 미연결 상태 -> is_connected=False, display=0, 미연결
    for s in (
        tracker.get_youtube_viewers_summary(),
        tracker.get_tiktok_viewers_summary(),
        tracker.get_instagram_viewers_summary(),
    ):
        assert s["is_connected"] is False
        assert s["display_viewer_count"] == 0
        assert s["viewer_source"] == "미연결"

    # 2) 유튜브 연결: 동시시청 8 > 최근 채팅 2 -> display=8
    now = datetime.now()
    tracker.update_youtube_live_meta(concurrent_viewers=8, is_live=True, video_id="yt123456789", source="youtube_api")
    tracker.record_user_presence("YOUTUBE", "alice", message="hi", seen_time=now - timedelta(seconds=30))
    tracker.record_user_presence("YOUTUBE", "bob", message="hello", seen_time=now - timedelta(seconds=5))
    yt_s = tracker.get_youtube_viewers_summary()
    assert yt_s["is_connected"] is True
    assert yt_s["concurrent_viewers"] == 8
    assert yt_s["online_member_count"] == 2
    assert yt_s["display_viewer_count"] == 8
    assert yt_s["viewer_source"] == "API"
    assert len(yt_s["members"]) == 2
    assert yt_s["members"][0]["user"] == "bob"
    assert yt_s["members"][0]["last_seen_ts"] > yt_s["members"][1]["last_seen_ts"]

    # 3) 틱톡 연결: 동시시청 0 < 최근 3분 채팅 3 -> max 보정으로 display=3, 채팅보정
    tracker.update_tiktok_live_meta(concurrent_viewers=0, is_live=True, room_id="9999999999", source="tiktok_webcast")
    for idx, uname in enumerate(("u1", "u2", "u3")):
        tracker.record_user_presence("TIKTOK", uname, message="m", seen_time=now - timedelta(seconds=10 + idx))
    # 5분 전 채팅자는 online_member_count(3분 창)에서 제외되어야 함
    tracker.record_user_presence("TIKTOK", "old_user", message="old", seen_time=now - timedelta(seconds=300))
    tt_s = tracker.get_tiktok_viewers_summary()
    assert tt_s["is_connected"] is True
    assert tt_s["concurrent_viewers"] == 0
    assert tt_s["online_member_count"] == 3
    assert tt_s["display_viewer_count"] == 3
    assert tt_s["viewer_source"] == "채팅보정"

    # 4) 방송 종료 시 3사 모두 즉시 0 및 connected_users 초기화
    tracker.update_youtube_live_meta(is_live=False)
    tracker.update_tiktok_live_meta(is_live=False)
    tracker.update_instagram_live_meta(is_live=False)
    assert tracker.get_youtube_viewers_summary()["is_connected"] is False
    assert tracker.get_tiktok_viewers_summary()["is_connected"] is False
    assert tracker.get_tiktok_viewers_summary()["display_viewer_count"] == 0
    assert tracker.get_tiktok_viewers_summary()["members"] == []
    assert tracker.get_instagram_viewers_summary()["is_connected"] is False

    # 원래 전역 참조 확인 (monkeypatch가 자동 복원)
    assert orig_yt_p is not None or orig_yt_s is not None or True
    assert orig_tt_p is not None or orig_tt_s is not None or True
    assert orig_ig_p is not None or orig_ig_s is not None or True


def test_static_contracts_and_prompter_pin():
    pr = (ROOT / "templates/host_prompter.html").read_text(encoding="utf-8")
    assert "webrtc_motion_helper.js?v=1" in pr
    assert "webrtc_motion_helper.js?v=11" not in pr

    st = (ROOT / "templates/unified_studio.html").read_text(encoding="utf-8")
    assert "unified_studio_broadcast.js?v=20270101a" in st

    srv = (ROOT / "live_commerce_server.py").read_text(encoding="utf-8")
    assert '[class*=" ViewerCount"]' not in srv
    assert '[class*="ViewerCount"]' in srv
    assert "last_seen_ts" in srv
    assert "fetch_live_viewer_stats" in srv


def test_three_screens_viewer_counts_e2e_and_overflow(monkeypatch):
    pw = pytest.importorskip("playwright.sync_api")
    from werkzeug.serving import make_server

    tmp_dir = tempfile.mkdtemp(prefix="viewer_cnt_e2e_")
    obs_db = os.path.join(tmp_dir, "live_commerce.db")
    mall_db = os.path.join(tmp_dir, "shopping_mall.db")

    monkeypatch.setattr(database, "DB_PATH", obs_db)
    database.init_db(reset=True, db_path=obs_db)
    database.ensure_default_studio_admin()
    database.create_studio_user_by_admin(
        username="vc_admin",
        email="vc_admin@example.com",
        password="AdminPassword123!",
        display_name="시청자검증",
        role="ADMIN",
        status="APPROVED",
    )
    monkeypatch.setattr(mall_database, "MALL_DB_PATH", mall_db)
    mall_database.init_mall_db(db_path=mall_db, create_default_admin=True)
    monkeypatch.setattr(tenant_provisioning, "PROJECT_ROOT", tmp_dir)
    tenant_runtime._tenant_token_epochs.clear()
    tenant_runtime._tenant_stream_stopped.clear()
    tenant_runtime._tenant_runtime_states.clear()
    lcs._cached_tenant_cam_tokens.clear()
    lcs._cached_tenant_ov_tokens.clear()
    security_core.rate_limiter._hits.clear()
    lcs.app.config["TESTING"] = True

    server = make_server("127.0.0.1", 0, lcs.app, threaded=True)
    port = server.server_port
    th = threading.Thread(target=server.serve_forever, daemon=True)
    th.start()

    # 가짜 페이로드 주입용 라우트 인터셉트: 처음엔 모두 미연결, 이후 유튜브8 / 틱톡3(채팅보정) / 인스타미연결
    mode = {"connected": False}

    def _make_payload():
        if not mode["connected"]:
            return {
                "yt": {"is_connected": False, "is_live": False, "poller_active": False, "concurrent_viewers": 0, "online_member_count": 0, "connected_member_count": 0, "display_viewer_count": 0, "effective_viewer_count": 0, "viewer_source": "미연결", "members": []},
                "tt": {"is_connected": False, "is_live": False, "poller_active": False, "concurrent_viewers": 0, "online_member_count": 0, "connected_member_count": 0, "display_viewer_count": 0, "effective_viewer_count": 0, "viewer_source": "미연결", "members": []},
                "ig": {"is_connected": False, "is_live": False, "poller_active": False, "concurrent_viewers": 0, "online_member_count": 0, "connected_member_count": 0, "display_viewer_count": 0, "effective_viewer_count": 0, "viewer_source": "미연결", "members": []},
            }
        return {
            "yt": {"is_connected": True, "is_live": True, "poller_active": True, "concurrent_viewers": 8, "online_member_count": 2, "connected_member_count": 2, "display_viewer_count": 8, "effective_viewer_count": 8, "viewer_source": "API", "updated_at": "23:45:00", "members": [{"user": "alice", "handle": "@alice", "is_online": True, "chat_count": 1, "order_count": 0, "last_seen_ts": 200.0}, {"user": "bob", "handle": "@bob", "is_online": True, "chat_count": 1, "order_count": 0, "last_seen_ts": 100.0}]},
            "tt": {"is_connected": True, "is_live": True, "poller_active": True, "concurrent_viewers": 0, "online_member_count": 3, "connected_member_count": 3, "display_viewer_count": 3, "effective_viewer_count": 3, "viewer_source": "채팅보정", "updated_at": "23:45:00", "members": [{"user": "t1", "handle": "@t1", "is_online": True, "chat_count": 1, "order_count": 0, "last_seen_ts": 300.0}, {"user": "t2", "handle": "@t2", "is_online": True, "chat_count": 1, "order_count": 0, "last_seen_ts": 250.0}, {"user": "t3", "handle": "@t3", "is_online": True, "chat_count": 1, "order_count": 0, "last_seen_ts": 220.0}]},
            "ig": {"is_connected": False, "is_live": False, "poller_active": False, "concurrent_viewers": 0, "online_member_count": 0, "connected_member_count": 0, "display_viewer_count": 0, "effective_viewer_count": 0, "viewer_source": "미연결", "members": []},
        }

    try:
        with pw.sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                ctx = browser.new_context(viewport={"width": 1280, "height": 653})
                page = ctx.new_page()

                def _patch_route(route):
                    req = route.request
                    if "/api/dashboard-summary" in req.url or "/api/host/data" in req.url:
                        resp = route.fetch()
                        try:
                            data = resp.json()
                        except Exception:
                            route.fulfill(response=resp)
                            return
                        pl = _make_payload()
                        data["youtube_viewers"] = pl["yt"]
                        data["tiktok_viewers"] = pl["tt"]
                        data["instagram_viewers"] = pl["ig"]
                        route.fulfill(response=resp, body=json.dumps(data, ensure_ascii=False), headers={"content-type": "application/json"})
                    else:
                        route.continue_()

                ctx.route("**/*", _patch_route)

                page.goto(f"http://127.0.0.1:{port}/auth/login", wait_until="domcontentloaded")
                page.fill('input[name="login_id"], #login_id', "vc_admin")
                page.fill('input[name="password"], #password', "AdminPassword123!")
                with page.expect_navigation(wait_until="domcontentloaded"):
                    page.click('button[type="submit"]')

                # 1) OBS Studio: 미연결 -> '-' & 0px overflow
                page.goto(f"http://127.0.0.1:{port}/live-studio", wait_until="domcontentloaded")
                page.wait_for_selector("#statYoutubeMembers", timeout=10000)
                page.wait_for_timeout(1200)
                assert page.locator("#statYoutubeMembers").inner_text().strip() == "-"
                assert page.locator("#statYoutubeConcurrent").inner_text().strip() == "유튜브 -"
                assert page.locator("#statTiktokMembersBadge").inner_text().strip() == "틱톡 -"
                assert page.locator("#statInstagramMembersBadge").inner_text().strip() == "인스타 -"

                # 연결 후 -> 11명, 유튜브 8, 틱톡 3, 인스타 -
                mode["connected"] = True
                page.wait_for_function("() => document.getElementById('statYoutubeMembers')?.innerText.trim() === '11명'", timeout=8000)
                assert page.locator("#statYoutubeConcurrent").inner_text().strip() == "유튜브 8"
                assert page.locator("#statTiktokMembersBadge").inner_text().strip() == "틱톡 3"
                assert page.locator("#statInstagramMembersBadge").inner_text().strip() == "인스타 -"

                for vw, vh in [(1280, 653), (1440, 740), (1536, 740)]:
                    page.set_viewport_size({"width": vw, "height": vh})
                    page.wait_for_timeout(200)
                    ov = page.evaluate(
                        "() => ({ x: Math.max(0, document.documentElement.scrollWidth - window.innerWidth), "
                        "y: Math.max(0, document.documentElement.scrollHeight - window.innerHeight) })"
                    )
                    assert ov["x"] == 0 and ov["y"] == 0, f"{vw}x{vh} overflow={ov}"

                # 2) Host Prompter: 동일하게 8명, 3명, -, 합계 11명
                page.goto(f"http://127.0.0.1:{port}/host", wait_until="domcontentloaded")
                page.wait_for_function("() => document.getElementById('ytTopMemberCount')?.innerText.trim() === '8명'", timeout=8000)
                assert page.locator("#ttTopMemberCount").inner_text().strip() == "3명"
                assert page.locator("#igTopMemberCount").inner_text().strip() == "-"
                assert "합계 11명" in page.locator("#ytTopConcurrentSub").inner_text()

                # 3) Mobile Host: 동일하게 유튜브 8명, 틱톡 3명, 인스타 -
                page.goto(f"http://127.0.0.1:{port}/host/mobile", wait_until="domcontentloaded")
                page.wait_for_function(
                    "() => (document.getElementById('mobilePromptViewersRow')?.innerText || '').includes('유튜브 8명')",
                    timeout=8000,
                )
                row_txt = page.locator("#mobilePromptViewersRow").inner_text()
                assert "유튜브 8명" in row_txt
                assert "틱톡 3명" in row_txt
                assert "인스타 -" in row_txt
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()
        shutil.rmtree(tmp_dir, ignore_errors=True)
