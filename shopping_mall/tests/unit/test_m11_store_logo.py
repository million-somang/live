# -*- coding: utf-8 -*-
"""
Milestone 11 (M11) — Store Brand Logo Upload, Reset, Spec Guidance & Tenant Isolation Tests
Covers SPEC.md §4 (R1-R5):
1. R1 Unit & URL Sanitization:
   - DEFAULT_STORE_INFO["logo_url"] == "" & _STORE_INFO_MAX_LEN["logo_url"] == 300
   - sanitize_store_logo_url allow/deny matrix
   - POST /api/admin/store-info rejects unsafe logo_url (400), preserves when omitted,
     and cleans up / logs STORE_LOGO_RESET when explicitly cleared to ""
2. R2 Upload & Reset APIs:
   - Auth & CSRF enforcement (401 / 403)
   - Upload PNG (360x96), WebP (240x240), JPG (48x48 min & 2000x2000 max) -> 200,
     logo_<ts>_<hex>.<ext> saved & fetchable (200), STORE_LOGO_UPDATE audit log recorded
   - Replacement upload cleans up previous logo_* file from disk
   - Rejection (400) without mutating existing logo_url: SVG, HTML/JS spoofed as .png,
     mismatched magic bytes, >2MB, <48px (47x100, 100x47), >2000px (2001x100, 100x2001,
     and crafted huge-dimension PNG returning dimension error cleanly)
   - DELETE /api/admin/store-info/logo & POST /api/admin/store-info/logo/reset reset
     logo_url to "", remove old file, log STORE_LOGO_RESET, and revert storefront HTML
3. Tenant A/B & HQ 6001 Isolation:
   - Provisioned tenants alpha & beta in isolated tmp_path (monkeypatched upload dirs)
     upload distinct logos without affecting each other or HQ, serve under
     /<slug>/mall/static/uploads/products/..., and reset independently
4. Static Compliance & Playwright Visual Inspection (1280x800 & 390x844):
   - astryx_mall.css placement before body.ax-promo-page & .ax-is-hidden, zero !important,
     zero overflow-y: auto/scroll in new rules, balanced braces, template & JS compliance
   - Playwright upload -> live header/footer/favicon/og:image -> reload persistence ->
     reset -> desktop (1280x800) & mobile (390x844) layout & diagnostic checks
"""

from __future__ import annotations

import io
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest
from bs4 import BeautifulSoup
from PIL import Image
from playwright.sync_api import sync_playwright

MALL_DIR = Path(__file__).resolve().parents[2]
ROOT_DIR = MALL_DIR.parent
if str(MALL_DIR) not in sys.path:
    sys.path.insert(0, str(MALL_DIR))

ADMIN_EMAIL = "m11admin@golabang.test"
ADMIN_PASS = "M11AdminPass!2026"

_LOGO_FILENAME_RE = re.compile(r"^logo_[0-9]+_[0-9a-f]{8}\.(?:png|webp|jpe?g)\Z", re.IGNORECASE)


@pytest.fixture(scope="session", autouse=True)
def _bootstrap_isolated_env(tmp_path_factory):
    """모듈 임포트 전부터 프로덕션 DB 및 업로드 디렉토리 접근을 완전히 격리합니다."""
    boot_dir = tmp_path_factory.mktemp("m11_boot")
    upload_dir = boot_dir / "boot_uploads_products"
    upload_dir.mkdir(parents=True, exist_ok=True)
    os.environ["MALL_DB_PATH"] = str(boot_dir / "boot_m11.db")
    os.environ["MALL_BACKUP_DIR"] = str(boot_dir / "boot_backups")
    os.environ["MALL_PRODUCT_UPLOAD_DIR"] = str(upload_dir)
    os.environ["OBS_PULL_ENABLED"] = "0"
    os.environ["MALL_MODE"] = "cloud"
    os.environ["MALL_SCHEDULER_ENABLED"] = "0"
    os.environ["MALL_ADMIN_EMAIL"] = ADMIN_EMAIL
    os.environ["MALL_ADMIN_PASSWORD"] = ADMIN_PASS

    import mall_database  # noqa: F401
    import mall_ops  # noqa: F401
    import mall_security  # noqa: F401
    import app as mall_app  # noqa: F401

    return boot_dir


@pytest.fixture()
def isolated_hq_env(tmp_path, monkeypatch):
    """각 HQ 단위/API 테스트마다 독립된 SQLite DB와 업로드 디렉토리를 구성합니다."""
    import app as mall_app
    import mall_database
    import mall_ops
    import mall_security

    db_file = tmp_path / "m11_hq.db"
    backup_dir = tmp_path / "backups"
    upload_dir = tmp_path / "uploads" / "products"
    upload_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("MALL_ADMIN_EMAIL", ADMIN_EMAIL)
    monkeypatch.setenv("MALL_ADMIN_PASSWORD", ADMIN_PASS)
    monkeypatch.setenv("MALL_BACKUP_DIR", str(backup_dir))
    monkeypatch.setenv("MALL_PRODUCT_UPLOAD_DIR", str(upload_dir))
    monkeypatch.setenv("OBS_PULL_ENABLED", "0")
    monkeypatch.setenv("MALL_MODE", "cloud")
    monkeypatch.setenv("MALL_SCHEDULER_ENABLED", "0")
    monkeypatch.setattr(mall_app, "UPLOAD_PRODUCTS_DIR", str(upload_dir))
    monkeypatch.setattr(mall_app, "_get_upload_products_dir", lambda: str(upload_dir))
    monkeypatch.setattr(mall_app.app, "config", {**mall_app.app.config, "TESTING": True})

    mall_ops.stop_maintenance_scheduler(timeout_sec=1.0)
    mall_security.rate_limiter._hits.clear()
    mall_database.set_db_path(str(db_file), init=True)
    mall_database.ensure_default_mall_admin()
    return {"db_file": db_file, "upload_dir": upload_dir, "mall_app": mall_app}


def _make_raster_bytes(
    fmt: str,
    width: int,
    height: int,
    color: tuple[int, ...] = (79, 70, 229, 255),
    mode: str = "RGBA",
) -> bytes:
    buf = io.BytesIO()
    if fmt.upper() == "JPEG":
        rgb_color = color[:3] if len(color) >= 3 else (79, 70, 229)
        img = Image.new("RGB", (width, height), rgb_color)
        img.save(buf, format="JPEG", quality=85)
    elif fmt.upper() == "WEBP":
        img = Image.new(mode, (width, height), color)
        img.save(buf, format="WEBP")
    else:
        fill = 1 if mode == "1" else color
        img = Image.new(mode, (width, height), fill)
        img.save(buf, format="PNG")
    return buf.getvalue()


def _extract_csrf_token(html: str) -> str:
    m = re.search(r'<meta\s+name="csrf-token"\s+content="([^"]+)"', html)
    if m:
        return m.group(1)
    m2 = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
    return m2.group(1) if m2 else ""


def _login_client(client, email: str, password: str, base_prefix: str = "") -> str:
    login_page = client.get(f"{base_prefix}/auth/login?next={base_prefix}/admin")
    assert login_page.status_code == 200
    csrf_tok = _extract_csrf_token(login_page.get_data(as_text=True))
    assert csrf_tok
    resp = client.post(
        f"{base_prefix}/auth/login",
        data={
            "csrf_token": csrf_tok,
            "email": email,
            "password": password,
            "next": f"{base_prefix}/admin",
        },
        follow_redirects=False,
    )
    assert resp.status_code in (200, 302, 303), resp.get_data(as_text=True)
    admin_resp = client.get(f"{base_prefix}/admin")
    assert admin_resp.status_code == 200
    return _extract_csrf_token(admin_resp.get_data(as_text=True)) or csrf_tok


def _create_member_and_login(client, email: str, password: str = "MemberPass123!") -> str:
    import mall_database

    res = mall_database.create_mall_user(
        email=email,
        password=password,
        name="일반회원",
        phone="010-1234-5678",
        zipcode="06236",
        address="서울시 강남구 테헤란로 152",
        address_detail="5층",
    )
    assert res["ok"], res
    login_page = client.get("/auth/login")
    csrf_tok = _extract_csrf_token(login_page.get_data(as_text=True))
    resp = client.post(
        "/auth/login",
        data={"csrf_token": csrf_tok, "email": email, "password": password},
        follow_redirects=False,
    )
    assert resp.status_code in (200, 302, 303)
    home = client.get("/")
    return _extract_csrf_token(home.get_data(as_text=True)) or csrf_tok


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_server(url: str, timeout_sec: float = 12.0) -> None:
    deadline = time.time() + timeout_sec
    last_err = None
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=1.5) as r:
                if r.status < 500:
                    return
        except Exception as exc:
            last_err = exc
        time.sleep(0.15)
    raise RuntimeError(f"Server did not become ready at {url}: {last_err}")


def _assert_no_overflow_or_main_vscroll(page, label: str) -> None:
    dims = page.evaluate(
        """() => {
            const doc = document.documentElement;
            const issues = [];
            const els = document.querySelectorAll('body *');
            for (const el of els) {
                if (el.closest('.ax-dialog-card, .ax-dialog-body, .ax-lightbox-card')) continue;
                const cs = window.getComputedStyle(el);
                if (!cs || cs.display === 'none' || cs.visibility === 'hidden') continue;
                const r = el.getBoundingClientRect();
                if (r.width === 0 || r.height === 0) continue;
                if (cs.overflowY === 'auto' || cs.overflowY === 'scroll') {
                    const hasMax = cs.maxHeight && cs.maxHeight !== 'none';
                    if (hasMax || el.scrollHeight > el.clientHeight + 2) {
                        issues.push(el.tagName + '#' + (el.id || '') + '.' + (el.className || ''));
                    }
                }
            }
            return { sw: doc.scrollWidth, iw: window.innerWidth, issues };
        }"""
    )
    assert dims["sw"] <= dims["iw"], f"[{label}] horizontal overflow: {dims['sw']} > {dims['iw']}"
    assert dims["issues"] == [], f"[{label}] main internal vertical scroll detected: {dims['issues']}"


# ==============================================================================
# 1. R1 Unit & Sanitization Matrix
# ==============================================================================


def test_r1_store_logo_defaults_and_sanitize_matrix(isolated_hq_env):
    import mall_database

    assert mall_database.DEFAULT_STORE_INFO["logo_url"] == ""
    assert mall_database._STORE_INFO_MAX_LEN["logo_url"] == 300

    valid_cases = [
        "/static/uploads/products/logo_1700000000_abcdef12.png",
        "/static/uploads/products/logo_1700000000_abcdef12.webp",
        "/static/uploads/products/logo_1700000000_abcdef12.jpg",
        "/static/uploads/products/logo_1700000000_abcdef12.jpeg",
        "  /static/uploads/products/logo_1_0123abcd.PNG  ",
    ]
    for raw in valid_cases:
        assert mall_database.sanitize_store_logo_url(raw) == raw.strip(), f"Expected valid logo_url: {raw!r}"

    invalid_cases = [
        "",
        "   ",
        None,
        123,
        "http://evil.example/logo.png",
        "https://cdn.example/logo.png",
        "//evil.example/logo.png",
        "/static/uploads//logo.png",
        "/static/uploads/../secret.png",
        "/static/uploads/products/..%2fsecret.png",
        "/static/uploads/products\\logo.png",
        "/static/uploads/products/logo.png?v=1",
        "/static/uploads/products/logo.png#frag",
        "javascript:alert(1)",
        "data:image/png;base64,AAAA",
        "/static/uploads/.png",
        "/static/uploads/products/.webp",
        "/static/uploads/products/logo.svg",
        "/static/uploads/products/logo.gif",
        "/static/uploads/products/logo.html",
        "/static/images/logo.png",
        "/static/uploads/products/" + ("a" * 280) + ".png",
        "/static/uploads/products/logo\x00.png",
        "/static/uploads/products/logo name.png",
    ]
    for raw in invalid_cases:
        assert mall_database.sanitize_store_logo_url(raw) == "", f"Expected rejected logo_url: {raw!r}"


def test_r1_store_info_api_logo_validation_preservation_and_explicit_reset(isolated_hq_env):
    import mall_ops

    mall_app = isolated_hq_env["mall_app"]
    upload_dir = isolated_hq_env["upload_dir"]

    with mall_app.app.test_client() as client:
        csrf_tok = _login_client(client, ADMIN_EMAIL, ADMIN_PASS)

        # Upload a valid PNG first
        png_bytes = _make_raster_bytes("PNG", 360, 96)
        up_resp = client.post(
            "/api/admin/store-info/logo",
            data={"logo": (io.BytesIO(png_bytes), "brand.png")},
            content_type="multipart/form-data",
            headers={"X-CSRF-Token": csrf_tok},
        )
        assert up_resp.status_code == 200
        logo_url = up_resp.get_json()["logo_url"]
        logo_file = upload_dir / os.path.basename(logo_url)
        assert logo_file.is_file()

        # Unsafe logo_url values via POST /api/admin/store-info must return 400 and keep existing logo_url
        for bad_val in (
            "https://evil.example/logo.png",
            "javascript:alert(1)",
            "/static/uploads/products/evil.svg",
            "/static/uploads/../evil.png",
            "/static/uploads/.png",
            12345,
        ):
            r_bad = client.post(
                "/api/admin/store-info",
                json={"brand_name": "테스트몰", "logo_url": bad_val},
                headers={"X-CSRF-Token": csrf_tok},
            )
            assert r_bad.status_code == 400, f"Expected 400 for {bad_val!r}, got {r_bad.status_code}"

        # Omitting logo_url from /api/admin/store-info must preserve existing logo_url
        r_save = client.post(
            "/api/admin/store-info",
            json={"brand_name": "보존 테스트 몰", "shipping_fee": 3000},
            headers={"X-CSRF-Token": csrf_tok},
        )
        assert r_save.status_code == 200
        saved_info = r_save.get_json()["store_info"]
        assert saved_info["brand_name"] == "보존 테스트 몰"
        assert saved_info["logo_url"] == logo_url
        assert logo_file.is_file()

        # Explicitly clearing logo_url to "" removes file & records STORE_LOGO_RESET
        r_clear = client.post(
            "/api/admin/store-info",
            json={"logo_url": ""},
            headers={"X-CSRF-Token": csrf_tok},
        )
        assert r_clear.status_code == 200
        assert r_clear.get_json()["store_info"]["logo_url"] == ""
        assert not logo_file.exists()

        logs = mall_ops.list_admin_audit_logs(action="STORE_LOGO_RESET", per_page=10)["logs"]
        assert any((entry.get("detail") or {}).get("previous_logo_url") == logo_url for entry in logs)


# ==============================================================================
# 2. R2 Upload & Reset APIs (Auth/CSRF, Formats, Boundaries, Rejections, HTML)
# ==============================================================================


def test_r2_logo_upload_auth_csrf_and_format_boundaries(isolated_hq_env):
    import mall_ops

    mall_app = isolated_hq_env["mall_app"]
    upload_dir = isolated_hq_env["upload_dir"]

    # 1. Unauthenticated -> 401
    with mall_app.app.test_client() as anon:
        r_unauth_up = anon.post(
            "/api/admin/store-info/logo",
            data={"logo": (io.BytesIO(_make_raster_bytes("PNG", 120, 60)), "logo.png")},
            content_type="multipart/form-data",
        )
        assert r_unauth_up.status_code == 401
        r_unauth_del = anon.delete("/api/admin/store-info/logo")
        assert r_unauth_del.status_code == 401
        r_unauth_rst = anon.post("/api/admin/store-info/logo/reset")
        assert r_unauth_rst.status_code == 401

    # 2. Non-admin member -> 403
    with mall_app.app.test_client() as member_c:
        m_csrf = _create_member_and_login(member_c, "m11_member@test.com")
        r_mem = member_c.post(
            "/api/admin/store-info/logo",
            data={"logo": (io.BytesIO(_make_raster_bytes("PNG", 120, 60)), "logo.png")},
            content_type="multipart/form-data",
            headers={"X-CSRF-Token": m_csrf},
        )
        assert r_mem.status_code == 403

    # 3. Admin missing/invalid CSRF -> 403
    with mall_app.app.test_client() as admin_c:
        csrf_tok = _login_client(admin_c, ADMIN_EMAIL, ADMIN_PASS)
        r_bad_csrf = admin_c.post(
            "/api/admin/store-info/logo",
            data={"logo": (io.BytesIO(_make_raster_bytes("PNG", 120, 60)), "logo.png")},
            content_type="multipart/form-data",
            headers={"X-CSRF-Token": "invalid-csrf-token"},
        )
        assert r_bad_csrf.status_code == 403
        r_bad_csrf_del = admin_c.delete("/api/admin/store-info/logo", headers={"X-CSRF-Token": "bad"})
        assert r_bad_csrf_del.status_code == 403

        # 4. Valid uploads: PNG (360x96), WebP (240x240), JPG min (48x48), JPG max (2000x2000)
        valid_uploads = [
            ("PNG", "logo_a.png", 360, 96, "png"),
            ("WEBP", "logo_b.webp", 240, 240, "webp"),
            ("JPEG", "logo_min.jpg", 48, 48, "jpg"),
            ("JPEG", "logo_max.jpeg", 2000, 2000, "jpeg"),
        ]
        prev_file: Path | None = None
        for fmt, fname, w, h, expected_ext in valid_uploads:
            payload = _make_raster_bytes(fmt, w, h)
            resp = admin_c.post(
                "/api/admin/store-info/logo",
                data={"logo": (io.BytesIO(payload), fname)},
                content_type="multipart/form-data",
                headers={"X-CSRF-Token": csrf_tok},
            )
            assert resp.status_code == 200, resp.get_data(as_text=True)
            data = resp.get_json()
            assert data["status"] == "ok"
            assert data["width"] == w and data["height"] == h
            logo_url = data["logo_url"]
            assert logo_url.startswith("/static/uploads/products/")
            saved_name = os.path.basename(logo_url)
            assert _LOGO_FILENAME_RE.fullmatch(saved_name)
            assert saved_name.endswith(f".{expected_ext}")
            cur_file = upload_dir / saved_name
            assert cur_file.is_file()

            # Old file must be cleaned up on replacement upload
            if prev_file is not None:
                assert not prev_file.exists(), f"Previous logo file was not cleaned up: {prev_file}"
            prev_file = cur_file

            # Uploaded logo must be fetchable with HTTP 200 (close response so Windows releases file handle)
            with admin_c.get(logo_url) as r_fetch:
                assert r_fetch.status_code == 200
                assert r_fetch.data == payload

        # Audit log recorded for STORE_LOGO_UPDATE
        update_logs = mall_ops.list_admin_audit_logs(action="STORE_LOGO_UPDATE", per_page=10)["logs"]
        assert len(update_logs) >= len(valid_uploads)
        latest_detail = update_logs[0].get("detail") or {}
        assert latest_detail.get("width") == 2000
        assert latest_detail.get("height") == 2000
        assert latest_detail.get("format") == "jpeg"


def test_r2_logo_upload_rejections_and_reset_routes(isolated_hq_env):
    import mall_database
    import mall_ops

    mall_app = isolated_hq_env["mall_app"]
    upload_dir = isolated_hq_env["upload_dir"]

    with mall_app.app.test_client() as admin_c:
        csrf_tok = _login_client(client=admin_c, email=ADMIN_EMAIL, password=ADMIN_PASS)

        # Seed valid active logo first so we can verify rejected uploads never overwrite it
        valid_png = _make_raster_bytes("PNG", 360, 96)
        r_ok = admin_c.post(
            "/api/admin/store-info/logo",
            data={"logo": (io.BytesIO(valid_png), "seed.png")},
            content_type="multipart/form-data",
            headers={"X-CSRF-Token": csrf_tok},
        )
        assert r_ok.status_code == 200
        active_logo_url = r_ok.get_json()["logo_url"]
        active_file = upload_dir / os.path.basename(active_logo_url)
        assert active_file.is_file()

        bad_uploads = [
            ("svg_blocked", b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>', "evil.svg"),
            ("html_as_png", b"<html><script>alert(1)</script></html>", "xss.png"),
            ("gif_as_png", b"GIF89a\x01\x00\x01\x00\x80\x00\x00\xff\xff\xff\x00\x00\x00!", "anim.png"),
            ("jpg_as_png", _make_raster_bytes("JPEG", 120, 120), "mismatch.png"),
            ("oversize_2mb", b"\x89PNG\r\n\x1a\n" + (b"0" * (2 * 1024 * 1024 + 1)), "huge.png"),
            ("too_narrow_47x100", _make_raster_bytes("PNG", 47, 100), "narrow.png"),
            ("too_short_100x47", _make_raster_bytes("PNG", 100, 47), "short.png"),
            ("too_wide_2001x100", _make_raster_bytes("PNG", 2001, 100), "wide.png"),
            ("too_tall_100x2001", _make_raster_bytes("PNG", 100, 2001), "tall.png"),
            ("crafted_huge_5000x5000", _make_raster_bytes("PNG", 5000, 5000, mode="1"), "giant.png"),
        ]
        for case_name, raw_bytes, filename in bad_uploads:
            resp = admin_c.post(
                "/api/admin/store-info/logo",
                data={"logo": (io.BytesIO(raw_bytes), filename)},
                content_type="multipart/form-data",
                headers={"X-CSRF-Token": csrf_tok},
            )
            assert resp.status_code == 400, f"[{case_name}] expected 400, got {resp.status_code}: {resp.get_data(as_text=True)}"
            if "47" in case_name or "2001" in case_name or "giant" in case_name:
                msg = (resp.get_json() or {}).get("message", "")
                assert "48" in msg and "2000" in msg, f"[{case_name}] expected explicit dimension error, got: {msg!r}"

        # Missing file -> 400
        r_empty = admin_c.post(
            "/api/admin/store-info/logo",
            data={},
            content_type="multipart/form-data",
            headers={"X-CSRF-Token": csrf_tok},
        )
        assert r_empty.status_code == 400

        # Active logo untouched on disk and DB
        assert mall_database.get_mall_store_info()["logo_url"] == active_logo_url
        assert active_file.is_file()

        # Storefront HTML with active logo reflects logo in header, footer, favicon, og:image
        home_with_logo = admin_c.get("/").get_data(as_text=True)
        soup_logo = BeautifulSoup(home_with_logo, "html.parser")
        icon_el = soup_logo.find("link", rel=lambda v: v and "icon" in v)
        assert icon_el is not None and icon_el.get("href") == active_logo_url
        assert soup_logo.select_one(".ax-brand .ax-brand-logo-img") is not None
        assert soup_logo.select_one(".ax-footer-brand .ax-footer-logo-img") is not None
        og_el = soup_logo.find("meta", attrs={"property": "og:image"})
        assert og_el is not None and active_logo_url in (og_el.get("content") or "")

        # Reset via DELETE /api/admin/store-info/logo
        r_del = admin_c.delete("/api/admin/store-info/logo", headers={"X-CSRF-Token": csrf_tok})
        assert r_del.status_code == 200
        assert r_del.get_json()["logo_url"] == ""
        assert not active_file.exists()

        # Storefront HTML reverted to default G mark & /static/og-default.png & no favicon
        home_reset = admin_c.get("/").get_data(as_text=True)
        soup_rst = BeautifulSoup(home_reset, "html.parser")
        assert soup_rst.find("link", rel=lambda v: v and "icon" in v) is None
        assert soup_rst.select_one(".ax-brand .ax-logo-mark") is not None
        assert soup_rst.select_one(".ax-footer-brand .ax-footer-logo-mark") is not None
        assert soup_rst.select_one(".ax-brand .ax-brand-logo-img") is None
        assert soup_rst.select_one(".ax-footer-brand .ax-footer-logo-img") is None
        og_rst = soup_rst.find("meta", attrs={"property": "og:image"})
        assert og_rst is not None and "/static/og-default.png" in (og_rst.get("content") or "")

        # Re-upload and reset via POST /api/admin/store-info/logo/reset
        r_ok2 = admin_c.post(
            "/api/admin/store-info/logo",
            data={"logo": (io.BytesIO(_make_raster_bytes("WEBP", 240, 240)), "reup.webp")},
            content_type="multipart/form-data",
            headers={"X-CSRF-Token": csrf_tok},
        )
        assert r_ok2.status_code == 200
        second_url = r_ok2.get_json()["logo_url"]
        second_file = upload_dir / os.path.basename(second_url)
        assert second_file.is_file()

        r_post_rst = admin_c.post("/api/admin/store-info/logo/reset", headers={"X-CSRF-Token": csrf_tok})
        assert r_post_rst.status_code == 200
        assert r_post_rst.get_json()["logo_url"] == ""
        assert not second_file.exists()

        reset_logs = mall_ops.list_admin_audit_logs(action="STORE_LOGO_RESET", per_page=10)["logs"]
        prevs = [(entry.get("detail") or {}).get("previous_logo_url") for entry in reset_logs]
        assert active_logo_url in prevs and second_url in prevs


# ==============================================================================
# 3. Tenant A/B & HQ 6001 Isolation
# ==============================================================================


@pytest.fixture()
def isolated_tenant_gateway(tmp_path, monkeypatch):
    """HQ와 두 테넌트(alpha, beta)의 DB·업로드 경로를 완전히 임시 폴더에 격리합니다."""
    if str(ROOT_DIR) not in sys.path:
        sys.path.insert(0, str(ROOT_DIR))

    import app as hq_mall_app
    import database
    import live_commerce_server
    import mall_database
    import mall_security
    import tenant_provisioning
    import tenant_runtime
    from flask import g, has_request_context
    from shopping_mall import app as tenant_mall_app

    obs_db_path = str(tmp_path / "live_commerce.db")
    hq_mall_db_path = str(tmp_path / "hq_shopping_mall.db")
    hq_upload_dir = tmp_path / "uploads" / "__hq__"
    hq_upload_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("MALL_ADMIN_EMAIL", ADMIN_EMAIL)
    monkeypatch.setenv("MALL_ADMIN_PASSWORD", ADMIN_PASS)
    monkeypatch.setenv("OBS_PULL_ENABLED", "0")
    monkeypatch.setenv("MALL_SCHEDULER_ENABLED", "0")

    monkeypatch.setattr(database, "DB_PATH", obs_db_path)
    database.init_db(reset=True, db_path=obs_db_path)
    database.ensure_default_studio_admin()

    monkeypatch.setattr(mall_database, "MALL_DB_PATH", hq_mall_db_path)
    mall_database.init_mall_db(db_path=hq_mall_db_path, create_default_admin=False)
    mall_database.ensure_default_mall_admin()

    def _isolated_upload_dir() -> str:
        slug = ""
        if has_request_context() and getattr(g, "tenant_slug", None):
            slug = str(g.tenant_slug).strip().lower()
        sub = slug or "__hq__"
        d = tmp_path / "uploads" / sub / "products"
        d.mkdir(parents=True, exist_ok=True)
        return str(d)

    # Patch both module aliases (`app` and `shopping_mall.app`) so neither touches workspace static/uploads
    for mod in (hq_mall_app, tenant_mall_app):
        monkeypatch.setattr(mod, "UPLOAD_PRODUCTS_DIR", str(hq_upload_dir))
        monkeypatch.setattr(mod, "_get_upload_products_dir", _isolated_upload_dir)
        monkeypatch.setattr(mod.app, "config", {**mod.app.config, "TESTING": True})

    monkeypatch.setattr(live_commerce_server.app, "config", {**live_commerce_server.app.config, "TESTING": True})
    tenant_runtime._tenant_token_epochs.clear()
    tenant_runtime._tenant_stream_stopped.clear()
    live_commerce_server._cached_tenant_cam_tokens.clear()
    live_commerce_server._cached_tenant_ov_tokens.clear()
    mall_security.rate_limiter._hits.clear()

    def _provision(slug: str) -> dict:
        email = f"{slug}@tenant.test"
        pw = f"{slug.capitalize()}Pass!2026"
        res = database.create_studio_user(
            username=f"owner_{slug}",
            email=email,
            password=pw,
            display_name=f"스토어 {slug}",
            phone="010-7777-8888",
            tenant_slug=slug,
            require_slug=True,
        )
        assert res.get("ok"), res
        uid = res.get("user_id") or (res.get("user") or {}).get("id")
        prov = tenant_provisioning.provision_tenant_for_user(uid, base_dir=str(tmp_path))
        assert prov.get("ok"), prov
        return {"slug": slug, "email": email, "password": pw, "prov": prov}

    return {
        "tmp_path": tmp_path,
        "hq_mall_app": hq_mall_app,
        "gateway_app": live_commerce_server.app,
        "provision": _provision,
    }


def test_tenant_ab_and_hq_logo_isolation(isolated_tenant_gateway):
    alpha = isolated_tenant_gateway["provision"]("alpha")
    beta = isolated_tenant_gateway["provision"]("beta")
    hq_app = isolated_tenant_gateway["hq_mall_app"].app
    gw_app = isolated_tenant_gateway["gateway_app"]
    tmp_path = isolated_tenant_gateway["tmp_path"]

    hq_bytes = _make_raster_bytes("PNG", 200, 80, color=(79, 70, 229, 255))
    alpha_bytes = _make_raster_bytes("PNG", 240, 80, color=(16, 185, 129, 255))
    beta_bytes = _make_raster_bytes("WEBP", 180, 180, color=(239, 68, 68, 255))

    hq_c = hq_app.test_client()
    alpha_c = gw_app.test_client()
    beta_c = gw_app.test_client()
    hq_csrf = _login_client(hq_c, ADMIN_EMAIL, ADMIN_PASS, base_prefix="")
    alpha_csrf = _login_client(alpha_c, alpha["email"], alpha["password"], base_prefix="/alpha/mall")
    beta_csrf = _login_client(beta_c, beta["email"], beta["password"], base_prefix="/beta/mall")

    r_hq = hq_c.post(
        "/api/admin/store-info/logo",
        data={"logo": (io.BytesIO(hq_bytes), "hq.png")},
        content_type="multipart/form-data",
        headers={"X-CSRF-Token": hq_csrf},
    )
    r_alpha = alpha_c.post(
        "/alpha/mall/api/admin/store-info/logo",
        data={"logo": (io.BytesIO(alpha_bytes), "alpha.png")},
        content_type="multipart/form-data",
        headers={"X-CSRF-Token": alpha_csrf},
    )
    r_beta = beta_c.post(
        "/beta/mall/api/admin/store-info/logo",
        data={"logo": (io.BytesIO(beta_bytes), "beta.webp")},
        content_type="multipart/form-data",
        headers={"X-CSRF-Token": beta_csrf},
    )

    assert r_hq.status_code == 200 and r_alpha.status_code == 200 and r_beta.status_code == 200
    hq_data = r_hq.get_json()
    alpha_data = r_alpha.get_json()
    beta_data = r_beta.get_json()

    hq_raw = hq_data["logo_url"]
    alpha_raw = alpha_data["logo_url"]
    beta_raw = beta_data["logo_url"]

    assert hq_data["resolved_logo_url"] == hq_raw
    assert alpha_data["resolved_logo_url"] == f"/alpha/mall{alpha_raw}"
    assert beta_data["resolved_logo_url"] == f"/beta/mall{beta_raw}"
    assert len({hq_raw, alpha_raw, beta_raw}) == 3

    # Distinct files isolated under tmp_path/uploads/{__hq__,alpha,beta}/products
    assert (tmp_path / "uploads" / "__hq__" / "products" / os.path.basename(hq_raw)).is_file()
    assert (tmp_path / "uploads" / "alpha" / "products" / os.path.basename(alpha_raw)).is_file()
    assert (tmp_path / "uploads" / "beta" / "products" / os.path.basename(beta_raw)).is_file()

    # Verify workspace static/uploads/tenants was NEVER created or modified for alpha/beta
    assert not (ROOT_DIR / "static" / "uploads" / "tenants" / "alpha").exists()
    assert not (ROOT_DIR / "static" / "uploads" / "tenants" / "beta").exists()

    # Each storefront renders only its own logo URL and serves it with 200
    hq_html = hq_c.get("/").get_data(as_text=True)
    alpha_html = alpha_c.get("/alpha/mall/").get_data(as_text=True)
    beta_html = beta_c.get("/beta/mall/").get_data(as_text=True)

    assert hq_raw in hq_html and alpha_raw not in hq_html and beta_raw not in hq_html
    assert f"/alpha/mall{alpha_raw}" in alpha_html and hq_raw not in alpha_html and beta_raw not in alpha_html
    assert f"/beta/mall{beta_raw}" in beta_html and hq_raw not in beta_html and alpha_raw not in beta_html

    with alpha_c.get(f"/alpha/mall{alpha_raw}") as r_af:
        assert r_af.status_code == 200 and r_af.data == alpha_bytes
    with beta_c.get(f"/beta/mall{beta_raw}") as r_bf:
        assert r_bf.status_code == 200 and r_bf.data == beta_bytes
    with hq_c.get(hq_raw) as r_hf:
        assert r_hf.status_code == 200 and r_hf.data == hq_bytes

    # Resetting alpha leaves beta and HQ completely untouched
    r_alpha_rst = alpha_c.delete("/alpha/mall/api/admin/store-info/logo", headers={"X-CSRF-Token": alpha_csrf})
    assert r_alpha_rst.status_code == 200
    assert not (tmp_path / "uploads" / "alpha" / "products" / os.path.basename(alpha_raw)).exists()

    alpha_after = alpha_c.get("/alpha/mall/").get_data(as_text=True)
    beta_after = beta_c.get("/beta/mall/").get_data(as_text=True)
    hq_after = hq_c.get("/").get_data(as_text=True)

    assert '<span class="ax-logo-mark">G</span>' in alpha_after
    assert f"/beta/mall{beta_raw}" in beta_after
    assert hq_raw in hq_after
    assert (tmp_path / "uploads" / "beta" / "products" / os.path.basename(beta_raw)).is_file()
    assert (tmp_path / "uploads" / "__hq__" / "products" / os.path.basename(hq_raw)).is_file()


# ==============================================================================
# 4. Static Compliance & Playwright Visual Inspection (1280x800 & 390x844)
# ==============================================================================


def test_r3_r4_static_css_template_and_js_compliance():
    css_path = MALL_DIR / "static" / "css" / "astryx_mall.css"
    base_path = MALL_DIR / "templates" / "base.html"
    admin_path = MALL_DIR / "templates" / "admin.html"
    admin_js_path = MALL_DIR / "static" / "js" / "mall_admin.js"

    css_text = css_path.read_text(encoding="utf-8")
    base_text = base_path.read_text(encoding="utf-8")
    admin_text = admin_path.read_text(encoding="utf-8")
    admin_js_text = admin_js_path.read_text(encoding="utf-8")

    # 1. CSS braces balanced
    assert css_text.count("{") == css_text.count("}"), "Unbalanced braces in astryx_mall.css"

    # 2. All new logo/admin CSS selectors must appear before body.ax-promo-page and .ax-is-hidden
    promo_idx = css_text.index("body.ax-promo-page")
    hidden_idx = css_text.index(".ax-is-hidden")
    assert promo_idx < hidden_idx

    required_selectors = [
        ".ax-brand-logo-img",
        ".ax-footer-logo-img",
        ".ax-footer-logo-mark",
        ".ax-admin-logo-grid",
        ".ax-admin-logo-preview-box",
        ".ax-admin-logo-spec-card",
    ]
    positions = []
    for sel in required_selectors:
        idx = css_text.find(sel)
        assert idx != -1, f"Missing CSS selector {sel} in astryx_mall.css"
        assert idx < promo_idx, f"CSS selector {sel} must appear before body.ax-promo-page"
        assert idx < hidden_idx, f"CSS selector {sel} must appear before .ax-is-hidden"
        positions.append(idx)

    # Check zero !important and zero overflow-y: auto/scroll across the added logo CSS section
    section_slice = css_text[min(positions) : promo_idx]
    assert "!important" not in section_slice
    assert not re.search(r"overflow-y\s*:\s*(?:auto|scroll)", section_slice, re.IGNORECASE)

    # 3. Template rules: no <style>, no Jinja inside tags/attrs/scripts in new logo regions
    for tmpl_name, tmpl_text in (("base.html", base_text), ("admin.html", admin_text)):
        assert "<style" not in tmpl_text.lower(), f"<style> found in {tmpl_name}"

    assert "astryx_mall.css?v=20261223m1" in base_text
    assert "mall_admin.js?v=20261223m1" in admin_text

    # Verify admin logo section markers & zero inline onclick/Jinja-in-tag-attributes
    sec_start = admin_text.index('id="adminStoreLogoSection"')
    form_start = admin_text.index('id="adminStoreInfoForm"')
    assert sec_start < form_start, "adminStoreLogoSection must precede adminStoreInfoForm"
    logo_section = admin_text[sec_start:form_start]
    for elem_id in (
        "asLogoPreviewBox",
        "asLogoPreviewImg",
        "asLogoPreviewFallback",
        "asLogoStatusText",
        "asLogoFileInput",
        "btnUploadStoreLogo",
        "btnResetStoreLogo",
    ):
        assert elem_id in logo_section, f"Missing {elem_id} in adminStoreLogoSection"
    assert not re.search(r"\bon(?:click|change|input|submit)=", logo_section, re.IGNORECASE)
    # Tag attribute list must not contain {% ... %}
    for tag_m in re.finditer(r"<[a-zA-Z][^>]*>", logo_section):
        assert "{%" not in tag_m.group(0), f"Jinja block found inside HTML tag: {tag_m.group(0)}"

    # 4. mall_admin.js uses dataset parser & removeAttribute('src')
    assert "mallParseDataset" in admin_js_text
    assert "removeAttribute('src')" in admin_js_text or 'removeAttribute("src")' in admin_js_text
    assert "/api/admin/store-info/logo" in admin_js_text


def test_r5_playwright_admin_and_storefront_logo_lifecycle(tmp_path):
    """Playwright E2E: 관리자 로고 업로드 -> 헤더/푸터/파비콘/OG 즉시 반영 -> 홈 확인 -> 새로고침 유지 -> 초기화."""
    import mall_database

    db_file = tmp_path / "m11_pw.db"
    backup_dir = tmp_path / "pw_backups"
    upload_dir = tmp_path / "pw_uploads_products"
    upload_dir.mkdir(parents=True, exist_ok=True)
    port = _find_free_port()
    base_url = f"http://127.0.0.1:{port}"

    env = os.environ.copy()
    env["MALL_DB_PATH"] = str(db_file)
    env["MALL_BACKUP_DIR"] = str(backup_dir)
    env["MALL_PRODUCT_UPLOAD_DIR"] = str(upload_dir)
    env["OBS_PULL_ENABLED"] = "0"
    env["MALL_MODE"] = "cloud"
    env["MALL_SCHEDULER_ENABLED"] = "0"
    env["MALL_ADMIN_EMAIL"] = ADMIN_EMAIL
    env["MALL_ADMIN_PASSWORD"] = ADMIN_PASS

    mall_database.set_db_path(str(db_file), init=True)
    mall_database.ensure_default_mall_admin()

    png_file = tmp_path / "brand_logo_360x96.png"
    png_file.write_bytes(_make_raster_bytes("PNG", 360, 96, color=(79, 70, 229, 255)))

    server_code = (
        f"import sys; sys.path.insert(0, r'{MALL_DIR}'); "
        f"import app; app.app.run(host='127.0.0.1', port={port}, debug=False, use_reloader=False, threaded=True)"
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", server_code],
        env=env,
        cwd=str(MALL_DIR),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    try:
        _wait_server(f"{base_url}/")
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                ctx = browser.new_context(viewport={"width": 1280, "height": 800})
                page = ctx.new_page()
                console_errs: list[str] = []
                page_errs: list[str] = []
                bad_resps: list[tuple[int, str]] = []

                page.on("console", lambda m: console_errs.append(m.text) if m.type == "error" else None)
                page.on("pageerror", lambda e: page_errs.append(str(e)))
                page.on(
                    "response",
                    lambda r: bad_resps.append((r.status, r.url))
                    if r.url.startswith(base_url) and r.status >= 400
                    else None,
                )

                # 1. Login & open Store Settings tab (NEVER use wait_until="networkidle" due to SSE)
                page.goto(f"{base_url}/auth/login?next=/admin", wait_until="domcontentloaded")
                page.wait_for_selector("#loginEmail")
                page.fill("#loginEmail", ADMIN_EMAIL)
                page.fill("#loginPassword", ADMIN_PASS)
                page.click("button[type='submit']")
                page.wait_for_url("**/admin*")
                page.wait_for_selector("#adminTabStore")

                page.click("#adminTabStore")
                page.wait_for_selector("#adminPanelStore:not(.ax-is-hidden)")
                page.wait_for_selector("#adminStoreLogoSection")

                section_text = page.locator("#adminStoreLogoSection").inner_text()
                assert "0. 쇼핑몰 브랜드 로고 설정" in section_text
                for expected_copy in ("PNG · WebP · JPG", "360×96px", "240×240px", "48×48px", "2000×2000px", "2MB"):
                    assert expected_copy in section_text, f"Missing spec copy: {expected_copy}"

                assert page.locator("#btnResetStoreLogo").is_disabled()
                assert page.locator("#asLogoPreviewImg.ax-is-hidden").count() == 1
                assert page.locator("#asLogoPreviewImg").get_attribute("src") is None
                assert page.locator("#asLogoPreviewFallback:not(.ax-is-hidden)").is_visible()

                # Layout check on Desktop (1280x800) & Mobile (390x844) before upload
                _assert_no_overflow_or_main_vscroll(page, "admin-store-desktop-initial")
                page.set_viewport_size({"width": 390, "height": 844})
                page.wait_for_timeout(150)
                _assert_no_overflow_or_main_vscroll(page, "admin-store-mobile-initial")
                page.set_viewport_size({"width": 1280, "height": 800})
                page.wait_for_timeout(150)

                # 2. Upload PNG via #asLogoFileInput & verify live preview/header/footer/favicon
                with page.expect_response(
                    lambda r: r.url.endswith("/api/admin/store-info/logo") and r.request.method == "POST"
                ) as upload_resp_info:
                    page.set_input_files("#asLogoFileInput", str(png_file))
                assert upload_resp_info.value.status == 200
                upload_json = upload_resp_info.value.json()
                uploaded_url = upload_json["resolved_logo_url"]
                assert uploaded_url.startswith("/static/uploads/products/logo_")

                page.wait_for_selector("#asLogoPreviewImg:not(.ax-is-hidden)")
                assert not page.locator("#btnResetStoreLogo").is_disabled()
                assert page.locator("#asLogoPreviewFallback.ax-is-hidden").count() == 1

                live_dom = page.evaluate(
                    """() => {
                        const prev = document.getElementById('asLogoPreviewImg');
                        const hdr = document.querySelector('.ax-brand .ax-brand-logo-img');
                        const ftrImg = document.querySelector('.ax-footer-brand .ax-footer-logo-img');
                        const ftrStrong = document.querySelector('.ax-footer-brand strong');
                        const ftrSub = document.querySelector('.ax-footer-brand .ax-footer-brand-sub');
                        const icon = document.querySelector('head link[rel="icon"]');
                        const og = document.querySelector('head meta[property="og:image"]');
                        return {
                            prevSrc: prev ? prev.getAttribute('src') : null,
                            prevOk: Boolean(prev && prev.complete && prev.naturalWidth > 0),
                            hdrSrc: hdr ? hdr.getAttribute('src') : null,
                            hdrOk: Boolean(hdr && hdr.complete && hdr.naturalWidth > 0),
                            ftrSrc: ftrImg ? ftrImg.getAttribute('src') : null,
                            ftrStrongText: ftrStrong ? ftrStrong.textContent.trim() : '',
                            ftrSubText: ftrSub ? ftrSub.textContent.trim() : '',
                            iconHref: icon ? icon.getAttribute('href') : null,
                            ogContent: og ? og.getAttribute('content') : null,
                        };
                    }"""
                )
                assert live_dom["prevSrc"] == uploaded_url
                assert live_dom["hdrSrc"] == uploaded_url
                assert live_dom["ftrSrc"] == uploaded_url
                assert live_dom["ftrStrongText"] != ""
                assert "공식 온라인 스토어" in live_dom["ftrSubText"]
                assert live_dom["iconHref"] == uploaded_url
                assert uploaded_url in (live_dom["ogContent"] or "")

                # 3. Visit storefront home / at 1280x800 and 390x844
                page.goto(f"{base_url}/", wait_until="domcontentloaded")
                page.wait_for_selector(".ax-brand .ax-brand-logo-img")
                home_dom = page.evaluate(
                    """() => {
                        const hdr = document.querySelector('.ax-brand .ax-brand-logo-img');
                        const ftr = document.querySelector('.ax-footer-brand .ax-footer-logo-img');
                        const ftrStrong = document.querySelector('.ax-footer-brand strong');
                        const ftrSub = document.querySelector('.ax-footer-brand .ax-footer-brand-sub');
                        const icon = document.querySelector('head link[rel="icon"]');
                        const og = document.querySelector('head meta[property="og:image"]');
                        return {
                            hdrSrc: hdr ? hdr.getAttribute('src') : null,
                            hdrLoaded: Boolean(hdr && hdr.complete && hdr.naturalWidth > 0),
                            ftrSrc: ftr ? ftr.getAttribute('src') : null,
                            ftrLoaded: Boolean(ftr && ftr.complete && ftr.naturalWidth > 0),
                            ftrStrong: ftrStrong ? ftrStrong.textContent.trim() : '',
                            ftrSub: ftrSub ? ftrSub.textContent.trim() : '',
                            iconHref: icon ? icon.getAttribute('href') : null,
                            ogContent: og ? og.getAttribute('content') : null,
                        };
                    }"""
                )
                assert home_dom["hdrSrc"] == uploaded_url and home_dom["hdrLoaded"]
                assert home_dom["ftrSrc"] == uploaded_url and home_dom["ftrLoaded"]
                assert home_dom["ftrStrong"] != ""
                assert "공식 온라인 스토어" in home_dom["ftrSub"]
                assert home_dom["iconHref"] == uploaded_url
                assert uploaded_url in (home_dom["ogContent"] or "")
                _assert_no_overflow_or_main_vscroll(page, "storefront-logo-desktop-1280")

                page.set_viewport_size({"width": 390, "height": 844})
                page.wait_for_timeout(150)
                assert page.locator(".ax-brand .ax-brand-logo-img").is_visible()
                assert page.locator(".ax-footer-brand .ax-footer-logo-img").is_visible()
                _assert_no_overflow_or_main_vscroll(page, "storefront-logo-mobile-390")

                # 4. Return to /admin, verify reload persistence, then reset via #btnResetStoreLogo
                page.set_viewport_size({"width": 1280, "height": 800})
                page.goto(f"{base_url}/admin", wait_until="domcontentloaded")
                page.wait_for_selector("#adminTabStore")
                page.click("#adminTabStore")
                page.wait_for_selector("#adminPanelStore:not(.ax-is-hidden)")
                page.wait_for_selector("#asLogoPreviewImg:not(.ax-is-hidden)")
                assert page.locator("#asLogoPreviewImg").get_attribute("src") == uploaded_url
                assert not page.locator("#btnResetStoreLogo").is_disabled()

                with page.expect_response(
                    lambda r: "/api/admin/store-info/logo" in r.url and r.request.method in ("DELETE", "POST")
                ) as reset_resp_info:
                    page.click("#btnResetStoreLogo")
                assert reset_resp_info.value.status == 200

                page.wait_for_selector("#asLogoPreviewFallback:not(.ax-is-hidden)")
                assert page.locator("#btnResetStoreLogo").is_disabled()
                assert page.locator("#asLogoPreviewImg.ax-is-hidden").count() == 1
                assert page.locator("#asLogoPreviewImg").get_attribute("src") is None
                assert page.locator(".ax-brand .ax-brand-logo-img").count() == 0
                assert page.locator(".ax-brand .ax-logo-mark").inner_text().strip() == "G"
                assert "골라방" in page.locator(".ax-brand").inner_text()
                assert page.locator(".ax-footer-brand .ax-footer-logo-img").count() == 0
                assert page.locator(".ax-footer-brand .ax-footer-logo-mark").inner_text().strip() == "G"
                assert page.locator(".ax-footer-brand strong").inner_text().strip() != ""
                assert "공식 온라인 스토어" in page.locator(".ax-footer-brand .ax-footer-brand-sub").inner_text()
                assert page.locator('head link[rel="icon"]').count() == 0

                # Reload /admin to verify reset persistence
                page.reload(wait_until="domcontentloaded")
                page.wait_for_selector("#adminTabStore")
                page.click("#adminTabStore")
                page.wait_for_selector("#adminPanelStore:not(.ax-is-hidden)")
                assert page.locator("#btnResetStoreLogo").is_disabled()
                assert page.locator("#asLogoPreviewFallback:not(.ax-is-hidden)").is_visible()

                # Re-visit / to confirm reverted storefront state
                page.goto(f"{base_url}/", wait_until="domcontentloaded")
                page.wait_for_selector(".ax-brand .ax-logo-mark")
                assert page.locator(".ax-brand .ax-brand-logo-img").count() == 0
                assert page.locator(".ax-footer-brand .ax-footer-logo-img").count() == 0
                assert page.locator(".ax-footer-brand .ax-footer-logo-mark").inner_text().strip() == "G"
                assert page.locator('head link[rel="icon"]').count() == 0
                og_after = page.locator('head meta[property="og:image"]').get_attribute("content") or ""
                assert "/static/og-default.png" in og_after

                assert console_errs == [], f"Console errors: {console_errs}"
                assert page_errs == [], f"Page errors: {page_errs}"
                assert bad_resps == [], f"Same-origin HTTP >= 400 responses: {bad_resps}"
            finally:
                browser.close()
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()
