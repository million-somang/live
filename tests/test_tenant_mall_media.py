# -*- coding: utf-8 -*-
"""
테넌트 쇼핑몰 상품/상세/배너 이미지 경로 해석 및 서빙 회귀 테스트
- /<slug>/mall/api/admin/upload/image 업로드 후 /<slug>/mall/admin, /<slug>/mall, /<slug>/mall/product/<num>에서
  src="/<slug>/mall/static/uploads/products/..."로 렌더링되고 HTTP 200으로 실제 PNG 바이트가 서빙되는지 검증
- 상세 본문 HTML 내부 <img src="/static/uploads/products/..."> 치환 및
  /static/uploads/tenants/... 이중 프리픽스 미발생 검증
"""

import io
import os
import shutil
import struct
import sys
import tempfile
import zlib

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
import tenant_provisioning
import tenant_runtime


def _make_png_bytes(width=8, height=8, rgba=(79, 70, 229, 255)):
    def chunk(ctype, data):
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", zlib.crc32(ctype + data) & 0xFFFFFFFF)

    raw_rows = b"".join(b"\x00" + bytes(rgba) * width for _ in range(height))
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw_rows)) + chunk(b"IEND", b"")


@pytest.fixture
def isolated_media_env(monkeypatch):
    tmp_dir = tempfile.mkdtemp(prefix="tenant_mall_media_")
    obs_db = os.path.join(tmp_dir, "live_commerce.db")
    mall_db = os.path.join(tmp_dir, "shopping_mall.db")
    monkeypatch.setattr(database, "DB_PATH", obs_db)
    database.init_db(reset=True, db_path=obs_db)
    database.ensure_default_studio_admin()
    monkeypatch.setattr(mall_database, "MALL_DB_PATH", mall_db)
    mall_database.init_mall_db(db_path=mall_db, create_default_admin=True)
    monkeypatch.setattr(tenant_provisioning, "PROJECT_ROOT", tmp_dir)

    res = database.create_studio_user(
        username="media_owner",
        email="media_owner@example.com",
        password="SellerPassword123!",
        display_name="미디어 테스트",
        phone="010-1111-2222",
        tenant_slug="media1",
        require_slug=True,
    )
    assert res.get("ok"), res
    prov = tenant_provisioning.provision_tenant_for_user(res["user_id"], base_dir=tmp_dir)
    assert prov.get("ok"), prov

    tenant_runtime._tenant_token_epochs.clear()
    tenant_runtime._tenant_stream_stopped.clear()
    tenant_runtime._tenant_runtime_states.clear()
    security_core.rate_limiter._hits.clear()
    live_commerce_server.app.config["TESTING"] = True

    created_upload_dir = os.path.join(ROOT_DIR, "static", "uploads", "tenants", "media1")
    try:
        yield res["user_id"], tmp_dir
    finally:
        shutil.rmtree(created_upload_dir, ignore_errors=True)
        shutil.rmtree(tmp_dir, ignore_errors=True)


def test_tenant_mall_product_and_detail_images_resolve_and_serve_200(isolated_media_env):
    user_id, _ = isolated_media_env
    client = live_commerce_server.app.test_client()
    csrf = "test-csrf-media1"
    with client.session_transaction() as sess:
        sess["studio_user_id"] = user_id
        sess["studio_role"] = "BROADCASTER"
        sess["studio_username"] = "media_owner"
        sess["studio_tenant_slug"] = "media1"
        sess["_csrf_token"] = csrf

    # 1) 관리자 페이지 진입으로 자동 로그인 세션 형성 & 실제 mall CSRF 토큰 추출
    rv_admin_init = client.get("/media1/mall/admin")
    assert rv_admin_init.status_code == 200
    import re
    html_init = rv_admin_init.get_data(as_text=True)
    m = (
        re.search(r'name="csrf-token"\s+content="([^"]+)"', html_init)
        or re.search(r'name="csrf_token"\s+value="([^"]+)"', html_init)
        or re.search(r'data-csrf-token="([^"]+)"', html_init)
    )
    assert m, "mall admin CSRF token not found in HTML"
    mall_csrf = m.group(1)

    # 2) 이미지 업로드
    png_bytes = _make_png_bytes()
    rv_up = client.post(
        "/media1/mall/api/admin/upload/image",
        data={"image": (io.BytesIO(png_bytes), "sample.png")},
        content_type="multipart/form-data",
        headers={"X-CSRF-Token": mall_csrf},
    )
    assert rv_up.status_code == 200, rv_up.get_data(as_text=True)
    raw_img_url = rv_up.get_json()["url"]
    assert raw_img_url.startswith("/static/uploads/products/prod_")
    expected_url = f"/media1/mall{raw_img_url}"

    # 3) 상품 등록 (대표 이미지 + 상세 이미지 + 상세 본문 HTML 내부 이미지)
    rv_add = client.post(
        "/media1/mall/api/admin/products/add",
        json={
            "name": "미디어 테스트 상품",
            "category": "outer",
            "price": 90000,
            "live_price": 80000,
            "image_url": raw_img_url,
            "detail_images": [raw_img_url],
            "detail_content": f'<p><img src="{raw_img_url}" alt="상세컷"></p>',
            "options": [{"color": "블랙", "size": "FREE", "stock": 5}],
        },
        headers={"X-CSRF-Token": mall_csrf},
    )
    assert rv_add.status_code == 200, rv_add.get_data(as_text=True)
    prod_num = rv_add.get_json()["product"]["num"]

    # 4) SSR HTML 3곳 모두 /media1/mall/static/uploads/products/... 로 렌더링되는지 검증
    html_admin = client.get("/media1/mall/admin").get_data(as_text=True)
    assert f'src="{expected_url}"' in html_admin

    html_index = client.get("/media1/mall").get_data(as_text=True)
    assert f'src="{expected_url}"' in html_index

    html_detail = client.get(f"/media1/mall/product/{prod_num}").get_data(as_text=True)
    assert html_detail.count(f'src="{expected_url}"') >= 3  # 대표 + 상세스택 + 본문HTML

    # 5) 실제 이미지 HTTP 200 & PNG 시그니처 서빙 확인
    rv_img = client.get(expected_url)
    assert rv_img.status_code == 200
    assert rv_img.data.startswith(b"\x89PNG\r\n\x1a\n")


def test_resolve_mall_static_url_no_double_prefix_for_tenants():
    import shopping_mall.app as mall_app
    with mall_app.app.test_request_context("/guest1/mall"):
        from flask import g
        g.mall_base_url = "/guest1/mall"
        assert mall_app._resolve_mall_static_url("/static/uploads/products/a.png") == "/guest1/mall/static/uploads/products/a.png"
        assert mall_app._resolve_mall_static_url("/guest1/mall/static/uploads/products/a.png") == "/guest1/mall/static/uploads/products/a.png"
        assert mall_app._resolve_mall_static_url("/static/uploads/tenants/guest1/products/a.png") == "/static/uploads/tenants/guest1/products/a.png"
        assert mall_app._rewrite_detail_html_media_urls('<p><img src="/static/uploads/products/x.png"><img src="/static/uploads/tenants/guest1/products/y.png"></p>') == (
            '<p><img src="/guest1/mall/static/uploads/products/x.png"><img src="/static/uploads/tenants/guest1/products/y.png"></p>'
        )


def test_mall_safe_image_url_js_prefixes_tenant_base_url():
    import json
    import subprocess
    js_path = os.path.join(ROOT_DIR, "shopping_mall", "static", "js", "mall_common.js")
    script = f"""
const fs = require('fs');
const vm = require('vm');
const code = fs.readFileSync({json.dumps(js_path)}, 'utf8');
function runCase(mallBase) {{
    const ctx = {{
        console,
        document: {{ addEventListener: () => {{}}, getElementById: () => null, querySelector: () => null, querySelectorAll: () => [] }},
        localStorage: {{ getItem: () => null, setItem: () => {{}}, removeItem: () => {{}} }},
        sessionStorage: {{ getItem: () => null, setItem: () => {{}}, removeItem: () => {{}} }},
        location: {{ pathname: mallBase || '/', search: '', origin: 'http://localhost:5000' }},
        __MALL_BASE_URL__: mallBase,
        __mallUrl: (p) => (mallBase && !p.startsWith('/static/') ? mallBase + p : p),
    }};
    ctx.window = ctx;
    ctx.globalThis = ctx;
    vm.runInNewContext(code, ctx);
    return {{
        prod: ctx.mallSafeImageUrl('/static/uploads/products/prod_1.png'),
        prefixed: ctx.mallSafeImageUrl('/guest1/mall/static/uploads/products/prod_1.png'),
        tenantPath: ctx.mallSafeImageUrl('/static/uploads/tenants/guest1/products/prod_1.png'),
    }};
}}
console.log(JSON.stringify({{ tenant: runCase('/guest1/mall'), root: runCase('') }}));
"""
    out = subprocess.check_output(["node", "-e", script], text=True).strip()
    data = json.loads(out)
    assert data["tenant"]["prod"] == "/guest1/mall/static/uploads/products/prod_1.png"
    assert data["tenant"]["prefixed"] == "/guest1/mall/static/uploads/products/prod_1.png"
    assert data["tenant"]["tenantPath"] == "/static/uploads/tenants/guest1/products/prod_1.png"
    assert data["root"]["prod"] == "/static/uploads/products/prod_1.png"
