# -*- coding: utf-8 -*-
"""
Milestone 5 (M10) — Standalone Shopping Mall Stabilization Regression Tests
Covers:
- `mall_common` primitives & preserved module aliases (`mall_database`, `mall_promotions`, `mall_cs_service`)
- `mall_database.restore_order_items_stock_tx` shared stock restoration across:
  1. Admin cancel (`update_mall_order_workflow`)
  2. Customer self-cancel (`cancel_mall_order_by_customer`)
  3. Expired unpaid auto-cancel (`mall_ops.cancel_expired_unpaid_orders`)
- R2 error/DoS/XSS guards:
  - Non-dict / malformed JSON returning HTTP 400 (never 500)
  - Oversized CSV import (> 5MB) returning HTTP 413
  - `mall_database._sanitize_safe_url` XSS scheme blocking & aliases
  - `app._obs_poll_lock` thread-safe OBS poll locking
  - `mall_common.js` & `checkout.html` malformed `localStorage` JSON resilience
"""

from __future__ import annotations

import io
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.request
import zlib
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright

MALL_DIR = Path(__file__).resolve().parents[2]
if str(MALL_DIR) not in sys.path:
    sys.path.insert(0, str(MALL_DIR))

ADMIN_EMAIL = "m10admin@golabang.test"
ADMIN_PASS = "M10AdminPass!2026"


@pytest.fixture(scope="session", autouse=True)
def _bootstrap_isolated_env(tmp_path_factory):
    boot_dir = tmp_path_factory.mktemp("m10_boot")
    os.environ["MALL_DB_PATH"] = str(boot_dir / "boot_m10.db")
    os.environ["OBS_PULL_ENABLED"] = "0"
    os.environ["MALL_MODE"] = "cloud"
    os.environ["MALL_SCHEDULER_ENABLED"] = "0"
    os.environ["MALL_ADMIN_EMAIL"] = ADMIN_EMAIL
    os.environ["MALL_ADMIN_PASSWORD"] = ADMIN_PASS

    import mall_common  # noqa: F401
    import mall_security  # noqa: F401
    import mall_database  # noqa: F401
    import mall_promotions  # noqa: F401
    import mall_cs_service  # noqa: F401
    import mall_ops  # noqa: F401
    import app as mall_app  # noqa: F401

    return boot_dir


@pytest.fixture()
def isolated_mall_db(tmp_path, monkeypatch):
    import mall_database
    import mall_ops
    import mall_security

    db_file = tmp_path / "m10_unit.db"
    monkeypatch.setenv("MALL_ADMIN_EMAIL", ADMIN_EMAIL)
    monkeypatch.setenv("MALL_ADMIN_PASSWORD", ADMIN_PASS)
    monkeypatch.setenv("OBS_PULL_ENABLED", "0")
    monkeypatch.setenv("MALL_MODE", "cloud")
    monkeypatch.setenv("MALL_SCHEDULER_ENABLED", "0")
    monkeypatch.setenv("MALL_ALLOW_TEST_BACKDATE", "1")
    mall_ops.stop_maintenance_scheduler(timeout_sec=1.0)
    mall_security.rate_limiter._hits.clear()
    mall_database.set_db_path(str(db_file), init=True)
    mall_database.ensure_default_mall_admin()
    return db_file


def _make_valid_png_bytes() -> bytes:
    def _chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    idat = zlib.compress(b"\x00\xff\x00\xff")
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")


def _login_admin(client) -> str:
    res = client.post("/auth/login", json={"email": ADMIN_EMAIL, "password": ADMIN_PASS})
    assert res.status_code == 200, res.get_json()
    return res.get_json()["csrf_token"]


def _seed_product(num: int, name: str, price: int = 25000, stock: int = 10):
    import mall_database

    return mall_database.upsert_product_from_obs(
        {
            "obs_product_id": num + 9000,
            "num": num,
            "name": name,
            "category": "TOP",
            "price": price,
            "live_price": price - 3000,
            "consumer_price": price + 10000,
            "image_url": "",
            "specs": f"{name} 상세",
            "options": [{"color": "블랙", "size": "M", "stock": stock}],
        }
    )


def _get_option_stock(num: int, color: str = "블랙", size: str = "M") -> int:
    import mall_database

    prod = mall_database.get_mall_product_by_num(num)
    assert prod is not None
    for opt in prod.get("options") or []:
        if opt["color"] == color and opt["size"] == size:
            return int(opt["stock"])
    raise AssertionError(f"Option {color}/{size} not found for product #{num}")


# ---------------------------------------------------------------------------
# 1. mall_common & Preserved Aliases
# ---------------------------------------------------------------------------


def test_mall_common_helpers_and_preserved_aliases(isolated_mall_db):
    import app as mall_app
    import mall_common
    import mall_cs_service
    import mall_database
    import mall_promotions

    # Preserved module-level aliases
    assert mall_database.parse_strict_int64 is mall_common.parse_strict_int64
    assert mall_promotions.parse_strict_non_neg_int is mall_common.parse_strict_non_neg_int
    assert mall_promotions.parse_strict_bool is mall_common.parse_bool_flag
    assert hasattr(mall_cs_service, "_parse_bool_flag")
    assert hasattr(mall_cs_service, "_now_str")

    # parse_bool_flag / parse_strict_bool
    assert mall_common.parse_bool_flag("true") is True
    assert mall_common.parse_bool_flag("0") is False
    assert mall_common.parse_bool_flag(float("nan"), default=True) is True

    # parse_strict_int64 / parse_strict_non_neg_int / parse_clamped_query_int
    assert mall_common.parse_strict_int64(True) is None
    assert mall_common.parse_strict_int64(999999999999999999999) is None
    assert mall_common.parse_strict_int64("42", min_val=1, max_val=100) == 42
    ok, val, _ = mall_common.parse_strict_non_neg_int("1,500", "금액")
    assert ok is True and val == 1500
    ok_bad, _, _ = mall_common.parse_strict_non_neg_int(True, "금액")
    assert ok_bad is False
    assert mall_common.parse_clamped_query_int("99999", 20, 1, 100) == 100
    assert mall_common.parse_clamped_query_int("0", 20, 1, 100) == 20

    # validate_uploaded_image_bytes
    png = _make_valid_png_bytes()
    ok_img, err_img = mall_common.validate_uploaded_image_bytes(png, "png", 1024 * 1024, "테스트 이미지")
    assert ok_img is True and err_img == ""
    ok_spoof, _ = mall_common.validate_uploaded_image_bytes(b"NOT_A_PNG", "png", 1024 * 1024, "테스트 이미지")
    assert ok_spoof is False
    ok_big, _ = mall_common.validate_uploaded_image_bytes(png, "png", 10, "테스트 이미지")
    assert ok_big is False

    # read_json_dict & read_request_payload & resolve_current_user
    with mall_app.app.test_request_context("/api/test", method="POST", data="[]", content_type="application/json"):
        parsed, err_resp = mall_common.read_json_dict()
        assert parsed is None and err_resp[1] == 400
        assert mall_common.read_request_payload() == {}

    with mall_app.app.test_request_context("/api/test", method="GET"):
        assert mall_common.resolve_current_user() is None


# ---------------------------------------------------------------------------
# 2. Shared Stock Restoration (restore_order_items_stock_tx) Across 3 Paths
# ---------------------------------------------------------------------------


def test_restore_order_items_stock_tx_shared_across_admin_customer_and_autocancel(isolated_mall_db):
    import mall_database
    import mall_ops

    _seed_product(1, "복구테스트 티셔츠", price=25000, stock=10)

    def _place_order(buyer_name: str, qty: int) -> dict:
        res = mall_database.create_mall_order(
            {
                "buyer_name": buyer_name,
                "buyer_phone": "010-1234-5678",
                "guest_password": "GuestPass123!",
                "address": "서울시 강남구 테헤란로 1",
                "zipcode": "06234",
                "source_page": "STORE",
                "payment_method": "BANK",
                "items": [{"num": 1, "color": "블랙", "size": "M", "quantity": qty}],
            }
        )
        assert res.get("ok"), res
        return res

    # 1) Admin cancel via update_mall_order_workflow
    ord_admin = _place_order("관리자취소", 2)
    assert _get_option_stock(1) == 8
    up_res = mall_database.update_mall_order_workflow(
        ord_admin["order_id"],
        order_status="주문취소",
        claim_reason="관리자 테스트 취소",
    )
    assert up_res.get("ok"), up_res
    assert _get_option_stock(1) == 10

    # 2) Customer self-cancel via cancel_mall_order_by_customer
    ord_cust = _place_order("고객셀프취소", 3)
    assert _get_option_stock(1) == 7
    cust_res = mall_database.cancel_mall_order_by_customer(order_id=ord_cust["order_id"], claim_reason="단순변심")
    assert cust_res.get("ok"), cust_res
    assert _get_option_stock(1) == 10

    # 3) Expired unpaid order auto-cancel via mall_ops.cancel_expired_unpaid_orders
    ord_auto = _place_order("미입금만료", 4)
    assert _get_option_stock(1) == 6
    mall_database.set_mall_store_info({"unpaid_cancel_hours": 1})
    conn = mall_database.get_connection()
    try:
        conn.execute("UPDATE mall_orders SET created_at = '2020-01-01 00:00:00' WHERE id = ?", (ord_auto["order_id"],))
        conn.commit()
    finally:
        conn.close()

    auto_res = mall_ops.cancel_expired_unpaid_orders(expire_hours=1)
    assert auto_res.get("cancelled_count", 0) >= 1
    assert _get_option_stock(1) == 10

    # Direct unit verification of restore_order_items_stock_tx fallback to first option
    ord_fb = _place_order("폴백테스트", 1)
    assert _get_option_stock(1) == 9
    conn = mall_database.get_connection()
    try:
        cur = conn.cursor()
        cur.execute("UPDATE mall_order_items SET color = '존재안함', size = 'XXXL' WHERE order_id = ?", (ord_fb["order_id"],))
        restored, events = mall_database.restore_order_items_stock_tx(cur, ord_fb["order_id"], "2026-12-18 12:00:00")
        conn.commit()
    finally:
        conn.close()
    assert len(restored) == 1 and restored[0]["quantity"] == 1
    assert isinstance(events, list)
    assert _get_option_stock(1) == 10


# ---------------------------------------------------------------------------
# 3. R2 Error, DoS, XSS & Concurrency Guards
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad_body", ["[]", '"str"', "123", "{malformed"])
@pytest.mark.parametrize(
    "endpoint,needs_admin",
    [
        ("/auth/login", False),
        ("/api/orders/create", False),
        ("/api/admin/store-info", True),
        ("/api/admin/orders/import-tracking", True),
    ],
)
def test_mall_routes_reject_non_dict_and_malformed_json_with_400(isolated_mall_db, bad_body, endpoint, needs_admin):
    import app as mall_app

    mall_app.app.config["TESTING"] = True
    with mall_app.app.test_client() as client:
        headers = {}
        if needs_admin:
            csrf = _login_admin(client)
            headers["X-CSRF-Token"] = csrf
        resp = client.post(endpoint, headers=headers, data=bad_body, content_type="application/json")
        assert resp.status_code == 400, f"{endpoint} with {bad_body!r} returned {resp.status_code}: {resp.get_data(as_text=True)}"


def test_mall_blueprint_routes_handle_non_dict_json_without_500(isolated_mall_db):
    import app as mall_app

    mall_app.app.config["TESTING"] = True
    with mall_app.app.test_client() as client:
        csrf = _login_admin(client)
        headers = {"X-CSRF-Token": csrf}
        for ep in ("/api/coupons/validate", "/api/admin/coupons/save", "/api/admin/notices/save", "/api/admin/faqs/save"):
            for bad in ("[]", '"str"', "123"):
                resp = client.post(ep, headers=headers, data=bad, content_type="application/json")
                assert resp.status_code < 500, f"{ep} returned {resp.status_code} on {bad}"


def test_oversized_tracking_csv_upload_rejected_413(isolated_mall_db):
    import app as mall_app

    mall_app.app.config["TESTING"] = True
    oversized_bytes = b"order_code,carrier,tracking_number\n" + (b"ORD1,cj,1234567890\n" * 300000)
    assert len(oversized_bytes) > 5 * 1024 * 1024

    with mall_app.app.test_client() as client:
        csrf = _login_admin(client)
        r_file = client.post(
            "/api/admin/orders/import-tracking",
            headers={"X-CSRF-Token": csrf},
            data={"file": (io.BytesIO(oversized_bytes), "big.csv")},
            content_type="multipart/form-data",
        )
        assert r_file.status_code == 413

        r_json = client.post(
            "/api/admin/orders/import-tracking",
            headers={"X-CSRF-Token": csrf},
            json={"csv_text": oversized_bytes.decode("ascii")},
        )
        assert r_json.status_code == 413


def test_sanitize_safe_url_blocks_xss_schemes_and_preserves_aliases(isolated_mall_db):
    import mall_database

    assert mall_database._sanitize_banner_link is mall_database._sanitize_safe_url
    assert mall_database._sanitize_banner_image_url is mall_database._sanitize_safe_url

    assert mall_database._sanitize_safe_url("https://example.com/p") == "https://example.com/p"
    assert mall_database._sanitize_safe_url("http://example.com/p") == "http://example.com/p"
    assert mall_database._sanitize_safe_url("/live") == "/live"
    assert mall_database._sanitize_safe_url("/live", allow_relative=False) == ""
    for bad in ("javascript:alert(1)", "JAVASCRIPT:alert(1)", "data:text/html,<script>", "vbscript:msgbox(1)", "//evil.com", "/\\evil.com"):
        assert mall_database._sanitize_safe_url(bad) == ""


def test_obs_poll_lock_thread_safety(isolated_mall_db, monkeypatch):
    import app as mall_app

    assert hasattr(mall_app, "_obs_poll_lock")
    assert hasattr(mall_app._obs_poll_lock, "acquire")

    monkeypatch.setattr(mall_app, "_is_obs_pull_enabled", lambda: True)
    call_count = 0
    count_lock = threading.Lock()

    def _fake_urlopen(req, timeout=1.5):
        nonlocal call_count
        with count_lock:
            call_count += 1
        time.sleep(0.01)
        raise OSError("mocked offline")

    monkeypatch.setattr(urllib.request, "urlopen", _fake_urlopen)
    mall_app._last_obs_poll_ts = 0.0

    errors: list[Exception] = []

    def _worker():
        try:
            mall_app.pull_sync_from_obs_server(force=True)
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=_worker) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5.0)

    assert not errors
    assert call_count >= 1


def test_mall_common_js_and_checkout_malformed_localstorage_resilience(isolated_mall_db):
    import app as mall_app
    import mall_database

    # 1) Node VM check on mall_common.js safe storage & dataset JSON parsers
    if shutil.which("node"):
        mall_common_js = str(MALL_DIR / "static" / "js" / "mall_common.js")
        js_code = f"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');
const store = {{ bad_key: '{{corrupted_json', good_key: '{{"name":"홍길동"}}' }};
const storage = {{
  getItem: (k) => (k in store ? store[k] : null),
  setItem: (k, v) => {{ store[k] = String(v); }},
  removeItem: (k) => {{ delete store[k]; }}
}};
const sandbox = {{
  window: {{}},
  document: {{
    getElementById: () => null,
    querySelector: () => null,
    querySelectorAll: () => [],
    addEventListener: () => {{}}
  }},
  localStorage: storage,
  sessionStorage: storage,
  fetch: async () => ({{ ok: true, status: 200, headers: {{ get: () => 'text/html' }}, text: async () => '<html>502</html>' }}),
}};
sandbox.window = sandbox;
vm.runInNewContext(fs.readFileSync({json.dumps(mall_common_js)}, 'utf8'), sandbox);
assert.deepStrictEqual(sandbox.mallReadStorageJson('local', 'bad_key', {{ fallback: true }}), {{ fallback: true }});
assert.strictEqual(JSON.stringify(sandbox.mallReadStorageJson('local', 'good_key', {{}})), JSON.stringify({{ name: '홍길동' }}));
assert.strictEqual(JSON.stringify(sandbox.mallParseDataset({{ dataset: {{ info: '[broken' }} }}, 'info', [])), '[]');
assert.strictEqual(sandbox.mallEscapeHtml('<script>x</script>'), '&lt;script&gt;x&lt;/script&gt;');
assert.strictEqual(sandbox.mallSafeImageUrl('javascript:alert(1)'), '');
assert.strictEqual(sandbox.mallSafeImageUrl('/\\\\evil.com/x.png'), '');
assert.strictEqual(sandbox.mallSafeHref('/\\\\evil.com'), '');
assert.strictEqual(sandbox.mallSafeImageUrl('/static/og-default.png'), '/static/og-default.png');
"""
        proc = subprocess.run(["node", "-e", js_code], capture_output=True, text=True, check=False)
        assert proc.returncode == 0, proc.stderr or proc.stdout

    # 2) Playwright check on /checkout with malformed localStorage & sessionStorage JSON
    _seed_product(1, "체크아웃 복원 테스트", price=30000, stock=5)
    from werkzeug.serving import make_server

    server = make_server("127.0.0.1", 0, mall_app.app, threaded=True)
    th = threading.Thread(target=server.serve_forever, daemon=True)
    th.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                ctx = browser.new_context(viewport={"width": 1440, "height": 900})
                page = ctx.new_page()
                page_errors: list[str] = []
                console_errors: list[str] = []
                asset_404s: list[str] = []
                page.on("pageerror", lambda e: page_errors.append(str(e)))
                page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
                page.on("response", lambda r: asset_404s.append(r.url) if r.status == 404 and "mall_common.js" in r.url else None)

                page.goto(f"{base_url}/", wait_until="domcontentloaded")
                page.evaluate("""() => {
                    localStorage.setItem('golabang_last_buyer', '{malformed_json!!!');
                    sessionStorage.setItem('golabang_checkout_items', '[bad_json');
                }""")
                page.goto(f"{base_url}/checkout", wait_until="domcontentloaded")
                page.wait_for_timeout(400)

                assert not asset_404s, f"404 on mall_common.js: {asset_404s}"
                assert not page_errors, f"Uncaught page errors with malformed storage: {page_errors}"
                assert not console_errors, f"Console errors on /checkout: {console_errors}"
                ctx.close()
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()


def test_moderate_mall_review_rejects_nan_and_inf_without_500(isolated_mall_db):
    import app as mall_app
    import mall_database

    _seed_product(1, "리뷰 모더레이션 상품", price=25000, stock=5)
    conn = mall_database.get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO mall_reviews (product_num, author, rating, content, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (1, "리뷰어", 5, "좋은 상품입니다", "2026-12-18 12:00:00"),
        )
        rid = int(cur.lastrowid)
        conn.commit()
    finally:
        conn.close()

    # Direct DB call with float("nan") / float("inf")
    for bad_val in (float("nan"), float("inf"), float("-inf")):
        res = mall_database.moderate_mall_review(rid, is_hidden=bad_val)
        assert res.get("ok") is True

    # HTTP route with "NaN" / "Infinity" / non-finite string / numeric
    mall_app.app.config["TESTING"] = True
    with mall_app.app.test_client() as client:
        csrf = _login_admin(client)
        headers = {"X-CSRF-Token": csrf}
        for payload in (
            {"review_id": rid, "is_hidden": "NaN"},
            {"review_id": rid, "is_hidden": "Infinity"},
            {"review_id": rid, "is_hidden": 1e309 if False else "inf"},
        ):
            r = client.post("/api/admin/reviews/moderate", headers=headers, json=payload)
            assert r.status_code < 500, f"moderate returned {r.status_code} on {payload}"
        # Also raw JSON containing NaN / Infinity
        for raw in (
            f'{{"review_id": {rid}, "is_hidden": NaN}}',
            f'{{"review_id": {rid}, "is_hidden": Infinity}}',
        ):
            r_raw = client.post("/api/admin/reviews/moderate", headers=headers, data=raw, content_type="application/json")
            assert r_raw.status_code < 500, f"moderate raw returned {r_raw.status_code} on {raw}"
