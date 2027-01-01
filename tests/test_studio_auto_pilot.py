# -*- coding: utf-8 -*-
"""
하드웨어 기반 초보자 풀 오토파일럿(StudioAutoPilot) 검증:
1. Node VM 단위 테스트:
   - iOS / 스냅드래곤 + 고성능 PC -> h264 + hd720 + 1080p 6000k + sharpen ON
   - MediaTek / 저사양 안드로이드 + 무GPU PC -> vp8 + ultra_low_latency + 720p 3200k + sharpen OFF
   - 데스크톱/미확인 카메라 -> vp8 + hd720 (기존 E2E/웹캠 호환)
   - 실시간 자가 보정: c2.mtk H.264 저FPS -> VP8 즉시 전환 + 블랙리스트,
     4틱 저FPS/고지연 -> hd720 -> fps30_540p -> ultra_low_latency 순차 하향,
     PC 렌더 부하 -> 선명도 자동 OFF, 20틱(30초) 연속 쾌적 -> 1단계 복구 & 18초 쿨다운
2. webrtc_motion_helper.js v12: detectMobileHardwareInfo() & 텔레메트리 하드웨어 필드
3. 서버 /api/camera/sender-telemetry 하드웨어 필드 저장/조회 검증
4. Playwright E2E (격리 DB, port=0):
   - OBS 스튜디오 기본 ⚡ 완전 자동 ON (수동 드롭다운 disabled)
   - 🔧 고급 수동 전환 클릭 시 즉시 잠금 해제
   - 🔄 다시 자동 최적화 클릭 시 재적용 & 잠금 복귀
   - 데스크톱 OBS 뷰포트(1280×653, 1440×740, 1536×740) 오버플로우 0px
   - host_prompter.html webrtc_motion_helper.js?v=1 유지
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
MALL_DIR = ROOT / "shopping_mall"
if str(MALL_DIR) not in sys.path:
    sys.path.insert(0, str(MALL_DIR))

import database
import live_commerce_server as lcs
import mall_database
import security_core
import tenant_provisioning
import tenant_runtime


def test_auto_pilot_initial_plans_and_runtime_self_healing_via_node():
    js_path = str(ROOT / "static/js/studio_auto_pilot.js")
    script = r"""
const fs = require('fs');
const vm = require('vm');
const code = fs.readFileSync(process.argv[1], 'utf8');
const sandbox = { window: {}, console, Date, Math, Array, Object, Number, String, Boolean };
vm.runInNewContext(code, sandbox);
const ap = sandbox.window.StudioAutoPilot;
if (!ap) throw new Error('missing StudioAutoPilot');

const highPc = { cores: 8, deviceMemory: 16, webglHardware: true, h264Supported: true, webCodecsApiAvailable: true };
const lowPc = { cores: 2, deviceMemory: 4, webglHardware: false, h264Supported: false, webCodecsApiAvailable: false };

const planIos = ap.buildInitialAutoPlan(highPc, { device_os: 'ios', device_cores: 6, gpu_renderer: 'Apple GPU' }, { downlink: 25, effectiveType: '4g' });
const planSnap = ap.buildInitialAutoPlan(highPc, { device_os: 'android', device_cores: 8, device_memory: 8, gpu_renderer: 'Adreno (TM) 740' }, { downlink: 15, effectiveType: '4g' });
const planMtk = ap.buildInitialAutoPlan(lowPc, { device_os: 'android', device_cores: 8, device_memory: 6, gpu_renderer: 'Mali-G57', encoder_impl: 'c2.mtk.avc.encoder' }, { downlink: 10, effectiveType: '4g' });
const planDesk = ap.buildInitialAutoPlan(highPc, null, null);
const planSlowNet = ap.buildInitialAutoPlan(highPc, { device_os: 'ios' }, { downlink: 1.5, effectiveType: '3g' });

// Runtime 1: c2.mtk H.264 fault -> instant VP8 + blacklist
const st1 = ap.createRuntimeState(planSnap);
const aCodec = ap.evaluateRuntimeStep(st1, { rx: { fps: 12, decodeTimeMs: 80 }, tx: { send_fps: 11, encoder_impl: 'c2.mtk.avc.encoder' }, sharpenEnabled: true }, 10000);
// Cooldown guard inside 18s
const aCooldown = ap.evaluateRuntimeStep(st1, { rx: { fps: 10 }, tx: { send_fps: 10 }, sharpenEnabled: true }, 15000);

// Runtime 2: sustained low FPS -> step down hd720 -> fps30_540p -> ultra_low_latency
const st2 = ap.createRuntimeState(planDesk);
let aDown1 = null;
for (let i = 0; i < 4; i++) aDown1 = ap.evaluateRuntimeStep(st2, { rx: { fps: 15, totalEstLatencyMs: 360 }, tx: {}, sharpenEnabled: true }, 1000 + i * 1500);
let aDown2 = null;
for (let i = 0; i < 4; i++) aDown2 = ap.evaluateRuntimeStep(st2, { rx: { fps: 14, totalEstLatencyMs: 350 }, tx: {}, sharpenEnabled: true }, 30000 + i * 1500);

// Runtime 3: PC render lag -> disable sharpen
const st3 = ap.createRuntimeState(planDesk);
let aSharpen = null;
for (let i = 0; i < 4; i++) aSharpen = ap.evaluateRuntimeStep(st3, { rx: { fps: 28, renderedFps: 12, totalEstLatencyMs: 90 }, tx: {}, sharpenEnabled: true }, 1000 + i * 1500);

// Runtime 4: 20 healthy ticks (~30s) -> 1-step auto recovery from fps30_540p -> hd720
const st4 = ap.createRuntimeState(planDesk);
st4.currentProfile = 'fps30_540p';
st4.lastActionTs = 0;
let aUp = null;
for (let i = 0; i < 20; i++) {
  aUp = ap.evaluateRuntimeStep(st4, { rx: { fps: 29, renderedFps: 29, totalEstLatencyMs: 110, packetLossPct: 0 }, tx: { encode_time_ms: 10, quality_limitation_reason: 'none' }, sharpenEnabled: true }, 50000 + i * 1500);
}

console.log(JSON.stringify({ planIos, planSnap, planMtk, planDesk, planSlowNet, aCodec, h264Blacklisted: st1.h264Blacklisted, aCooldown, aDown1, aDown2, aSharpen, aUp, histLen: st4.history.length }));
"""
    proc = subprocess.run(["node", "-e", script, js_path], capture_output=True, text=True, timeout=15)
    assert proc.returncode == 0, proc.stderr or proc.stdout
    res = json.loads(proc.stdout.strip())

    assert res["planIos"]["webrtcCodec"] == "h264"
    assert res["planIos"]["cameraProfile"] == "hd720"
    assert res["planIos"]["rtmpQuality"] == "1080p"
    assert res["planIos"]["rtmpBitrateKbps"] == 6000
    assert res["planIos"]["sharpenEnabled"] is True

    assert res["planSnap"]["webrtcCodec"] == "h264"
    assert res["planSnap"]["mobileTier"] == "snapdragon_high"

    assert res["planMtk"]["webrtcCodec"] == "vp8"
    assert res["planMtk"]["cameraProfile"] == "ultra_low_latency"
    assert res["planMtk"]["rtmpQuality"] == "720p"
    assert res["planMtk"]["rtmpBitrateKbps"] == 3200
    assert res["planMtk"]["rtmpFps"] == 24
    assert res["planMtk"]["sharpenEnabled"] is False

    assert res["planDesk"]["webrtcCodec"] == "vp8"
    assert res["planDesk"]["cameraProfile"] == "hd720"
    assert res["planSlowNet"]["cameraProfile"] == "fps30_540p"

    assert res["aCodec"]["type"] == "switch_codec" and res["aCodec"]["codec"] == "vp8"
    assert res["h264Blacklisted"] is True
    assert res["aCooldown"] is None
    assert res["aDown1"]["profile"] == "fps30_540p"
    assert res["aDown2"]["profile"] == "ultra_low_latency"
    assert res["aSharpen"]["type"] == "disable_sharpen"
    assert res["aUp"]["type"] == "switch_profile" and res["aUp"]["profile"] == "hd720"
    assert res["histLen"] == 1


def test_webrtc_helper_v12_detect_mobile_hw():
    js_path = str(ROOT / "static/js/webrtc_motion_helper.js")
    script = r"""
const fs = require('fs');
const vm = require('vm');
const code = fs.readFileSync(process.argv[1], 'utf8');
const sandbox = {
  window: {},
  navigator: {
    userAgent: 'Mozilla/5.0 (Linux; Android 14; SM-S928N) AppleWebKit/537.36 Chrome/126.0 Mobile Safari/537.36',
    hardwareConcurrency: 8,
    deviceMemory: 8
  },
  document: {
    createElement() {
      return {
        getContext() {
          return {
            UNMASKED_RENDERER_WEBGL: 0x9246,
            RENDERER: 0x1F01,
            getExtension(name) {
              if (name === 'WEBGL_debug_renderer_info') return { UNMASKED_RENDERER_WEBGL: 0x9246 };
              return { loseContext() {} };
            },
            getParameter() { return 'Adreno (TM) 750'; }
          };
        }
      };
    }
  },
  console, Date, Math, Promise, Array, Object, Number, String, Boolean, Set, RegExp
};
sandbox.global = sandbox;
vm.runInNewContext(code, sandbox);
const h = sandbox.window.LiveBridgeWebRtcHelper;
const hw = h.detectMobileHardwareInfo();
console.log(JSON.stringify({ version: h.version, hw }));
"""
    proc = subprocess.run(["node", "-e", script, js_path], capture_output=True, text=True, timeout=15)
    assert proc.returncode == 0, proc.stderr or proc.stdout
    res = json.loads(proc.stdout.strip())
    assert res["version"] == "v12"
    assert res["hw"]["device_os"] == "android"
    assert res["hw"]["device_cores"] == 8
    assert res["hw"]["device_tier"] == "snapdragon_high"
    assert "Adreno" in res["hw"]["gpu_renderer"]


def _extract_csrf(html: str) -> str:
    m = re.search(r'name=["\']csrf[_-]token["\'][^>]*?(?:value|content)=["\']([^"\']+)["\']', html, re.I)
    if not m:
        m = re.search(r'(?:value|content)=["\']([^"\']+)["\'][^>]*?name=["\']csrf[_-]token["\']', html, re.I)
    return m.group(1) if m else ""


@pytest.fixture
def isolated_env(monkeypatch):
    tmp_dir = tempfile.mkdtemp(prefix="auto_pilot_")
    obs_db = os.path.join(tmp_dir, "live_commerce.db")
    mall_db = os.path.join(tmp_dir, "shopping_mall.db")
    monkeypatch.setattr(database, "DB_PATH", obs_db)
    database.init_db(reset=True, db_path=obs_db)
    database.ensure_default_studio_admin()
    database.create_studio_user_by_admin(
        username="ap_admin",
        email="ap_admin@example.com",
        password="AdminPassword123!",
        display_name="오토파일럿검증",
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
    lcs.app.config["TESTING"] = True
    try:
        yield lcs.app
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def test_server_sender_telemetry_persists_hw_fields(isolated_env):
    client = isolated_env.test_client()
    lp = client.get("/auth/login")
    csrf = _extract_csrf(lp.get_data(as_text=True))
    client.post("/auth/login", data={"login_id": "ap_admin", "password": "AdminPassword123!", "csrf_token": csrf}, headers={"X-CSRF-Token": csrf})
    st_csrf = _extract_csrf(client.get("/live-studio").get_data(as_text=True)) or csrf

    rv = client.post(
        "/api/camera/sender-telemetry?cam=1",
        headers={"X-CSRF-Token": st_csrf},
        json={
            "cam": 1,
            "client_page": "host_mobile",
            "helper_version": "v12",
            "device_os": "android",
            "device_cores": 8,
            "device_memory": 12.0,
            "gpu_renderer": "Adreno (TM) 750",
            "device_tier": "snapdragon_high",
            "webrtc_peers": 1,
            "transport": "P2P",
        },
    )
    assert rv.status_code == 200
    tel = rv.get_json()["telemetry"]
    assert tel["device_os"] == "android"
    assert tel["device_cores"] == 8
    assert tel["device_memory"] == 12.0
    assert tel["gpu_renderer"] == "Adreno (TM) 750"
    assert tel["device_tier"] == "snapdragon_high"


def test_obs_auto_pilot_default_on_manual_toggle_and_zero_overflow(isolated_env):
    pw = pytest.importorskip("playwright.sync_api")
    from werkzeug.serving import make_server

    pr_html = (ROOT / "templates/host_prompter.html").read_text(encoding="utf-8")
    assert "webrtc_motion_helper.js?v=1" in pr_html
    assert "webrtc_motion_helper.js?v=12" not in pr_html

    server = make_server("127.0.0.1", 0, isolated_env, threaded=True)
    port = server.server_port
    th = threading.Thread(target=server.serve_forever, daemon=True)
    th.start()
    try:
        with pw.sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                page = browser.new_page(viewport={"width": 1280, "height": 653})
                page.goto(f"http://127.0.0.1:{port}/auth/login", wait_until="domcontentloaded")
                page.fill('input[name="login_id"], #login_id', "ap_admin")
                page.fill('input[name="password"], #password', "AdminPassword123!")
                with page.expect_navigation(wait_until="domcontentloaded"):
                    page.click('button[type="submit"]')

                page.goto(f"http://127.0.0.1:{port}/live-studio", wait_until="domcontentloaded")
                page.wait_for_selector("#rxStripAutoPilotPill", timeout=10000)
                page.wait_for_timeout(400)

                # 기본값: 완전 자동 ON + 기술 드롭다운 잠금
                st_init = page.evaluate("() => window.__getStudioAutoPilotState()")
                assert st_init["enabled"] is True
                assert "자동" in page.locator("#rxStripAutoPilotPill").inner_text()
                assert page.evaluate("() => document.getElementById('studioWebRtcCodecSelect').disabled") is True

                # 0px 오버플로우 검증
                for vw, vh in [(1280, 653), (1440, 740), (1536, 740)]:
                    page.set_viewport_size({"width": vw, "height": vh})
                    page.wait_for_timeout(150)
                    ov = page.evaluate(
                        "() => ({ x: Math.max(0, document.documentElement.scrollWidth - window.innerWidth), "
                        "y: Math.max(0, document.documentElement.scrollHeight - window.innerHeight) })"
                    )
                    assert ov["x"] == 0 and ov["y"] == 0, f"{vw}x{vh} overflow={ov}"

                # 고급 수동 전환 -> 잠금 해제
                page.evaluate("() => window.toggleStudioAutoPilotMode()")
                page.wait_for_timeout(150)
                assert page.evaluate("() => window.__getStudioAutoPilotState().enabled") is False
                assert page.evaluate("() => document.getElementById('studioWebRtcCodecSelect').disabled") is False
                assert "수동" in page.locator("#rxStripAutoPilotPill").inner_text()

                # 다시 자동 최적화 -> 잠금 복귀
                page.evaluate("() => window.reoptimizeStudioAutoPilot()")
                page.wait_for_timeout(200)
                assert page.evaluate("() => window.__getStudioAutoPilotState().enabled") is True
                assert page.evaluate("() => document.getElementById('studioWebRtcCodecSelect').disabled") is True
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()
