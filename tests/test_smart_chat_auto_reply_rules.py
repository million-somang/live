# -*- coding: utf-8 -*-
"""
스마트 채팅 자동 답변 4대 규칙 + 호스트 프롬프트 자동 가이드 통합 테스트:
1. 신규 유저(최초 아이디) 1회 환영 인사 (재채팅 중복 방지, 새 방송 리셋, 공식/관리자 제외)
2. 별도 대표 구매 링크 등록 및 미등록 시 자사 쇼핑몰 URL 폴백 + 구매 문의 채팅창 자동 발송
3. 제품 문의 -> 호스트 프롬프트(/host, /host/mobile)에 질문·상품요약·답변가이드 자동 고정 (채팅창 미발송, 수동 PD 핀 보호)
4. 미리 정해둔 배송/교환·반품 정책 답변 + 칭찬·응원·재구매 감사 자동 회신(질문/환불 제외 + 쿨다운)
5. Playwright E2E: OBS ⚙️ 규칙 모달 저장/재조회, 프롬프트/모바일 답변 가이드 렌더링, OBS 뷰포트 0px 오버플로우
"""
import os
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
MALL_DIR = ROOT / "shopping_mall"
if str(MALL_DIR) not in sys.path:
    sys.path.insert(0, str(MALL_DIR))

import chat_auto_reply
import database
import live_commerce_server as lcs
import mall_database
import security_core
import tenant_provisioning
import tenant_runtime


def _sample_products():
    return [
        {
            "num": 1,
            "name": "기모 후드",
            "price": 49000,
            "live_price": 34900,
            "specs": "면 100%, 오버핏",
            "shipping_info": "오후 3시 이전 당일 출고",
            "exchange_return_info": "",
            "options": [
                {"color": "블랙", "size": "L", "stock": 7},
                {"color": "블랙", "size": "M", "stock": 5},
            ],
        }
    ]


@pytest.fixture
def isolated_env(monkeypatch):
    tmp_dir = tempfile.mkdtemp(prefix="smart_ar_rules_")
    obs_db = os.path.join(tmp_dir, "live_commerce.db")
    mall_db = os.path.join(tmp_dir, "shopping_mall.db")
    monkeypatch.setattr(database, "DB_PATH", obs_db)
    database.init_db(reset=True, db_path=obs_db)
    database.ensure_default_studio_admin()
    database.create_studio_user_by_admin(
        username="sar_admin",
        email="sar_admin@example.com",
        password="AdminPassword123!",
        display_name="자동답변검증",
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
    chat_auto_reply.clear_runtime_state()
    chat_auto_reply.ensure_preset_rules_seeded()
    lcs.app.config["TESTING"] = True
    try:
        yield tmp_dir
    finally:
        chat_auto_reply.clear_runtime_state()
        shutil.rmtree(tmp_dir, ignore_errors=True)


def test_new_user_welcome_once_reset_and_official_excluded(isolated_env):
    chat_auto_reply.save_auto_reply_config({
        "mode": "AUTO",
        "enable_new_user_welcome": True,
        "welcome_message_template": "{user}님 반가워요! 오늘 라이브 혜택 확인하세요!",
    })
    # 공식/관리자 계정 제외
    w_admin = chat_auto_reply.check_and_build_welcome_reply("YOUTUBE", "📢 관리자")
    assert w_admin["should_welcome"] is False

    # 신규 아이디 최초 1회 발송
    w1 = chat_auto_reply.check_and_build_welcome_reply("YOUTUBE", "@newuser1")
    assert w1["should_welcome"] is True
    assert "newuser1님 반가워요!" in w1["reply"]

    # 동일 아이디 재등장 시 중복 발송 없음
    w2 = chat_auto_reply.check_and_build_welcome_reply("YOUTUBE", "newuser1")
    assert w2["should_welcome"] is False

    # 새 방송 초기화 후 다시 환영 가능
    chat_auto_reply.clear_runtime_state(chat_auto_reply._tenant_scope_key())
    w3 = chat_auto_reply.check_and_build_welcome_reply("YOUTUBE", "newuser1")
    assert w3["should_welcome"] is True


def test_purchase_link_custom_and_fallback_and_policy_faq(isolated_env):
    products = _sample_products()
    chat_auto_reply.save_auto_reply_config({
        "mode": "AUTO",
        "default_cooldown_sec": 0,
        "user_cooldown_sec": 0,
        "enable_purchase_reply": True,
        "purchase_link_url": "",
        "purchase_reply_template": "{user}님 구매링크: {purchase_link}",
        "enable_policy_faq": True,
        "shipping_policy_reply": "{user}님 매일 오후 2시 마감 당일출고됩니다!",
        "exchange_policy_reply": "{user}님 단순변심 교환·반품은 7일 이내 왕복 6,000원입니다!",
    })

    # 1) 구매 링크 미등록 시 기본 자사 쇼핑몰 URL 폴백
    r_buy_def = chat_auto_reply.evaluate_chat_message(
        "YOUTUBE", "민지", "구매 링크 어디 있나요?", products, pinned_product_num=1,
        default_purchase_link="https://shop.example.com/guest1/mall",
    )
    assert r_buy_def["delivery_target"] == "CHAT"
    assert r_buy_def["reply_status"] == "AUTO_SENT"
    assert "https://shop.example.com/guest1/mall" in r_buy_def["reply"]

    # 2) 별도 구매 링크 등록 시 등록 링크 우선 사용
    chat_auto_reply.save_auto_reply_config({"purchase_link_url": "https://buy.example.com/live-special"})
    r_buy_custom = chat_auto_reply.evaluate_chat_message(
        "TIKTOK", "철수", "어디서 사요? 링크 주세요", products, pinned_product_num=1,
        default_purchase_link="https://shop.example.com/guest1/mall",
    )
    assert r_buy_custom["delivery_target"] == "CHAT"
    assert "https://buy.example.com/live-special" in r_buy_custom["reply"]

    # 3) 미리 정해둔 배송/교환·반품 정책 답변 우선 적용
    r_ship = chat_auto_reply.evaluate_chat_message("YOUTUBE", "영희", "배송 언제 와요?", products, pinned_product_num=1)
    assert r_ship["delivery_target"] == "CHAT"
    assert "매일 오후 2시 마감 당일출고" in r_ship["reply"]

    r_ex = chat_auto_reply.evaluate_chat_message("YOUTUBE", "수지", "교환 반품 되나요?", products, pinned_product_num=1)
    assert r_ex["delivery_target"] == "CHAT"
    assert "왕복 6,000원" in r_ex["reply"]


def test_praise_reply_excludes_questions_and_respects_cooldown(isolated_env):
    products = _sample_products()
    chat_auto_reply.save_auto_reply_config({
        "mode": "AUTO",
        "enable_praise_reply": True,
        "praise_reply_template": "{user}님 응원 감사합니다 💖",
        "praise_cooldown_sec": 30,
    })

    # 질문/불량/환불 키워드가 섞여 있으면 칭찬 회신 제외
    r_excl = chat_auto_reply.evaluate_chat_message("YOUTUBE", "민수", "예뻐요 근데 불량이면 환불?", products, pinned_product_num=1)
    assert r_excl["matched_rule_name"] != "칭찬·응원 감사 회신"

    # 순수 칭찬/응원 댓글은 채팅 자동 회신
    r_p1 = chat_auto_reply.evaluate_chat_message("YOUTUBE", "하늘", "옷 너무 예뻐요! 응원합니다", products, pinned_product_num=1)
    assert r_p1["delivery_target"] == "CHAT"
    assert r_p1["matched_rule_name"] == "칭찬·응원 감사 회신"
    assert r_p1["reply_status"] == "AUTO_SENT"
    assert "하늘님 응원 감사합니다" in r_p1["reply"]

    # 쿨다운 내 연속 칭찬은 SUGGESTED로 억제
    r_p2 = chat_auto_reply.evaluate_chat_message("YOUTUBE", "바다", "최고예요 또 샀어요!", products, pinned_product_num=1)
    assert r_p2["cooldown_skipped"] is True
    assert r_p2["reply_status"] == "SUGGESTED"


def test_product_inquiry_routes_to_prompter_only_and_respects_manual_pin(isolated_env, monkeypatch):
    monkeypatch.setattr(lcs.inventory_manager, "get_all", lambda: _sample_products())
    database.set_overlay_state("pinned_product_num", 1)
    chat_auto_reply.save_auto_reply_config({
        "mode": "AUTO",
        "product_reply_target": "PROMPTER",
        "enable_new_user_welcome": True,
        "default_cooldown_sec": 0,
        "user_cooldown_sec": 0,
    })

    dispatched = []
    monkeypatch.setattr(
        lcs,
        "_safe_dispatch_outbound_chat",
        lambda plats, msg, chat_id=None, source="": dispatched.append((plats, msg, source)) or {"target_platforms": plats, "outbound_status": {}},
    )

    # 1) 신규 유저의 첫 채팅이 제품 문의("이거 얼마예요?")인 경우:
    #    - 제품 답변은 호스트 프롬프트 전용으로 자동 고정 (채팅창 미발송)
    #    - 신규 유저 환영 인사는 채팅창으로 1회 발송
    res = lcs.process_chat_payload({
        "type": "YOUTUBE",
        "chatname": "신규손님",
        "chatmessage": "이거 얼마예요?",
        "source": "youtube_direct",
    })
    assert res["status"] == "ok"
    assert res["delivery_target"] == "PROMPTER"
    assert "34,900원" in res["prompter_reply"]
    assert res["welcome_reply"]

    # 채팅창으로 나간 것은 AUTO_WELCOME 뿐 (AUTO_REPLY 제품답변은 미발송)
    sources = [s for _, _, s in dispatched]
    assert "AUTO_REPLY" not in sources
    assert "AUTO_WELCOME" in sources

    pinned = database.get_host_pinned_question()
    assert pinned["source"] == "AUTO_PRODUCT_QA"
    assert "34,900원" in pinned["answer_guide"]
    assert "1번 기모 후드" in pinned["product_summary"]

    # 2) PD가 수동 고정한 신선한 질문(15초 이내)은 자동 제품 문의가 덮어쓰지 않음
    database.pin_host_question("PD질문", "지금 타임세일 몇 분 남았나요?", platform="YOUTUBE", source="PD_MANUAL")
    lcs.process_chat_payload({
        "type": "YOUTUBE",
        "chatname": "두번째손님",
        "chatmessage": "1번 블랙 L 재고 남았나요?",
        "source": "youtube_direct",
    })
    pinned_after = database.get_host_pinned_question()
    assert pinned_after["source"] == "PD_MANUAL"
    assert pinned_after["user"] == "PD질문"


def test_obs_modal_prompter_mobile_e2e_and_overflow(isolated_env):
    pw = pytest.importorskip("playwright.sync_api")
    from werkzeug.serving import make_server

    pr_html = (ROOT / "templates/host_prompter.html").read_text(encoding="utf-8")
    assert "webrtc_motion_helper.js?v=1" in pr_html
    assert "webrtc_motion_helper.js?v=11" not in pr_html

    database.pin_host_question(
        user="궁금한고객",
        question="1번 기모 후드 블랙 L 재고 있나요?",
        platform="YOUTUBE",
        answer_guide="궁금한고객님, 1번 기모 후드 블랙 / L 현재 7개 남음입니다.",
        product_summary="1번 기모 후드 · 특가 34,900원 · 7개 남음",
        source="AUTO_PRODUCT_QA",
    )

    server = make_server("127.0.0.1", 0, lcs.app, threaded=True)
    port = server.server_port
    th = threading.Thread(target=server.serve_forever, daemon=True)
    th.start()
    try:
        with pw.sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                page = browser.new_page(viewport={"width": 1280, "height": 653})
                page.goto(f"http://127.0.0.1:{port}/auth/login", wait_until="domcontentloaded")
                page.fill('input[name="login_id"], #login_id', "sar_admin")
                page.fill('input[name="password"], #password', "AdminPassword123!")
                with page.expect_navigation(wait_until="domcontentloaded"):
                    page.click('button[type="submit"]')

                # 1) OBS 스튜디오: 규칙 모달 저장 및 재조회 + 0px 오버플로우
                page.goto(f"http://127.0.0.1:{port}/live-studio", wait_until="domcontentloaded")
                page.wait_for_selector("#btnOpenAutoReplyRulesModal", timeout=10000)

                for vw, vh in [(1280, 653), (1440, 740), (1536, 740)]:
                    page.set_viewport_size({"width": vw, "height": vh})
                    page.wait_for_timeout(150)
                    ov = page.evaluate(
                        "() => ({ x: Math.max(0, document.documentElement.scrollWidth - window.innerWidth), "
                        "y: Math.max(0, document.documentElement.scrollHeight - window.innerHeight) })"
                    )
                    assert ov["x"] == 0 and ov["y"] == 0, f"{vw}x{vh} overflow={ov}"

                page.click("#btnOpenAutoReplyRulesModal")
                page.wait_for_selector("#arCfgPurchaseLink", timeout=8000)
                page.fill("#arCfgWelcomeTemplate", "{user}님 어서오세요 테스트!")
                page.fill("#arCfgPurchaseLink", "https://buy.test.kr/live1")
                page.fill("#arCfgExchangePolicyReply", "7일 이내 교환/반품 가능 테스트!")
                page.fill("#arCfgPraiseTemplate", "{user}님 감사합니다 테스트!")
                page.select_option("#arCfgProductTarget", "PROMPTER")
                page.click("button:has-text('핵심 설정 저장')")
                page.wait_for_timeout(600)

                saved = chat_auto_reply.get_auto_reply_config()
                assert saved["welcome_message_template"] == "{user}님 어서오세요 테스트!"
                assert saved["purchase_link_url"] == "https://buy.test.kr/live1"
                assert saved["exchange_policy_reply"] == "7일 이내 교환/반품 가능 테스트!"
                assert saved["praise_reply_template"] == "{user}님 감사합니다 테스트!"
                assert saved["product_reply_target"] == "PROMPTER"

                # 2) 호스트 프롬프터(/host) 답변 가이드 표시 확인
                page.goto(f"http://127.0.0.1:{port}/host", wait_until="domcontentloaded")
                page.wait_for_function(
                    "() => (document.getElementById('pinnedQAnswerGuide')?.innerText || '').includes('7개 남음')",
                    timeout=8000,
                )
                assert "제품 문의 답변 가이드" in page.locator("#pinnedQBadge").inner_text()
                assert "1번 기모 후드" in page.locator("#pinnedQProductSummary").inner_text()

                # 3) 모바일 호스트(/host/mobile) 답변 가이드 표시 확인
                page.goto(f"http://127.0.0.1:{port}/host/mobile", wait_until="domcontentloaded")
                page.wait_for_function(
                    "() => (document.getElementById('mobilePromptAnswerGuide')?.innerText || '').includes('7개 남음')",
                    timeout=8000,
                )
                assert "1번 기모 후드" in page.locator("#mobilePromptProductSummary").inner_text()
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()
