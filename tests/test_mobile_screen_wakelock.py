# -*- coding: utf-8 -*-
"""모바일 호스트/카메라 화면 꺼짐 방지(Screen Wake Lock + 숨김 비디오 폴백) 검증."""

import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading

import pytest
from playwright.sync_api import sync_playwright
from werkzeug.serving import make_server

logging.getLogger("werkzeug").setLevel(logging.ERROR)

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


WAKELOCK_JS_PATH = os.path.join(ROOT_DIR, "static", "js", "mobile_screen_wakelock.js")
MOBILE_TEMPLATES = [
    os.path.join(ROOT_DIR, "templates", "host_mobile.html"),
    os.path.join(ROOT_DIR, "templates", "mobile_cam.html"),
    os.path.join(ROOT_DIR, "templates", "remote_cam.html"),
]


def _setup_isolated_dbs(monkeypatch, prefix: str):
    tmp_dir = tempfile.mkdtemp(prefix=prefix)
    obs_db_path = os.path.join(tmp_dir, "live_commerce.db")
    mall_db_path = os.path.join(tmp_dir, "shopping_mall.db")

    monkeypatch.setattr(database, "DB_PATH", obs_db_path)
    database.init_db(reset=True, db_path=obs_db_path)
    database.ensure_default_studio_admin()

    admin_res = database.create_studio_user_by_admin(
        username="wl_admin",
        email="wl_admin@example.com",
        password="AdminPassword123!",
        display_name="웨이크락관리자",
        role="ADMIN",
        status="APPROVED",
    )
    assert admin_res.get("ok"), admin_res

    monkeypatch.setattr(mall_database, "MALL_DB_PATH", mall_db_path)
    mall_database.init_mall_db(db_path=mall_db_path, create_default_admin=True)
    monkeypatch.setattr(tenant_provisioning, "PROJECT_ROOT", tmp_dir)

    tenant_runtime._tenant_token_epochs.clear()
    tenant_runtime._tenant_stream_stopped.clear()
    tenant_runtime._tenant_runtime_states.clear()
    live_commerce_server._cached_tenant_cam_tokens.clear()
    live_commerce_server._cached_tenant_ov_tokens.clear()
    security_core.rate_limiter._hits.clear()

    live_commerce_server.app.config["TESTING"] = True
    return tmp_dir


@pytest.fixture
def live_server_url(monkeypatch):
    tmp_dir = _setup_isolated_dbs(monkeypatch, "mobile_wl_e2e_")
    server = make_server("127.0.0.1", 0, live_commerce_server.app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    try:
        yield base_url
    finally:
        server.shutdown()
        server.server_close()
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _attach_error_collectors(page):
    page_errors = []
    console_errors = []

    page.on("pageerror", lambda err: page_errors.append(str(err)))

    def on_console(msg):
        if msg.type == "error":
            text = msg.text or ""
            if "127.0.0.1:5000" in text or "ERR_CONNECTION_REFUSED" in text:
                return
            console_errors.append(text)

    page.on("console", on_console)
    return page_errors, console_errors


def _login_studio(page, base_url: str):
    security_core.rate_limiter._hits.clear()
    page.goto(f"{base_url}/auth/login", wait_until="domcontentloaded")
    page.fill('input[name="login_id"], #login_id', "wl_admin")
    page.fill('input[name="password"], #password', "AdminPassword123!")
    with page.expect_navigation(wait_until="domcontentloaded"):
        page.click('button[type="submit"]')


def test_wakelock_static_asset_and_template_refs():
    assert os.path.isfile(WAKELOCK_JS_PATH), "mobile_screen_wakelock.js 파일이 존재해야 합니다."

    node_bin = shutil.which("node")
    if node_bin:
        proc = subprocess.run([node_bin, "--check", WAKELOCK_JS_PATH], capture_output=True, text=True)
        assert proc.returncode == 0, f"JS 문법 오류: {proc.stderr or proc.stdout}"

    live_commerce_server.app.config["TESTING"] = True
    with live_commerce_server.app.test_client() as client:
        resp = client.get("/static/js/mobile_screen_wakelock.js")
        assert resp.status_code == 200
        assert b"MobileScreenWakeLock" in resp.data
        assert b"navigator.wakeLock.request" in resp.data
        assert b"mobileKeepAwakeVideo" in resp.data

    for tpl_path in MOBILE_TEMPLATES:
        with open(tpl_path, "r", encoding="utf-8") as fp:
            html = fp.read()
        assert "/static/js/mobile_screen_wakelock.js" in html, f"{tpl_path}에 스크립트 참조 누락"
        assert "MobileScreenWakeLock" in html, f"{tpl_path}에 MobileScreenWakeLock 호출 누락"


def test_host_mobile_native_wakelock_acquire_and_reacquire(live_server_url):
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 390, "height": 844})
        context.add_init_script(
            """
            (() => {
                const state = {
                    requestCount: 0,
                    sentinels: [],
                    releaseActive() {
                        const last = this.sentinels[this.sentinels.length - 1];
                        if (last && !last.released) {
                            last._triggerRelease();
                        }
                    }
                };
                window.__mockWakeLockState = state;
                Object.defineProperty(navigator, 'wakeLock', {
                    configurable: true,
                    value: {
                        request: async (type) => {
                            if (type !== 'screen') throw new Error('unsupported type');
                            state.requestCount += 1;
                            const listeners = [];
                            const sentinel = {
                                type: 'screen',
                                released: false,
                                addEventListener(evt, cb) {
                                    if (evt === 'release' && typeof cb === 'function') listeners.push(cb);
                                },
                                removeEventListener(evt, cb) {
                                    const idx = listeners.indexOf(cb);
                                    if (idx >= 0) listeners.splice(idx, 1);
                                },
                                async release() {
                                    if (sentinel.released) return;
                                    sentinel.released = true;
                                    listeners.slice().forEach(cb => cb());
                                },
                                _triggerRelease() {
                                    if (sentinel.released) return;
                                    sentinel.released = true;
                                    listeners.slice().forEach(cb => cb());
                                }
                            };
                            state.sentinels.push(sentinel);
                            return sentinel;
                        }
                    }
                });
            })();
            """
        )
        page = context.new_page()
        page_errors, console_errors = _attach_error_collectors(page)
        try:
            _login_studio(page, live_server_url)
            page.goto(f"{live_server_url}/host/mobile", wait_until="domcontentloaded")
            page.wait_for_function(
                "() => window.MobileScreenWakeLock && window.MobileScreenWakeLock.getStatus().wakeLockActive === true",
                timeout=5000,
            )

            before = page.evaluate(
                """() => ({
                    count: window.__mockWakeLockState.requestCount,
                    status: window.MobileScreenWakeLock.getStatus(),
                    scrollHeight: document.documentElement.scrollHeight,
                    innerHeight: window.innerHeight,
                    scrollWidth: document.documentElement.scrollWidth,
                    innerWidth: window.innerWidth,
                })"""
            )
            assert before["count"] >= 1
            assert before["status"]["wakeLockActive"] is True
            assert before["scrollHeight"] <= before["innerHeight"]
            assert before["scrollWidth"] <= before["innerWidth"]

            page.evaluate("() => window.__mockWakeLockState.releaseActive()")
            page.wait_for_timeout(800)

            after_release = page.evaluate(
                """() => ({
                    count: window.__mockWakeLockState.requestCount,
                    status: window.MobileScreenWakeLock.getStatus(),
                })"""
            )
            assert after_release["count"] > before["count"], "sentinel release 후 자동 재획득되어야 합니다."
            assert after_release["status"]["wakeLockActive"] is True

            # visibilitychange 복귀 시 재획득 확인
            prev_count = after_release["count"]
            page.evaluate(
                """() => {
                    window.__mockWakeLockState.releaseActive();
                    document.dispatchEvent(new Event('visibilitychange'));
                }"""
            )
            page.wait_for_timeout(600)
            after_vis = page.evaluate(
                """() => ({
                    count: window.__mockWakeLockState.requestCount,
                    status: window.MobileScreenWakeLock.getStatus(),
                })"""
            )
            assert after_vis["count"] > prev_count
            assert after_vis["status"]["wakeLockActive"] is True
            assert page_errors == [], f"pageerror 발생: {page_errors}"
            assert console_errors == [], f"console.error 발생: {console_errors}"
        finally:
            browser.close()


def test_host_mobile_fallback_video_when_wakelock_rejected(live_server_url):
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 390, "height": 844})
        context.add_init_script(
            """
            (() => {
                Object.defineProperty(navigator, 'wakeLock', {
                    configurable: true,
                    value: {
                        request: async () => {
                            const err = new Error('Wake Lock blocked');
                            err.name = 'NotAllowedError';
                            throw err;
                        }
                    }
                });
            })();
            """
        )
        page = context.new_page()
        page_errors, console_errors = _attach_error_collectors(page)
        try:
            _login_studio(page, live_server_url)
            page.goto(f"{live_server_url}/host/mobile", wait_until="domcontentloaded")
            page.wait_for_timeout(300)
            page.mouse.click(195, 422)
            page.wait_for_function(
                "() => !!document.getElementById('mobileKeepAwakeVideo')",
                timeout=5000,
            )

            info = page.evaluate(
                """() => {
                    const vid = document.getElementById('mobileKeepAwakeVideo');
                    const vSec = document.getElementById('mobileHostVideoSection');
                    const st = window.MobileScreenWakeLock.getStatus();
                    return {
                        exists: !!vid,
                        inBody: !!(vid && vid.parentElement === document.body),
                        insideVideoSection: !!(vSec && vid && vSec.contains(vid)),
                        playsInline: !!(vid && vid.hasAttribute('playsinline')),
                        muted: !!(vid && vid.muted),
                        loop: !!(vid && vid.loop),
                        hasSrcObject: !!(vid && vid.srcObject),
                        position: vid ? getComputedStyle(vid).position : '',
                        opacity: vid ? parseFloat(getComputedStyle(vid).opacity) : -1,
                        status: st,
                        scrollHeight: document.documentElement.scrollHeight,
                        innerHeight: window.innerHeight,
                        scrollWidth: document.documentElement.scrollWidth,
                        innerWidth: window.innerWidth,
                    };
                }"""
            )
            assert info["exists"] is True
            assert info["inBody"] is True
            assert info["insideVideoSection"] is False
            assert info["playsInline"] is True
            assert info["muted"] is True
            assert info["loop"] is True
            assert info["position"] == "fixed"
            assert info["opacity"] > 0
            assert info["scrollHeight"] <= info["innerHeight"]
            assert info["scrollWidth"] <= info["innerWidth"]
            assert info["status"]["wakeLockActive"] is False
            assert page_errors == [], f"pageerror 발생: {page_errors}"
            assert console_errors == [], f"console.error 발생: {console_errors}"
        finally:
            browser.close()
