# -*- coding: utf-8 -*-
"""
비용 0원 문맥 기반 채팅 자동 답변 시스템 통합 테스트 (tests/test_chat_auto_reply.py)
- 외부 OpenAI/LLM 호출 완전 제거 검증
- 문맥 해석(상품명/번호 명시, 핀 고정 상품, 최근 60초 대화 기억, 실시간 옵션 재고/품절, 정책 폴백, fallback_reply)
- 3단 모드(OFF / ASSIST / AUTO), 유형 토글, 규칙/시청자 쿨다운(주문 예외)
- 규칙 CRUD, 우선순위 정렬, 제외 키워드, 기본 프리셋 8종 시딩/복원, learn-from-reply, 시뮬레이터
- 멀티테넌트 격리 및 /cs, /live-studio 렌더링 검증
"""

import os
import shutil
import sys
import tempfile

import pytest

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

import chat_auto_reply
import database
import live_commerce_server
import security_core
import tenant_runtime


def _sample_products():
    return [
        {
            "id": 1,
            "num": 1,
            "name": "기모 오버핏 후드",
            "price": 49000,
            "live_price": 34900,
            "specs": "면 100%, 기모 안감, 오버핏",
            "shipping_info": "1번 상품은 오후 2시 이전 당일 출고됩니다.",
            "exchange_return_info": "수령 후 7일 이내 교환/반품 가능합니다.",
            "non_returnable_info": "",
            "as_info": "6개월 무상 수선",
            "options": [
                {"color": "블랙", "size": "M", "stock": 5},
                {"color": "블랙", "size": "L", "stock": 7},
                {"color": "그레이", "size": "L", "stock": 0},
            ],
        },
        {
            "id": 2,
            "num": 2,
            "name": "캐시미어 가디건",
            "price": 79000,
            "live_price": 59000,
            "specs": "울 80%, 캐시미어 20%",
            "shipping_info": "2번 가디건은 주문 제작으로 익일 출고됩니다.",
            "exchange_return_info": "",
            "non_returnable_info": "",
            "as_info": "",
            "options": [
                {"color": "베이지", "size": "FREE", "stock": 3},
            ],
        },
    ]


@pytest.fixture
def isolated_auto_reply_env(monkeypatch):
    tmp_dir = tempfile.mkdtemp(prefix="chat_auto_reply_")
    db_path = os.path.join(tmp_dir, "live_commerce.db")
    monkeypatch.setattr(database, "DB_PATH", db_path)
    database.init_db(reset=True, db_path=db_path)
    database.ensure_default_studio_admin()
    chat_auto_reply.clear_runtime_state()
    live_commerce_server._cached_tenant_cam_tokens.clear()
    live_commerce_server._cached_tenant_ov_tokens.clear()
    tenant_runtime._tenant_token_epochs.clear()
    tenant_runtime._tenant_stream_stopped.clear()
    tenant_runtime._tenant_runtime_states.clear()
    security_core.rate_limiter._hits.clear()
    live_commerce_server.app.config["TESTING"] = True
    try:
        yield tmp_dir
    finally:
        chat_auto_reply.clear_runtime_state()
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _auth_client():
    client = live_commerce_server.app.test_client()
    csrf_tok = "test-csrf-auto-reply"
    with client.session_transaction() as sess:
        users = database.list_studio_users() if hasattr(database, "list_studio_users") else []
        admin = next((u for u in users if u.get("role") == "ADMIN"), None)
        admin_id = int(admin["id"]) if admin else 1
        sess["studio_user_id"] = admin_id
        sess["studio_role"] = "ADMIN"
        sess["studio_username"] = admin["username"] if admin else "admin"
        sess["_csrf_token"] = csrf_tok
    client.environ_base["HTTP_X_CSRF_TOKEN"] = csrf_tok
    return client


def test_openai_removed_and_offline_preset_seeding(isolated_auto_reply_env):
    assert live_commerce_server.openai_client is None
    rules = chat_auto_reply.ensure_preset_rules_seeded()
    assert len(rules) == 8
    # 최초 시딩 후 모두 삭제해도 무한 재생성되지 않아야 함
    for r in rules:
        database.delete_auto_reply_rule(r["id"])
    assert database.count_auto_reply_rules() == 0
    assert chat_auto_reply.ensure_preset_rules_seeded() == []


def test_context_resolution_pinned_memory_stock_and_fallback(isolated_auto_reply_env):
    products = _sample_products()
    policy_defaults = {"exchange_return_info": "공통 교환/반품: 7일 이내 가능"}

    # 1) 상품명 생략 + 핀 고정 상품 자동 바인딩 (가격)
    r_price = chat_auto_reply.evaluate_chat_message(
        platform="YOUTUBE",
        user="민지",
        message="이거 얼마예요?",
        products=products,
        pinned_product_num=1,
        policy_defaults=policy_defaults,
    )
    assert r_price["category"] == "QUESTION"
    assert r_price["reply_status"] == "AUTO_SENT"
    assert r_price["reply_by"] == "AUTO"
    assert "34,900원" in r_price["reply"]
    assert "49,000원" in r_price["reply"]
    assert r_price["resolved_context"]["context_source"] == "pinned"

    # 2) 실시간 옵션 재고 (정상 수량 & 품절)
    r_stock_ok = chat_auto_reply.evaluate_chat_message(
        platform="YOUTUBE",
        user="수지",
        message="1번 블랙 L 남았나요?",
        products=products,
        pinned_product_num=2,
        policy_defaults=policy_defaults,
    )
    assert "7개 남음" in r_stock_ok["reply"]
    assert r_stock_ok["resolved_context"]["context_source"] == "message_num"

    chat_auto_reply.clear_runtime_state()
    r_stock_sold = chat_auto_reply.evaluate_chat_message(
        platform="INSTAGRAM",
        user="지훈",
        message="1번 그레이 L 재고 있나요?",
        products=products,
        pinned_product_num=1,
        policy_defaults=policy_defaults,
    )
    assert "품절" in r_stock_sold["reply"]

    # 3) 60초 멀티턴 대화 기억 (직전에 2번 질문 -> 다음 질문에서 상품명 생략해도 2번 배송안내 사용)
    chat_auto_reply.clear_runtime_state()
    chat_auto_reply.save_auto_reply_config({"default_cooldown_sec": 0, "user_cooldown_sec": 0})
    chat_auto_reply.evaluate_chat_message(
        platform="YOUTUBE",
        user="영희",
        message="2번 가디건 가격 얼마예요?",
        products=products,
        pinned_product_num=None,
        policy_defaults=policy_defaults,
    )
    r_mem = chat_auto_reply.evaluate_chat_message(
        platform="YOUTUBE",
        user="영희",
        message="배송 언제 와요?",
        products=products,
        pinned_product_num=None,
        policy_defaults=policy_defaults,
    )
    assert r_mem["resolved_context"]["context_source"] == "memory"
    assert "익일 출고" in r_mem["reply"]

    # 4) 상품 정책 비어 있으면 공통 정책 폴백
    r_ex = chat_auto_reply.evaluate_chat_message(
        platform="YOUTUBE",
        user="철수",
        message="2번 교환 환불 되나요?",
        products=products,
        pinned_product_num=2,
        policy_defaults=policy_defaults,
    )
    assert "공통 교환/반품: 7일 이내 가능" in r_ex["reply"]

    # 5) 상품 문맥 전혀 없을 때 fallback_reply 적용
    chat_auto_reply.clear_runtime_state()
    r_fb = chat_auto_reply.evaluate_chat_message(
        platform="YOUTUBE",
        user="하늘",
        message="얼마예요?",
        products=products,
        pinned_product_num=None,
        policy_defaults=policy_defaults,
        override_product_num="NONE",
        dry_run=True,
    )
    assert r_fb["used_fallback"] is True
    assert "라이브 특가 가격" in r_fb["reply"]


def test_modes_cooldown_and_order_exception(isolated_auto_reply_env):
    products = _sample_products()

    # OFF 모드: 답변/추천 모두 생성 안 함
    chat_auto_reply.save_auto_reply_config({"mode": "OFF"})
    r_off = chat_auto_reply.evaluate_chat_message("YOUTUBE", "A", "얼마예요?", products, pinned_product_num=1)
    assert r_off["reply"] == ""
    assert r_off["suggested_reply"] == ""
    assert r_off["reply_status"] == ""

    # ASSIST 모드: suggested_reply만 생성
    chat_auto_reply.save_auto_reply_config({"mode": "ASSIST"})
    r_assist = chat_auto_reply.evaluate_chat_message("YOUTUBE", "A", "얼마예요?", products, pinned_product_num=1)
    assert r_assist["reply"] == ""
    assert "34,900원" in r_assist["suggested_reply"]
    assert r_assist["reply_status"] == "SUGGESTED"

    # AUTO 모드 + 쿨다운 도배 방지
    chat_auto_reply.clear_runtime_state()
    chat_auto_reply.save_auto_reply_config({"mode": "AUTO", "default_cooldown_sec": 20, "user_cooldown_sec": 10})
    r1 = chat_auto_reply.evaluate_chat_message("YOUTUBE", "유저1", "얼마예요?", products, pinned_product_num=1)
    r2 = chat_auto_reply.evaluate_chat_message("YOUTUBE", "유저2", "가격 알려주세요", products, pinned_product_num=1)
    assert r1["reply_status"] == "AUTO_SENT"
    assert r2["cooldown_skipped"] is True
    assert r2["reply"] == ""
    assert r2["reply_status"] == "SUGGESTED"

    # ORDER는 쿨다운 중에도 누락 없이 즉시 자동 응답
    r_ord1 = chat_auto_reply.evaluate_chat_message("YOUTUBE", "구매자1", "1번 블랙 L 2개 주문할게요", products, pinned_product_num=1)
    r_ord2 = chat_auto_reply.evaluate_chat_message("YOUTUBE", "구매자1", "2번 베이지 FREE 1개 구매할게요", products, pinned_product_num=1)
    assert r_ord1["category"] == "ORDER"
    assert r_ord1["reply_status"] == "AUTO_SENT"
    assert r_ord2["category"] == "ORDER"
    assert r_ord2["reply_status"] == "AUTO_SENT"


def test_exclude_keywords_and_template_braces_safety(isolated_auto_reply_env):
    chat_auto_reply.ensure_preset_rules_seeded()
    rule = database.create_auto_reply_rule({
        "name": "사은품 테스트",
        "category": "QUESTION",
        "priority": 120,
        "match_mode": "ALL",
        "keywords": ["사은품", "증정"],
        "exclude_keywords": ["취소"],
        "reply_template": "{user}님, 사은품 {미정의변수} 증정됩니다! {중괄호}",
        "cooldown_sec": 0,
    })
    assert rule["id"] > 0

    r_hit = chat_auto_reply.evaluate_chat_message("YOUTUBE", "민수", "사은품 증정 조건이 뭔가요?", [], dry_run=True)
    assert r_hit["matched_rule_id"] == rule["id"]
    assert "민수님, 사은품" in r_hit["reply"]

    r_excl = chat_auto_reply.evaluate_chat_message("YOUTUBE", "민수", "사은품 증정 취소할래요", [], dry_run=True)
    assert r_excl["matched_rule_id"] != rule["id"]


def test_rest_apis_suggestion_lifecycle_and_learn_from_reply(isolated_auto_reply_env):
    client = _auth_client()

    # 1) GET rules -> 프리셋 8종 자동 시딩
    rv = client.get("/api/auto-reply/rules")
    assert rv.status_code == 200
    data = rv.get_json()
    assert len(data["rules"]) == 8

    # 2) ASSIST 모드 전환 + 실제 process_chat_payload 유입 -> 추천 초안 생성 확인
    rv_cfg = client.post("/api/auto-reply/config", json={"mode": "ASSIST"})
    assert rv_cfg.status_code == 200
    assert rv_cfg.get_json()["config"]["mode"] == "ASSIST"

    res_chat = live_commerce_server.process_chat_payload({
        "id": "sim_assist_1",
        "source": "simulator",
        "is_test": True,
        "type": "youtube",
        "chatname": "지원",
        "chatmessage": "배송 언제 와요?",
    })
    assert res_chat["reply"] == ""
    assert res_chat["reply_status"] == "SUGGESTED"
    assert res_chat["suggested_reply"]
    chat_id = res_chat["chat_id"]

    # 3) approve 원클릭 승인 -> ADMIN_SENT 확정
    rv_app = client.post("/api/auto-reply/suggestion/action", json={"action": "approve", "chat_id": f"db_{chat_id}"})
    assert rv_app.status_code == 200
    assert rv_app.get_json()["reply_status"] == "ADMIN_SENT"

    # 4) dismiss 무시 처리 확인
    res_chat2 = live_commerce_server.process_chat_payload({
        "id": "sim_assist_2",
        "source": "simulator",
        "is_test": True,
        "type": "tiktok",
        "chatname": "도윤",
        "chatmessage": "교환 반품 되나요?",
    })
    rv_dis = client.post("/api/auto-reply/suggestion/action", json={"action": "dismiss", "chat_id": f"db_{res_chat2['chat_id']}"})
    assert rv_dis.status_code == 200
    assert rv_dis.get_json()["action"] == "dismiss"

    # 5) learn-from-reply 미리보기 + 저장
    rv_prev = client.post("/api/auto-reply/learn-from-reply", json={
        "question": "사은품 양말은 언제 증정되나요?",
        "preview_only": True,
    })
    assert rv_prev.status_code == 200
    assert "사은품" in rv_prev.get_json()["suggested_keywords"]

    rv_learn = client.post("/api/auto-reply/learn-from-reply", json={
        "question": "사은품 양말은 언제 증정되나요?",
        "reply": "{user}님, 방송 중 5만원 이상 구매 시 사은품 양말을 증정합니다!",
    })
    assert rv_learn.status_code == 201
    created_id = rv_learn.get_json()["rule"]["id"]

    # 6) simulate 검증
    rv_sim = client.post("/api/auto-reply/simulate", json={
        "user": "지민",
        "message": "사은품 받을 수 있나요?",
        "mode": "AUTO",
    })
    assert rv_sim.status_code == 200
    sim = rv_sim.get_json()["result"]
    assert sim["matched_rule_id"] == created_id
    assert "지민님" in sim["reply"]

    # 7) CRUD 수정/재정렬/삭제/프리셋 복원
    rv_upd = client.patch(f"/api/auto-reply/rules/{created_id}", json={"is_enabled": False})
    assert rv_upd.status_code == 200
    assert rv_upd.get_json()["rule"]["is_enabled"] is False

    ids = [r["id"] for r in rv_upd.get_json()["rules"]]
    rv_re = client.post("/api/auto-reply/rules/reorder", json={"ordered_ids": list(reversed(ids))})
    assert rv_re.status_code == 200

    rv_del = client.delete(f"/api/auto-reply/rules/{created_id}")
    assert rv_del.status_code == 200

    rv_rst = client.post("/api/auto-reply/rules/reset-presets", json={"keep_custom": True})
    assert rv_rst.status_code == 200
    assert len(rv_rst.get_json()["rules"]) == 8


def test_multi_tenant_isolation(isolated_auto_reply_env):
    db_a = os.path.join(isolated_auto_reply_env, "tenant_a.db")
    db_b = os.path.join(isolated_auto_reply_env, "tenant_b.db")
    database.init_db(reset=True, db_path=db_a)
    database.init_db(reset=True, db_path=db_b)

    with database.tenant_obs_db_context(db_a, "tenant_a"):
        chat_auto_reply.save_auto_reply_config({"mode": "OFF"})
        chat_auto_reply.ensure_preset_rules_seeded()
        database.create_auto_reply_rule({
            "name": "A전용규칙",
            "category": "CUSTOM",
            "keywords": ["전용키"],
            "reply_template": "테넌트A 응답",
        })
        assert len(database.list_auto_reply_rules()) == 9

    with database.tenant_obs_db_context(db_b, "tenant_b"):
        assert chat_auto_reply.get_auto_reply_config()["mode"] == "AUTO"
        b_rules = chat_auto_reply.ensure_preset_rules_seeded()
        assert len(b_rules) == 8
        assert all(r["name"] != "A전용규칙" for r in b_rules)


def test_cs_and_live_studio_render_auto_reply_dom(isolated_auto_reply_env):
    client = _auth_client()

    rv_cs = client.get("/cs")
    assert rv_cs.status_code == 200
    html_cs = rv_cs.get_data(as_text=True)
    for token in ("csRulesPanel", "csSimulatorPanel", "csRulesTableBody", "simMessageInput"):
        assert token in html_cs

    rv_studio = client.get("/live-studio")
    assert rv_studio.status_code == 200
    html_studio = rv_studio.get_data(as_text=True)
    for token in ("autoReplyModeControl", "btnOpenAutoReplyRulesModal", "autoReplyQuickModal", "arQuickRulesList"):
        assert token in html_studio


def test_legacy_tenant_obs_db_lazy_migrates_chats_and_auto_reply_rules(isolated_auto_reply_env, monkeypatch):
    import sqlite3
    import tenant_provisioning

    monkeypatch.setattr(tenant_provisioning, "PROJECT_ROOT", isolated_auto_reply_env)
    reg = database.create_studio_user(
        username="legacy_chat_owner",
        email="legacy_chat_owner@example.com",
        password="SellerPassword123!",
        display_name="레거시채팅",
        phone="010-9999-0000",
        tenant_slug="legacychat",
        require_slug=True,
    )
    assert reg.get("ok"), reg
    prov = tenant_provisioning.provision_tenant_for_user(reg["user_id"], base_dir=isolated_auto_reply_env)
    assert prov.get("ok"), prov
    tenant = database.get_tenant_by_slug("legacychat")
    obs_db_path = tenant["obs_db_path"]

    # 구버전 테넌트 obs.db 스키마 재현: auto_reply_rules 제거 + chats 구 컬럼만 남김
    conn = sqlite3.connect(obs_db_path)
    conn.execute("DROP TABLE IF EXISTS auto_reply_rules")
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
        database._chat_auto_reply_schema_ready.discard(os.path.abspath(obs_db_path))

    client = live_commerce_server.app.test_client()
    csrf = "csrf-legacy-chat"
    with client.session_transaction() as sess:
        sess["studio_user_id"] = reg["user_id"]
        sess["studio_role"] = "BROADCASTER"
        sess["studio_username"] = "legacy_chat_owner"
        sess["studio_tenant_slug"] = "legacychat"
        sess["_csrf_token"] = csrf

    # 1) POST /<slug>/obs/api/chat/send -> 200 OK (500 재발 방지)
    rv_send = client.post(
        "/legacychat/obs/api/chat/send",
        json={"message": "ㅅㄷㄴ", "platform": "YOUTUBE", "mode": "ADMIN"},
        headers={"X-CSRF-Token": csrf},
    )
    assert rv_send.status_code == 200, rv_send.get_data(as_text=True)

    # 2) GET /<slug>/obs/api/auto-reply/rules -> 200 OK + 기본 프리셋 시딩
    rv_rules = client.get("/legacychat/obs/api/auto-reply/rules")
    assert rv_rules.status_code == 200, rv_rules.get_data(as_text=True)
    rules_data = rv_rules.get_json()
    assert len(rules_data.get("rules") or []) == 8

    # 3) hydration 및 recent_chats 조회 정상 동작
    with database.tenant_obs_db_context(obs_db_path, "legacychat"):
        hyd = database.get_chat_tracker_hydration_data(limit=20)
        assert any(c.get("message") == "ㅅㄷㄴ" for c in hyd["recent_chats"])
        recent = database.get_recent_chats(limit=20)
        sent_chat = next(c for c in recent if c.get("message") == "ㅅㄷㄴ")

    # 4) POST /<slug>/obs/api/chat/reply -> 200 OK
    rv_reply = client.post(
        "/legacychat/obs/api/chat/reply",
        json={"chat_id": f"db_{sent_chat['id']}", "reply_text": "감사합니다!"},
        headers={"X-CSRF-Token": csrf},
    )
    assert rv_reply.status_code == 200, rv_reply.get_data(as_text=True)
