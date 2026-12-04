"""Playwright E2E tests for Admin WYSIWYG + HTML Source Editor and safe rendering on /product & /live."""

from __future__ import annotations

import pytest
from playwright.sync_api import BrowserContext, Page, expect

from e2e.helpers import (
    assert_no_horizontal_overflow,
    assert_no_main_internal_vertical_scroll,
    attach_page_diagnostics,
)


def _login_browser_context(
    context: BrowserContext,
    base_url: str,
    email: str,
    password: str,
) -> Page:
    page = context.new_page()
    page.goto(f"{base_url}/auth/login", wait_until="domcontentloaded")
    res = page.evaluate(
        """async ({ email, password }) => {
            const csrf = document.querySelector('meta[name="csrf-token"]')?.content || '';
            const resp = await fetch('/auth/login', {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRF-Token': csrf
                },
                body: JSON.stringify({ email, password, next: '/' })
            });
            return { status: resp.status, body: await resp.text() };
        }""",
        {"email": email, "password": password},
    )
    assert res["status"] == 200, f"Login failed: {res}"
    return page


@pytest.mark.tier1
def test_e2e_detail_html_editor_admin_product_and_live(
    server_factory,
    api_client_factory,
    desktop_context_factory,
    mobile_context_factory,
):
    srv = server_factory(seed_products=True)
    api = api_client_factory(srv)
    api.login(srv.admin_email, srv.admin_password)

    ctx = desktop_context_factory()
    page = _login_browser_context(ctx, srv.base_url, srv.admin_email, srv.admin_password)
    diag = attach_page_diagnostics(page)

    # 1. Admin: 상품 등록 모달에서 비주얼 편집 + HTML 코드 전환 편집 + XSS 차단 확인
    page.goto(f"{srv.base_url}/admin", wait_until="domcontentloaded")
    page.locator("#adminTabProducts").click()
    page.locator("#btnOpenNewProductModal").click()
    expect(page.locator("#adminProductModal")).to_be_visible()
    expect(page.locator("#apDetailEditorVisual")).to_be_visible()
    expect(page.locator("#apDetailContent")).to_be_hidden()

    # 비주얼 편집기에서 표 삽입 버튼 테스트 후 HTML 붙여넣기(paste) 자동 렌더링 검증
    page.locator("#btnApEditorTable").click()
    expect(page.locator("#apDetailEditorVisual table")).to_be_visible()

    # 비주얼 편집기 상태에서 HTML 코드를 직접 붙여넣어도 즉시 렌더링(미리보기)되고 XSS는 차단되어야 함
    page.locator("#apDetailEditorVisual").evaluate("""(el) => {
        const dt = new DataTransfer();
        dt.setData('text/plain', '<h3>붙여넣기 미리보기</h3><p>본문</p><script>window.__xssPaste=1;</script>');
        const ev = new ClipboardEvent('paste', { clipboardData: dt, bubbles: true, cancelable: true });
        el.dispatchEvent(ev);
    }""")
    expect(page.locator("#apDetailEditorVisual h3")).to_contain_text("붙여넣기 미리보기")
    assert page.evaluate("() => window.__xssPaste") is None

    page.locator("#btnApEditorSource").click()
    expect(page.locator("#apDetailContent")).to_be_visible()
    expect(page.locator("#apDetailEditorVisual")).to_be_hidden()

    rich_html = (
        '<h2 style="color:#4f46e5;">프리미엄 린넨 원단</h2>'
        '<p><strong>고밀도</strong> 통기성 소재 안내</p>'
        '<table><thead><tr><th>사이즈</th><th>총장</th></tr></thead>'
        '<tbody><tr><td>FREE</td><td>72cm</td></tr></tbody></table>'
        '<script>window.__xssDetail=1;</script>'
        '<img src="/static/og-default.png" alt="상세컷" onerror="window.__xssDetail=2">'
    )
    page.locator("#apDetailContent").fill(rich_html)

    # 다시 비주얼 모드로 전환해도 XSS 스크립트가 실행되지 않고 미리보기 DOM만 반영되어야 함
    page.locator("#btnApEditorVisual").click()
    expect(page.locator("#apDetailEditorVisual h2")).to_contain_text("프리미엄 린넨 원단")
    expect(page.locator("#apDetailEditorVisual table")).to_be_visible()
    assert page.evaluate("() => window.__xssDetail") is None

    page.locator("#apNum").fill("920")
    page.locator("#apName").fill("HTML 에디터 린넨 셔츠")
    page.locator("#apPrice").fill("59000")
    page.locator("#btnApSaveSubmit").click()
    expect(page.locator("#adminProductsListContainer")).to_contain_text("HTML 에디터 린넨 셔츠")

    # 2. 일반 상품 상세페이지(/product/920): HTML 실제 렌더링 + XSS 미실행 + OG 메타 평문 + 레이아웃 검증
    page.goto(f"{srv.base_url}/product/920", wait_until="domcontentloaded")
    detail_box = page.locator(".ax-detail-content-body.ax-rich-content")
    expect(detail_box).to_be_visible()
    expect(detail_box.locator("h2")).to_contain_text("프리미엄 린넨 원단")
    expect(detail_box.locator("strong")).to_contain_text("고밀도")
    expect(detail_box.locator("table th").first).to_contain_text("사이즈")
    expect(detail_box.locator("table td").first).to_contain_text("FREE")
    assert page.evaluate("() => window.__xssDetail") is None

    og_desc = page.locator('meta[property="og:description"]').get_attribute("content") or ""
    assert "프리미엄 린넨 원단" in og_desc
    assert "<h2>" not in og_desc

    assert_no_horizontal_overflow(page)
    assert_no_main_internal_vertical_scroll(page)

    # 3. 라이브 커머스(/live): OBS 핀 전환 후 동일 HTML 본문 렌더링 확인
    sync_resp = api.sync_from_obs(
        {
            "action": "pin_product",
            "is_live": True,
            "pinned_product_num": 920,
        },
        srv.sync_secret,
    )
    assert sync_resp.status_code == 200

    page.goto(f"{srv.base_url}/live", wait_until="domcontentloaded")
    live_box = page.locator("#detailFullDescription")
    expect(live_box).to_be_visible()
    expect(live_box.locator("h2")).to_contain_text("프리미엄 린넨 원단")
    expect(live_box.locator("table")).to_be_visible()
    assert page.evaluate("() => window.__xssDetail") is None
    diag.assert_clean("desktop_detail_html_editor")

    # 4. Mobile (390x844) 레이아웃 가로 오버플로우 0건 확인
    mob_ctx = mobile_context_factory()
    mob_page = mob_ctx.new_page()
    mob_diag = attach_page_diagnostics(mob_page)
    mob_page.goto(f"{srv.base_url}/product/920", wait_until="domcontentloaded")
    expect(mob_page.locator(".ax-detail-content-body.ax-rich-content h2")).to_contain_text("프리미엄 린넨 원단")
    assert_no_horizontal_overflow(mob_page)
    assert_no_main_internal_vertical_scroll(mob_page)
    mob_diag.assert_clean("mobile_detail_html_editor")


@pytest.mark.tier1
def test_e2e_category_korean_code_fallback_and_product_draft_flow(
    server_factory,
    desktop_context_factory,
):
    srv = server_factory(seed_products=True)
    ctx = desktop_context_factory()
    page = _login_browser_context(ctx, srv.base_url, srv.admin_email, srv.admin_password)
    diag = attach_page_diagnostics(page)

    # 1. 카테고리 관리: 코드 입력란에 한글('바람막이') 입력해도 에러 없이 자동 코드로 생성되는지 확인
    page.goto(f"{srv.base_url}/admin", wait_until="domcontentloaded")
    page.locator("#adminTabCategories").click()
    page.locator("#catNewName").fill("레인코트")
    page.locator("#catNewCode").fill("바람막이")
    page.locator("#btnCreateCategory").click()
    expect(page.locator("#adminCategoriesTbody")).to_contain_text("레인코트")

    # 2. 상품 임시저장 -> 목록 '임시저장' 배지 + 비회원 비노출 -> '판매 등록하기' 후 노출 확인
    page.locator("#adminTabProducts").click()
    page.locator("#btnOpenNewProductModal").click()
    expect(page.locator("#adminProductModal")).to_be_visible()
    page.locator("#apNum").fill("930")
    page.locator("#apName").fill("임시저장 테스트 코트")
    page.locator("#apPrice").fill("89000")
    page.locator("#btnApSaveDraft").click()

    expect(page.locator("#apDraftStatusBadge")).to_be_visible()
    expect(page.locator("#btnApSaveSubmit")).to_contain_text("판매 등록하기")
    expect(page.locator("#adminProductsListContainer")).to_contain_text("임시저장 테스트 코트")
    expect(page.locator("#adminProductsListContainer")).to_contain_text("임시저장")

    # 비회원 컨텍스트에서는 / 및 /product/930 비노출
    guest_ctx = desktop_context_factory()
    guest_page = guest_ctx.new_page()
    guest_page.goto(f"{srv.base_url}/", wait_until="domcontentloaded")
    assert "임시저장 테스트 코트" not in guest_page.locator("body").inner_text()
    guest_page.goto(f"{srv.base_url}/product/930", wait_until="domcontentloaded")
    expect(guest_page).to_have_url(f"{srv.base_url}/")

    # 관리자 모달에서 '판매 등록하기' 클릭 -> 정식 출시 후 비회원도 조회 가능
    page.locator("#btnApSaveSubmit").click()
    expect(page.locator("#adminProductModal")).to_be_hidden()
    guest_page.goto(f"{srv.base_url}/product/930", wait_until="domcontentloaded")
    expect(guest_page.locator("h1")).to_contain_text("임시저장 테스트 코트")
    diag.assert_clean("desktop_category_fallback_and_draft_flow")
