# -*- coding: utf-8 -*-
"""
자체 Multi-SNS Outbound 채팅 발송 및 초저지연 아키텍처 회귀 테스트 (tests/test_sns_outbound_chat.py)
1. POST /api/chat/send:
   - 전체(3사) / 복수(2사) / 단일(1사) / LIVE(내부전용) 발송 시 1개 통합 DB 카드 저장
   - 연결된 SNS만 priority=True(appendleft)로 SEND_CHAT 큐잉 + 0ms 이벤트 깨우기
   - 미연결/로그인 필요 SNS는 건너뛰고 NOT_CONNECTED/LOGIN_REQUIRED 기록 (전체 200 OK)
   - 하위 호환: 기존 platform 단독 파라미터 정상 동작
   - self.platforms 통계에 가짜 "ALL" 항목 미유입
2. 시청자 원본 SNS 자동 타깃팅:
   - POST /api/chat/reply
   - POST /api/auto-reply/suggestion/action (approve)
   - process_chat_payload() (AUTO 모드, is_simulator=False)
3. 초저지연 검증:
   - _cmd_events[platform].set() 즉시 호출 & priority=True 앞단 삽입
   - _send_chat_in_page(): 핫 셀렉터 캐시 재사용 + instant insert (delay=15 미사용) + iframe 탐색
   - latency_ms 기록 및 저장
4. 에코 방지 필터(무한 루프 차단) & 테넌트 격리
5. POST /api/chat/outbound/connect 1클릭 워커 기동
6. 구버전 obs.db 지연 마이그레이션(target_platforms_json, outbound_status_json)
7. /live-studio 렌더링(#liveChatTargetBar, 4개 칩, #btnChatTargetConnectHint)
"""

import os
import shutil
import sqlite3
import sys
import tempfile
import time

import pytest

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

import chat_auto_reply
import database
import live_commerce_server
import security_core
import tenant_provisioning
import tenant_runtime


@pytest.fixture
def isolated_outbound_env(monkeypatch):
    tmp_dir = tempfile.mkdtemp(prefix="sns_outbound_")
    obs_db = os.path.join(tmp_dir, "live_commerce.db")
    monkeypatch.setattr(database, "DB_PATH", obs_db)
    database.init_db(reset=True, db_path=obs_db)
    database.ensure_default_studio_admin()
    chat_auto_reply.clear_runtime_state()
    tenant_runtime._tenant_token_epochs.clear()
    tenant_runtime._tenant_stream_stopped.clear()
    tenant_runtime._tenant_runtime_states.clear()
    security_core.rate_limiter._hits.clear()
    live_commerce_server.app.config["TESTING"] = True
    try:
        yield tmp_dir
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _create_tenant_and_client(slug: str, username: str, base_dir: str):
    reg = database.create_studio_user(
        username=username,
        email=f"{username}@example.com",
        password="SellerPassword123!",
        display_name=f"셀러 {slug}",
        phone="010-1234-5678",
        tenant_slug=slug,
        require_slug=True,
    )
    assert reg.get("ok"), reg
    prov = tenant_provisioning.provision_tenant_for_user(reg["user_id"], base_dir=base_dir)
    assert prov.get("ok"), prov
    tenant = database.get_tenant_by_slug(slug)

    client = live_commerce_server.app.test_client()
    csrf = f"csrf-{slug}"
    with client.session_transaction() as sess:
        sess["studio_user_id"] = reg["user_id"]
        sess["studio_role"] = "BROADCASTER"
        sess["studio_username"] = username
        sess["studio_tenant_slug"] = slug
        sess["_csrf_token"] = csrf
    return client, csrf, tenant


def _get_bridge_for_tenant(tenant_row: dict):
    return tenant_runtime.get_or_create_tenant_service(
        tenant_row["tenant_slug"],
        "simulcast_automation_bridge",
        lambda s=tenant_row["tenant_slug"]: live_commerce_server.SimulcastAutomationBridge(
            tenant_slug=s, obs_db_path=tenant_row["obs_db_path"]
        ),
    )


def test_chat_send_multi_target_unified_card_partial_delivery_and_priority(isolated_outbound_env, monkeypatch):
    client, csrf, tenant = _create_tenant_and_client("out1", "owner_out1", isolated_outbound_env)
    bridge = _get_bridge_for_tenant(tenant)

    # 워커 스레드 실제 기동 없이 큐/이벤트 검증
    monkeypatch.setattr(bridge, "ensure_platform_worker", lambda p, visible_window=True: None)
    with bridge.lock:
        bridge.platforms["youtube"]["browser_running"] = True
        bridge.platforms["youtube"]["logged_in"] = True
        bridge.platforms["tiktok"]["browser_running"] = True
        bridge.platforms["tiktok"]["logged_in"] = False
        bridge.platforms["instagram"]["browser_running"] = False
        bridge.platforms["instagram"]["logged_in"] = False
        # 기존 저우선순위 명령 1건 미리 적재 -> SEND_CHAT이 앞에 끼어들어야 함
        bridge._cmd_queues["youtube"].append({"action": "PREFLIGHT", "payload": {}})
        bridge._cmd_events["youtube"].clear()

    # 1) 전체(3사) 발송 -> 1개 통합 카드, YT만 QUEUED(맨앞+이벤트 즉시 set), TT=LOGIN_REQUIRED, IG=NOT_CONNECTED
    rv = client.post(
        "/out1/obs/api/chat/send",
        json={
            "mode": "ADMIN",
            "platform": "ALL",
            "target_platforms": ["YOUTUBE", "TIKTOK", "INSTAGRAM"],
            "message": "안녕하세요 3사 동시 공지입니다!",
        },
        headers={"X-CSRF-Token": csrf},
    )
    assert rv.status_code == 200, rv.get_data(as_text=True)
    data = rv.get_json()
    assert data["status"] == "ok"
    assert data["target_platforms"] == ["YOUTUBE", "TIKTOK", "INSTAGRAM"]
    assert data["outbound_status"]["YOUTUBE"]["status"] == "QUEUED"
    assert data["outbound_status"]["TIKTOK"]["status"] == "LOGIN_REQUIRED"
    assert data["outbound_status"]["INSTAGRAM"]["status"] == "NOT_CONNECTED"
    assert sorted(data["unconnected_platforms"]) == ["INSTAGRAM", "TIKTOK"]
    assert data["chat"]["platform"] == "ALL"
    assert "ALL" not in data["platforms"], "fake ALL platform must not pollute summary"

    # 우선순위(appendleft) & 0ms Event 깨우기 검증
    assert bridge._cmd_events["youtube"].is_set() is True
    assert bridge._cmd_queues["youtube"][0]["action"] == "SEND_CHAT"
    assert bridge._cmd_queues["youtube"][1]["action"] == "PREFLIGHT"
    assert bridge._cmd_queues["youtube"][0]["payload"]["queued_perf_ts"] > 0

    # DB에도 1건만 저장되었는지 확인
    with database.tenant_obs_db_context(tenant["obs_db_path"], "out1"):
        rows = database.get_recent_chats(10)
        assert len(rows) == 1
        assert rows[0]["platform"] == "ALL"
        assert rows[0]["target_platforms"] == ["YOUTUBE", "TIKTOK", "INSTAGRAM"]
        assert rows[0]["outbound_status"]["YOUTUBE"]["status"] == "QUEUED"

    # 2) 복수 선택(YT + IG)
    with bridge.lock:
        bridge._cmd_queues["youtube"].clear()
    rv_multi = client.post(
        "/out1/obs/api/chat/send",
        json={
            "mode": "ADMIN",
            "target_platforms": ["YOUTUBE", "INSTAGRAM"],
            "message": "유튜브 인스타만 전송",
        },
        headers={"X-CSRF-Token": csrf},
    )
    assert rv_multi.status_code == 200
    d_m = rv_multi.get_json()
    assert d_m["target_platforms"] == ["YOUTUBE", "INSTAGRAM"]
    assert d_m["chat"]["platform"] == "ALL"
    assert bridge._cmd_queues["youtube"][0]["payload"]["message"] == "유튜브 인스타만 전송"

    # 3) 단일 선택(하위 호환 platform 단독 전달)
    rv_single = client.post(
        "/out1/obs/api/chat/send",
        json={"mode": "ADMIN", "platform": "TIKTOK", "message": "틱톡 단독 메시지"},
        headers={"X-CSRF-Token": csrf},
    )
    assert rv_single.status_code == 200
    d_s = rv_single.get_json()
    assert d_s["target_platforms"] == ["TIKTOK"]
    assert d_s["outbound_status"]["TIKTOK"]["status"] == "LOGIN_REQUIRED"

    # 4) LIVE(내부 전용) -> 외부 큐잉 없음
    with bridge.lock:
        bridge._cmd_queues["youtube"].clear()
    rv_live = client.post(
        "/out1/obs/api/chat/send",
        json={"mode": "ADMIN", "platform": "LIVE", "target_platforms": [], "message": "내부 메모 공지"},
        headers={"X-CSRF-Token": csrf},
    )
    assert rv_live.status_code == 200
    assert rv_live.get_json()["target_platforms"] == []
    assert len(bridge._cmd_queues["youtube"]) == 0


def test_reply_suggestion_auto_reply_route_to_origin_sns_and_block_echo(isolated_outbound_env, monkeypatch):
    client, csrf, tenant = _create_tenant_and_client("out2", "owner_out2", isolated_outbound_env)
    bridge = _get_bridge_for_tenant(tenant)
    monkeypatch.setattr(bridge, "ensure_platform_worker", lambda p, visible_window=True: None)
    with bridge.lock:
        for p in ("youtube", "tiktok", "instagram"):
            bridge.platforms[p]["browser_running"] = True
            bridge.platforms[p]["logged_in"] = True

    with database.tenant_obs_db_context(tenant["obs_db_path"], "out2"):
        chat_auto_reply.ensure_preset_rules_seeded()
        chat_auto_reply.save_auto_reply_config({"mode": "AUTO", "cooldown_global_sec": 0})

        # 1) 시청자 틱톡 문의 -> AUTO 자동 답변 -> tiktok 워커로 자동 발송
        res_auto = live_commerce_server.process_chat_payload({
            "type": "tiktok",
            "chatname": "틱톡시청자",
            "chatmessage": "배송 언제 오나요?",
            "is_test": False,
        })
        assert res_auto["status"] == "ok"
        assert res_auto["reply_status"] == "AUTO_SENT"
        assert res_auto["target_platforms"] == ["TIKTOK"]
        assert bridge._cmd_queues["tiktok"][0]["action"] == "SEND_CHAT"
        sent_auto_msg = bridge._cmd_queues["tiktok"][0]["payload"]["message"]
        assert len(bridge._cmd_queues["youtube"]) == 0

        # 2) 방금 발송한 메시지가 틱톡에서 에코로 재수신되면 즉시 차단
        echo_res = live_commerce_server.process_chat_payload({
            "type": "tiktok",
            "chatname": "내계정",
            "chatmessage": sent_auto_msg,
            "is_test": False,
        })
        assert echo_res["status"] == "outbound_echo_ignored"

        # 3) 인스타 시청자 채팅 생성 후 바로 답변 -> instagram 큐로만 발송
        ig_chat_id = database.save_chat("INSTAGRAM", "인스타손님", "사이즈 문의요", "QUESTION", "")
        live_commerce_server.platform_tracker.record_chat(
            "INSTAGRAM", "인스타손님", "사이즈 문의요", "QUESTION", "", chat_id=ig_chat_id
        )

    rv_reply = client.post(
        "/out2/obs/api/chat/reply",
        json={"chat_id": f"db_{ig_chat_id}", "reply_text": "정사이즈 추천드려요!"},
        headers={"X-CSRF-Token": csrf},
    )
    assert rv_reply.status_code == 200, rv_reply.get_data(as_text=True)
    d_rep = rv_reply.get_json()
    assert d_rep["target_platforms"] == ["INSTAGRAM"]
    assert d_rep["outbound_status"]["INSTAGRAM"]["status"] == "QUEUED"
    assert bridge._cmd_queues["instagram"][0]["payload"]["message"] == "정사이즈 추천드려요!"

    # 4) 유튜브 추천 초안 승인 -> youtube 큐로만 발송
    with database.tenant_obs_db_context(tenant["obs_db_path"], "out2"):
        yt_chat_id = database.save_chat(
            "YOUTUBE", "유튜브손님", "교환 되나요?", "QUESTION", "",
            suggested_reply="수령 후 7일 이내 교환 가능합니다!", reply_status="SUGGESTED",
        )
        live_commerce_server.platform_tracker.record_chat(
            "YOUTUBE", "유튜브손님", "교환 되나요?", "QUESTION", "",
            chat_id=yt_chat_id, suggested_reply="수령 후 7일 이내 교환 가능합니다!", reply_status="SUGGESTED",
        )

    rv_sug = client.post(
        "/out2/obs/api/auto-reply/suggestion/action",
        json={"action": "approve", "chat_id": f"db_{yt_chat_id}"},
        headers={"X-CSRF-Token": csrf},
    )
    assert rv_sug.status_code == 200, rv_sug.get_data(as_text=True)
    assert rv_sug.get_json()["target_platforms"] == ["YOUTUBE"]
    assert bridge._cmd_queues["youtube"][0]["payload"]["message"] == "수령 후 7일 이내 교환 가능합니다!"


def test_send_chat_in_page_uses_instant_insert_iframe_and_selector_cache(isolated_outbound_env):
    bridge = live_commerce_server.SimulcastAutomationBridge(tenant_slug="")
    events = []

    class FakeLoc:
        def __init__(self, sel, tag="div", visible=True):
            self.sel = sel
            self.tag = tag
            self._visible = visible
            self.first = self

        def count(self):
            return 1 if self._visible else 0

        def is_visible(self, timeout=150):
            return self._visible

        def evaluate(self, script, timeout=150):
            return self.tag

        def click(self, timeout=300):
            events.append(("click", self.sel))

        def fill(self, text, timeout=300):
            events.append(("fill", self.sel, text))

        def press(self, key, timeout=200):
            events.append(("press", self.sel, key))

    class FakeRoot:
        def __init__(self, map_sels):
            self.map_sels = map_sels
            self.first = self

        def locator(self, sel):
            if sel in self.map_sels:
                tag, vis = self.map_sels[sel]
                return FakeLoc(sel, tag=tag, visible=vis)
            return FakeLoc(sel, visible=False)

    class FakeKeyboard:
        def insert_text(self, text):
            events.append(("insert_text", text))

        def type(self, text, delay=0):
            raise AssertionError("slow keyboard.type should not be used when instant insert works")

        def press(self, key):
            events.append(("kbd_press", key))

    class FakeCDP:
        def send(self, method, params=None):
            events.append(("cdp", method, params))

    class FakePage:
        def __init__(self, frame_map, main_map):
            self.frame_map = frame_map
            self.main_map = main_map
            self.keyboard = FakeKeyboard()

        def frame_locator(self, sel):
            return FakeRoot(self.frame_map.get(sel, {}))

        def locator(self, sel):
            return FakeRoot(self.main_map).locator(sel)

    # 1) YouTube iframe + contenteditable -> keyboard.insert_text (0ms delay) + send button + cache
    yt_page = FakePage(
        frame_map={
            "iframe#chatframe": {
                "yt-live-chat-text-input-field-renderer #input[contenteditable='true']": ("div", True),
                "#send-button button": ("button", True),
            }
        },
        main_map={},
    )
    ok_yt, detail_yt = bridge._send_chat_in_page(yt_page, FakeCDP(), "youtube", "즉시 전송 테스트!")
    assert ok_yt is True, detail_yt
    assert ("insert_text", "즉시 전송 테스트!") in events
    assert ("click", "#send-button button") in events
    assert bridge._chat_selector_cache["youtube"]["iframe"] == "iframe#chatframe"

    # 두 번째 호출 시 핫 캐시 히트
    events.clear()
    ok_yt2, detail_yt2 = bridge._send_chat_in_page(yt_page, FakeCDP(), "youtube", "두번째 전송")
    assert ok_yt2 is True
    assert "캐시" in detail_yt2

    # 2) Instagram textarea -> instant fill() + 게시 클릭
    events.clear()
    ig_page = FakePage(
        frame_map={},
        main_map={
            "textarea[placeholder*='댓글']": ("textarea", True),
            "button:has-text('게시')": ("button", True),
        },
    )
    ok_ig, _ = bridge._send_chat_in_page(ig_page, FakeCDP(), "instagram", "인스타 테스트")
    assert ok_ig is True
    assert ("fill", "textarea[placeholder*='댓글']", "인스타 테스트") in events
    assert ("click", "button:has-text('게시')") in events

    # 3) TikTok main contenteditable -> CDP Input.insertText
    events.clear()
    tt_page = FakePage(
        frame_map={},
        main_map={
            "div[contenteditable='true'][data-e2e*='comment']": ("div", True),
            "button[data-e2e*='send']": ("button", True),
        },
    )
    ok_tt, _ = bridge._send_chat_in_page(tt_page, FakeCDP(), "tiktok", "틱톡 테스트")
    assert ok_tt is True
    assert ("cdp", "Input.insertText", {"text": "틱톡 테스트"}) in events


def test_tenant_echo_isolation_connect_api_lazy_migration_and_studio_dom(isolated_outbound_env, monkeypatch):
    client_a, csrf_a, tenant_a = _create_tenant_and_client("isoouta", "owner_isoa", isolated_outbound_env)
    client_b, csrf_b, tenant_b = _create_tenant_and_client("isooutb", "owner_isob", isolated_outbound_env)

    # 1) 테넌트 A의 에코 지문이 테넌트 B에 새지 않음
    with database.tenant_obs_db_context(tenant_a["obs_db_path"], "isoouta"):
        live_commerce_server.register_outbound_chat_fingerprint("YOUTUBE", "테넌트A전용공지")
        assert live_commerce_server.is_recent_outbound_echo("YOUTUBE", "테넌트A전용공지") is True
    with database.tenant_obs_db_context(tenant_b["obs_db_path"], "isooutb"):
        assert live_commerce_server.is_recent_outbound_echo("YOUTUBE", "테넌트A전용공지") is False

    # 2) /api/chat/outbound/connect 1클릭 워커 기동
    bridge_a = _get_bridge_for_tenant(tenant_a)
    started_workers = []
    monkeypatch.setattr(bridge_a, "ensure_platform_worker", lambda p, visible_window=True: started_workers.append((p, visible_window)))
    rv_conn = client_a.post(
        "/isoouta/obs/api/chat/outbound/connect",
        json={"platforms": ["YOUTUBE", "TIKTOK"]},
        headers={"X-CSRF-Token": csrf_a},
    )
    assert rv_conn.status_code == 200
    assert sorted(rv_conn.get_json()["started"]) == ["TIKTOK", "YOUTUBE"]
    assert ("youtube", True) in started_workers and ("tiktok", True) in started_workers

    # 3) 구버전 obs.db 지연 마이그레이션(target_platforms_json, outbound_status_json 누락)
    conn = sqlite3.connect(tenant_b["obs_db_path"])
    conn.execute("DROP TABLE IF EXISTS chats")
    conn.execute("""
        CREATE TABLE chats (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_time TEXT NOT NULL,
            platform TEXT NOT NULL,
            sender TEXT NOT NULL,
            message TEXT NOT NULL,
            category TEXT NOT NULL DEFAULT 'CHAT',
            ai_reply TEXT DEFAULT '',
            reply_by TEXT DEFAULT 'AI'
        )
    """)
    conn.commit()
    conn.close()
    with database._chat_auto_reply_schema_lock:
        database._chat_auto_reply_schema_ready.discard(os.path.abspath(tenant_b["obs_db_path"]))

    rv_b_send = client_b.post(
        "/isooutb/obs/api/chat/send",
        json={"target_platforms": ["YOUTUBE", "INSTAGRAM"], "message": "마이그레이션 검증"},
        headers={"X-CSRF-Token": csrf_b},
    )
    assert rv_b_send.status_code == 200, rv_b_send.get_data(as_text=True)
    with database.tenant_obs_db_context(tenant_b["obs_db_path"], "isooutb"):
        b_rows = database.get_recent_chats(5)
        assert b_rows[0]["target_platforms"] == ["YOUTUBE", "INSTAGRAM"]

    # 4) /live-studio 렌더링 DOM 검증
    rv_ui = client_a.get("/isoouta/obs/live-studio")
    assert rv_ui.status_code == 200
    html = rv_ui.get_data(as_text=True)
    for token in (
        "liveChatTargetBar",
        "btnChatTargetAll",
        "btnChatTargetYoutube",
        "btnChatTargetTiktok",
        "btnChatTargetInstagram",
        "btnChatTargetConnectHint",
        "dotChatTargetYoutube",
        "dotChatTargetTiktok",
        "dotChatTargetInstagram",
        "chatPlatformFilterGroup",
        "setChatPlatformFilter",
    ):
        assert token in html, f"missing DOM token: {token}"


def test_two_line_chat_row_layout_and_platform_view_filter_via_node():
    import subprocess
    js_path = os.path.join(ROOT_DIR, "static", "js", "unified_studio_broadcast.js")
    css_path = os.path.join(ROOT_DIR, "static", "css", "unified_studio.css")
    with open(js_path, "r", encoding="utf-8") as f:
        js_text = f.read()
    with open(css_path, "r", encoding="utf-8") as f:
        css_text = f.read()

    assert 'class="chat-row-body"' in js_text
    assert 'class="chat-row-actions"' in js_text
    assert ".chat-row-body" in css_text
    assert ".platform-filter-group" in css_text

    script = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');
const code = fs.readFileSync(process.env.JS_PATH, 'utf8');
const noop = () => {};
const sandbox = {
    console, Date, Math, Number, String, Boolean, Array, Object, Map, Set, JSON, Promise, Error, RegExp,
    setTimeout, clearTimeout, setInterval: () => 0, clearInterval: noop,
    BroadcastChannel: class { postMessage() {} addEventListener() {} },
    localStorage: { getItem: () => null, setItem: noop },
    navigator: {},
    addEventListener: noop,
    removeEventListener: noop,
    document: {
        getElementById: () => null,
        querySelector: () => null,
        querySelectorAll: () => [],
        createElement: () => ({ className: '', innerHTML: '', setAttribute: noop, style: {}, classList: { add: noop, remove: noop, toggle: noop, contains: () => false } }),
        addEventListener: noop,
    },
};
sandbox.window = sandbox;
vm.runInNewContext(code, sandbox);
const match = sandbox.matchesChatPlatformFilter;

const ytViewer = { platform: 'YOUTUBE' };
const ttViewer = { platform: 'TIKTOK' };
const igViewer = { platform: 'INSTAGRAM' };
const ttIgMulti = { platform: 'ALL', target_platforms: ['TIKTOK', 'INSTAGRAM'] };
const legacyAll = { platform: 'ALL', target_platforms: [] };

assert.strictEqual(match(ytViewer, 'ALL'), true);
assert.strictEqual(match(ytViewer, 'YOUTUBE'), true);
assert.strictEqual(match(ytViewer, 'TIKTOK'), false);
assert.strictEqual(match(ttViewer, 'TIKTOK'), true);
assert.strictEqual(match(ttViewer, 'INSTAGRAM'), false);
assert.strictEqual(match(igViewer, 'INSTAGRAM'), true);
assert.strictEqual(match(ttIgMulti, 'YOUTUBE'), false);
assert.strictEqual(match(ttIgMulti, 'TIKTOK'), true);
assert.strictEqual(match(ttIgMulti, 'INSTAGRAM'), true);
assert.strictEqual(match(legacyAll, 'YOUTUBE'), true);
assert.strictEqual(match(legacyAll, 'TIKTOK'), true);
assert.strictEqual(match(legacyAll, 'INSTAGRAM'), true);
console.log('OK');
"""
    env = dict(os.environ)
    env["JS_PATH"] = js_path
    proc = subprocess.run(["node", "-e", script], capture_output=True, text=True, encoding="utf-8", env=env, timeout=15)
    assert proc.returncode == 0, f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    assert "OK" in proc.stdout
