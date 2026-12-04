# -*- coding: utf-8 -*-
"""
M9: 상세페이지 HTML 편집기 · Allowlist HTML Sanitizer · /product & /live 안전 렌더링 단위/통합 테스트
"""

import os
import sys
from pathlib import Path

import pytest

MALL_DIR = Path(__file__).resolve().parents[2]
if str(MALL_DIR) not in sys.path:
    sys.path.insert(0, str(MALL_DIR))

ADMIN_EMAIL = "m9admin@golabang.test"
ADMIN_PASS = "M9AdminPass!2026"


@pytest.fixture(scope="session", autouse=True)
def _bootstrap_isolated_env(tmp_path_factory):
    boot_dir = tmp_path_factory.mktemp("m9_boot")
    os.environ["MALL_DB_PATH"] = str(boot_dir / "boot_m9.db")
    os.environ["OBS_PULL_ENABLED"] = "0"
    os.environ["MALL_MODE"] = "cloud"
    os.environ["MALL_SCHEDULER_ENABLED"] = "0"
    os.environ["MALL_ADMIN_EMAIL"] = ADMIN_EMAIL
    os.environ["MALL_ADMIN_PASSWORD"] = ADMIN_PASS

    import mall_security  # noqa: F401
    import mall_database  # noqa: F401
    import app as mall_app  # noqa: F401
    return boot_dir


@pytest.fixture()
def isolated_mall_db(tmp_path, monkeypatch):
    import mall_database
    import mall_security

    db_file = tmp_path / "m9_unit.db"
    monkeypatch.setenv("MALL_ADMIN_EMAIL", ADMIN_EMAIL)
    monkeypatch.setenv("MALL_ADMIN_PASSWORD", ADMIN_PASS)
    monkeypatch.setenv("OBS_PULL_ENABLED", "0")
    monkeypatch.setenv("MALL_MODE", "cloud")
    monkeypatch.setenv("MALL_SCHEDULER_ENABLED", "0")
    mall_security.rate_limiter._hits.clear()
    mall_database.set_db_path(str(db_file), init=True)
    mall_database.ensure_default_mall_admin()
    return db_file


def _login_admin(client) -> str:
    res = client.post("/auth/login", json={"email": ADMIN_EMAIL, "password": ADMIN_PASS})
    assert res.status_code == 200, res.get_json()
    return res.get_json()["csrf_token"]


def test_sanitize_detail_html_allows_safe_markup_and_blocks_xss():
    import mall_security

    raw = (
        '<h2 style="color: #4f46e5; text-align: center;">프리미엄 원단</h2>'
        '<p><strong>특장점</strong> 및 <em>스타일링</em></p>'
        '<ul><li>면 100%</li><li>국내 제작</li></ul>'
        '<table><thead><tr><th align="center">항목</th><th>내용</th></tr></thead>'
        '<tbody><tr><td colspan="2">자유 사이즈</td></tr></tbody></table>'
        '<a href="https://example.com/guide" target="_blank">가이드</a>'
        '<img src="/static/uploads/products/sample.png" alt="상세컷" onerror="alert(1)">'
        '<script>alert("xss")</script>'
        '<iframe src="https://evil.test/x"></iframe>'
        '<svg onload="alert(2)"><circle r="10"></circle></svg>'
        '<a href="javascript:alert(3)">악성링크</a>'
        '<div style="color:#0f172a; background:url(javascript:alert(4)); position:fixed;">안전텍스트</div>'
    )
    cleaned = mall_security.sanitize_detail_html(raw)

    assert "<h2>" not in cleaned or "<h2 style=" in cleaned
    assert 'style="color: #4f46e5; text-align: center"' in cleaned
    assert "<strong>특장점</strong>" in cleaned
    assert "<em>스타일링</em>" in cleaned
    assert "<ul><li>면 100%</li><li>국내 제작</li></ul>" in cleaned
    assert '<table><thead><tr><th align="center">항목</th><th>내용</th></tr></thead>' in cleaned
    assert '<td colspan="2">자유 사이즈</td>' in cleaned
    assert 'href="https://example.com/guide"' in cleaned
    assert 'rel="noopener noreferrer"' in cleaned
    assert 'src="/static/uploads/products/sample.png"' in cleaned
    assert 'loading="lazy"' in cleaned
    assert "onerror" not in cleaned.lower()
    assert "<script" not in cleaned.lower()
    assert "alert(" not in cleaned
    assert "<iframe" not in cleaned.lower()
    assert "<svg" not in cleaned.lower()
    assert "javascript:" not in cleaned.lower()
    assert "position: fixed" not in cleaned.lower()
    assert '<div style="color: #0f172a">안전텍스트</div>' in cleaned


def test_sanitize_detail_html_autoclose_and_plain_text_compat():
    import mall_security

    # 미닫힘 태그 자동 닫기
    unclosed = "<div><p><b>미닫힘 텍스트"
    fixed = mall_security.sanitize_detail_html(unclosed)
    assert fixed == "<div><p><b>미닫힘 텍스트</b></p></div>"

    # 기존 평문(줄바꿈 포함) 하위 호환 + 특수문자 이스케이프
    plain = "첫째 줄 50% 할인 & 무료배송\n둘째 줄 사이즈 팁"
    plain_html = mall_security.sanitize_detail_html(plain)
    assert plain_html == "첫째 줄 50% 할인 &amp; 무료배송<br>둘째 줄 사이즈 팁"

    # OG 메타용 평문 스트리퍼
    stripped = mall_security.strip_html_to_plain_text(
        '<h2>제목</h2><p>첫 번째 &amp; 두 번째</p><script>evil()</script><p>끝</p>'
    )
    assert stripped == "제목 첫 번째 & 두 번째 끝"
    assert "<" not in stripped and "evil" not in stripped

    # contenteditable 에 이스케이프되어 저장된 HTML 소스 복구 + XSS 차단
    escaped_paste = (
        '<div>&lt;p style="font-size: 13px; letter-spacing: 0.25em; color: #a3a3a3;"&gt;ABENAKI OFFICIAL ARCHIVE&lt;/p&gt;</div>'
        '<div>&lt;h1 style="font-size: 30px; word-break: keep-all;"&gt;듀얼핏 리버시블 아노락&lt;/h1&gt;</div>'
        '<div>&lt;script&gt;evil()&lt;/script&gt;</div>'
    )
    recovered = mall_security.sanitize_detail_html(escaped_paste)
    assert "<p style=\"font-size: 13px; letter-spacing: 0.25em; color: #a3a3a3\">ABENAKI OFFICIAL ARCHIVE</p>" in recovered
    assert "<h1 style=\"font-size: 30px; word-break: keep-all\">듀얼핏 리버시블 아노락</h1>" in recovered
    assert "<script" not in recovered.lower()
    assert "&lt;h1" not in recovered


def test_product_crud_and_pages_render_sanitized_detail_html(isolated_mall_db):
    import app as mall_app
    import mall_database

    client = mall_app.app.test_client()
    csrf = _login_admin(client)

    payload = {
        "num": 701,
        "category": "TOP",
        "name": "HTML 에디터 테스트 셔츠",
        "price": 39000,
        "consumer_price": 49000,
        "live_price": 35000,
        "specs": "",
        "detail_content": (
            '<h2>체크 포인트</h2>'
            '<p style="color:#4f46e5;"><strong>고밀도</strong> 코튼</p>'
            '<table><tbody><tr><th>두께감</th><td>보통</td></tr></tbody></table>'
            '<script>window.__xss=1;</script>'
            '<img src="https://example.com/a.jpg" onerror="window.__xss=2">'
        ),
        "options": [{"color": "화이트", "size": "M", "stock": 5}],
    }
    res = client.post("/api/admin/products/add", json=payload, headers={"X-CSRF-Token": csrf})
    assert res.status_code == 200, res.get_json()
    prod = res.get_json()["product"]
    assert "<script" not in prod["detail_content"].lower()
    assert "onerror" not in prod["detail_content"].lower()
    assert "<h2>체크 포인트</h2>" in prod["detail_content"]

    # 공개 API 및 라이브 상태에 detail_content_html 제공 확인
    api_prod = client.get("/api/products").get_json()["products"][0]
    assert "<h2>체크 포인트</h2>" in api_prod["detail_content_html"]
    assert "onerror" not in api_prod["detail_content_html"].lower()

    # /product/701 HTML 렌더링 + og:description 평문 확인
    detail_html = client.get("/product/701").get_data(as_text=True)
    assert "<h2>체크 포인트</h2>" in detail_html
    assert 'style="color: #4f46e5"' in detail_html
    assert "<table><tbody><tr><th>두께감</th><td>보통</td></tr></tbody></table>" in detail_html
    assert "<script>window.__xss=1;</script>" not in detail_html
    assert '<meta property="og:description" content="체크 포인트 고밀도 코튼 두께감 보통">' in detail_html

    # /live 핀 상품 초기 렌더링 확인
    mall_database.update_live_state_bundle({"is_live": True, "pinned_product_num": 701})
    live_html = client.get("/live").get_data(as_text=True)
    assert "<h2>체크 포인트</h2>" in live_html
    assert "<script>window.__xss=1;</script>" not in live_html


def test_product_draft_save_visibility_and_publish(isolated_mall_db):
    import app as mall_app
    import mall_database

    client = mall_app.app.test_client()
    csrf = _login_admin(client)

    # 1. 상품명/가격/옵션 없이도 임시저장 가능
    res = client.post(
        "/api/admin/products/add",
        json={"num": 702, "is_draft": True, "detail_content": "<p>작성 중 본문</p>"},
        headers={"X-CSRF-Token": csrf},
    )
    assert res.status_code == 200, res.get_json()
    draft = res.get_json()["product"]
    assert draft["is_draft"] is True
    assert draft["name"] == "임시저장 상품 #702"
    assert draft["price"] == 0

    # 관리자 조회에서는 보이지만 일반 스토어·공개 API·고객 상세페이지에서는 숨김
    assert any(p["num"] == 702 for p in mall_database.get_all_mall_products(include_drafts=True))
    assert all(p["num"] != 702 for p in mall_database.get_all_mall_products())
    api_prods = client.get("/api/products").get_json()["products"]
    assert all(p["num"] != 702 for p in api_prods)
    home_html = client.get("/").get_data(as_text=True)
    assert "임시저장 상품 #702" not in home_html

    # 관리자는 /product/702 미리보기 가능, 비로그인 고객은 리다이렉트(비공개)
    admin_preview = client.get("/product/702")
    assert admin_preview.status_code == 200
    guest_client = mall_app.app.test_client()
    guest_resp = guest_client.get("/product/702")
    assert guest_resp.status_code == 302

    # 2. 판매 등록(is_draft=False)으로 전환 시 스토어·고객 상세에 즉시 노출
    pub_res = client.post(
        "/api/admin/products/update",
        json={
            "id": draft["id"],
            "name": "정식 출시 자켓",
            "price": 79000,
            "is_draft": False,
            "options": [{"color": "네이비", "size": "L", "stock": 5}],
        },
        headers={"X-CSRF-Token": csrf},
    )
    assert pub_res.status_code == 200, pub_res.get_json()
    published = pub_res.get_json()["product"]
    assert published["is_draft"] is False
    assert published["name"] == "정식 출시 자켓"
    assert guest_client.get("/product/702").status_code == 200
    assert "정식 출시 자켓" in guest_client.get("/").get_data(as_text=True)
