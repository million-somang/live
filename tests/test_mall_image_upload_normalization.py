# -*- coding: utf-8 -*-
"""
쇼핑몰 이미지 업로드 스마트 자동 보정·검증 회귀 테스트:
- 확장자 불일치: WebP-in-JPG / PNG-in-JPG → 실제 정규 확장자(.webp/.png) 저장 & 정상 서빙
- 스마트폰 MPO 포맷(.jpg) → 표준 JPEG 자동 변환 저장
- EXIF Orientation=6 세로 촬영 사진 → 정방향 자동 회전 보정
- 출력 용량 초과 대용량 JPG → 한도 이하 자동 리사이즈/압축 저장
- 위장 비이미지(HTML/스크립트 .jpg) → HTTP 400 차단
- 브랜드 로고(/api/admin/store-info/logo) 및 포토리뷰(/api/reviews/upload-image) 동일 적용
"""

import io
import os
import shutil
import sys
import tempfile

import pytest
from PIL import Image

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
MALL_DIR = os.path.join(ROOT_DIR, "shopping_mall")
if MALL_DIR not in sys.path:
    sys.path.insert(0, MALL_DIR)
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

import shopping_mall.app as mall_app
import mall_common
import mall_database


@pytest.fixture
def mall_client(monkeypatch):
    tmp_dir = tempfile.mkdtemp(prefix="mall_img_norm_")
    mall_db = os.path.join(tmp_dir, "shopping_mall.db")
    prod_dir = os.path.join(tmp_dir, "products")
    rev_dir = os.path.join(tmp_dir, "reviews")
    os.makedirs(prod_dir, exist_ok=True)
    os.makedirs(rev_dir, exist_ok=True)

    monkeypatch.setattr(mall_database, "MALL_DB_PATH", mall_db)
    mall_database.init_mall_db(db_path=mall_db, create_default_admin=True)
    monkeypatch.setattr(mall_app, "UPLOAD_PRODUCTS_DIR", prod_dir)
    monkeypatch.setenv("MALL_PRODUCT_UPLOAD_DIR", prod_dir)
    monkeypatch.setenv("MALL_REVIEW_UPLOAD_DIR", rev_dir)

    u_res = mall_database.create_mall_user(
        email="img_admin@example.com",
        password="AdminPassword123!",
        name="이미지테스트관리자",
        phone="010-1234-5678",
    )
    assert u_res.get("ok"), u_res
    admin_id = u_res["user"]["id"]
    conn = mall_database.get_connection()
    try:
        conn.execute("UPDATE mall_users SET role = 'ADMIN' WHERE id = ?", (admin_id,))
        conn.commit()
    finally:
        conn.close()
    admin_user = mall_database.get_mall_user_by_id(admin_id)
    assert admin_user is not None

    mall_app.app.config["TESTING"] = True
    client = mall_app.app.test_client()
    with client.session_transaction() as sess:
        sess["mall_user_id"] = admin_user["id"]
        sess["mall_role"] = "ADMIN"
        sess["_csrf_token"] = "test-mall-csrf"

    try:
        yield client, prod_dir, rev_dir
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _headers(client=None):
    if client is not None:
        with client.session_transaction() as sess:
            tok = sess.get("_csrf_token") or "test-mall-csrf"
            sess["_csrf_token"] = tok
            return {"X-CSRF-Token": tok}
    return {"X-CSRF-Token": "test-mall-csrf"}


def _make_image_bytes(fmt: str, size=(120, 80), color=(40, 120, 210), exif=None, quality=92) -> bytes:
    im = Image.new("RGB", size, color)
    buf = io.BytesIO()
    save_kw = {"format": fmt}
    if fmt in ("JPEG", "WEBP"):
        save_kw["quality"] = quality
    if exif is not None:
        save_kw["exif"] = exif
    im.save(buf, **save_kw)
    return buf.getvalue()


def _make_noisy_jpeg(size=(900, 900), quality=98) -> bytes:
    raw_px = os.urandom(size[0] * size[1] * 3)
    im = Image.frombytes("RGB", size, raw_px)
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=quality)
    return buf.getvalue()


def test_webp_and_png_disguised_as_jpg_auto_saved_with_real_ext(mall_client):
    client, _prod_dir, _rev_dir = mall_client

    webp_bytes = _make_image_bytes("WEBP", size=(160, 120), color=(15, 180, 120))
    r_webp = client.post(
        "/api/admin/upload/image",
        data={"image": (io.BytesIO(webp_bytes), "coupang_item.jpg")},
        content_type="multipart/form-data",
        headers=_headers(client),
    )
    assert r_webp.status_code == 200, r_webp.get_data(as_text=True)
    webp_url = r_webp.get_json()["url"]
    assert webp_url.endswith(".webp"), webp_url
    r_get_webp = client.get(webp_url)
    assert r_get_webp.status_code == 200
    assert r_get_webp.data[:4] == b"RIFF" and r_get_webp.data[8:12] == b"WEBP"

    png_bytes = _make_image_bytes("PNG", size=(140, 100), color=(220, 80, 90))
    r_png = client.post(
        "/api/admin/upload/image",
        data={"image": (io.BytesIO(png_bytes), "naver_item.jpg")},
        content_type="multipart/form-data",
        headers=_headers(client),
    )
    assert r_png.status_code == 200, r_png.get_data(as_text=True)
    png_url = r_png.get_json()["url"]
    assert png_url.endswith(".png"), png_url
    r_get_png = client.get(png_url)
    assert r_get_png.status_code == 200
    assert r_get_png.data.startswith(b"\x89PNG\r\n\x1a\n")


def test_smartphone_mpo_jpg_normalized_to_standard_jpeg(monkeypatch):
    jpg_bytes = _make_image_bytes("JPEG", size=(200, 150), color=(90, 90, 200))
    orig_open = Image.open

    def fake_open(fp, *args, **kwargs):
        im = orig_open(fp, *args, **kwargs)
        im.format = "MPO"
        return im

    monkeypatch.setattr(Image, "open", fake_open)
    ok, norm_bytes, final_ext, err = mall_common.normalize_and_validate_uploaded_image(
        jpg_bytes, "jpg", max_input_bytes=25 * 1024 * 1024, max_output_bytes=10 * 1024 * 1024
    )
    assert ok is True, err
    assert final_ext == "jpg"
    assert norm_bytes.startswith(b"\xff\xd8\xff")
    monkeypatch.undo()
    with Image.open(io.BytesIO(norm_bytes)) as check_im:
        assert check_im.format == "JPEG"
        assert check_im.size == (200, 150)


def test_exif_orientation_auto_rotated_and_oversized_jpg_compressed(mall_client, monkeypatch):
    client, prod_dir, _rev_dir = mall_client

    # 1) EXIF Orientation=6 (가로 120x60 → 세로 60x120)
    exif = Image.Exif()
    exif[274] = 6
    rot_bytes = _make_image_bytes("JPEG", size=(120, 60), exif=exif.tobytes())
    r_rot = client.post(
        "/api/admin/upload/image",
        data={"image": (io.BytesIO(rot_bytes), "galaxy_portrait.jpg")},
        content_type="multipart/form-data",
        headers=_headers(client),
    )
    assert r_rot.status_code == 200, r_rot.get_data(as_text=True)
    rot_url = r_rot.get_json()["url"]
    assert rot_url.endswith(".jpg")
    rot_path = os.path.join(prod_dir, os.path.basename(rot_url))
    with Image.open(rot_path) as im:
        assert im.size == (60, 120)

    # 2) 출력 용량 한도 초과 대용량 JPG 자동 압축
    noisy_jpg = _make_noisy_jpeg(size=(500, 500), quality=98)
    assert len(noisy_jpg) > 80 * 1024
    monkeypatch.setattr(mall_app, "_MAX_PRODUCT_IMAGE_BYTES", 80 * 1024)
    r_big = client.post(
        "/api/admin/upload/image",
        data={"image": (io.BytesIO(noisy_jpg), "huge_photo.jpg")},
        content_type="multipart/form-data",
        headers=_headers(client),
    )
    assert r_big.status_code == 200, r_big.get_data(as_text=True)
    big_url = r_big.get_json()["url"]
    big_path = os.path.join(prod_dir, os.path.basename(big_url))
    assert os.path.getsize(big_path) <= 80 * 1024
    with Image.open(big_path) as im:
        assert im.format == "JPEG"


def test_fake_html_disguised_as_jpg_rejected_400(mall_client):
    client, _prod_dir, _rev_dir = mall_client
    fake_bytes = b"<html><script>alert('xss')</script></html>"
    r = client.post(
        "/api/admin/upload/image",
        data={"image": (io.BytesIO(fake_bytes), "malicious.jpg")},
        content_type="multipart/form-data",
        headers=_headers(),
    )
    assert r.status_code == 400
    assert r.get_json()["status"] == "error"


def test_store_logo_and_review_image_normalization(mall_client):
    client, _prod_dir, _rev_dir = mall_client

    # 브랜드 로고: WebP 데이터를 logo.jpg로 업로드
    webp_logo = _make_image_bytes("WEBP", size=(200, 100), color=(60, 70, 220))
    r_logo = client.post(
        "/api/admin/store-info/logo",
        data={"logo": (io.BytesIO(webp_logo), "logo.jpg")},
        content_type="multipart/form-data",
        headers=_headers(client),
    )
    assert r_logo.status_code == 200, r_logo.get_data(as_text=True)
    assert r_logo.get_json()["logo_url"].endswith(".webp")

    # 포토리뷰: PNG 데이터를 review.jpg로 업로드
    png_rev = _make_image_bytes("PNG", size=(150, 150), color=(250, 160, 40))
    r_rev = client.post(
        "/api/reviews/upload-image",
        data={"image": (io.BytesIO(png_rev), "review.jpg")},
        content_type="multipart/form-data",
        headers=_headers(client),
    )
    assert r_rev.status_code == 200, r_rev.get_data(as_text=True)
    assert r_rev.get_json()["url"].endswith(".png")
