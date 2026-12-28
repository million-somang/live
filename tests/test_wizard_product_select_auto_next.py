# -*- coding: utf-8 -*-
"""
방송 준비 마법사 ③ 핀 상품 드롭다운(#wizardProductSelect) 선택 시
자동 핀 고정 + '다음 ▶' 활성화 + 중복 요청 방지 + 다음 단계 진행 회귀 테스트
"""

import os
import subprocess

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
ASSIST_JS_PATH = os.path.join(ROOT_DIR, "static", "js", "studio_assist.js")


def test_wizard_product_select_auto_pins_dedupes_and_enables_next():
    js_script = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

const assistJs = fs.readFileSync(process.env.ASSIST_JS_PATH, 'utf8');

function makeClassList() {
    const set = new Set();
    return {
        add: (...cs) => cs.forEach((c) => c && set.add(c)),
        remove: (...cs) => cs.forEach((c) => set.delete(c)),
        toggle: (c, force) => {
            if (force === undefined) {
                if (set.has(c)) { set.delete(c); return false; }
                set.add(c); return true;
            }
            if (force) set.add(c); else set.delete(c);
            return Boolean(force);
        },
        contains: (c) => set.has(c)
    };
}

function makeEl(id) {
    const listeners = {};
    return {
        id,
        value: '',
        innerText: '',
        innerHTML: '',
        text: '',
        disabled: false,
        style: {},
        dataset: {},
        attrs: {},
        options: [],
        children: [],
        classList: makeClassList(),
        appendChild(child) {
            this.children.push(child);
            if (this.id === 'wizardProductSelect' || this.id === 'productSelect') {
                this.options.push(child);
            }
        },
        addEventListener(evt, fn) {
            (listeners[evt] = listeners[evt] || []).push(fn);
        },
        dispatchEvent(evt) {
            (listeners[evt] || []).forEach((fn) => fn({ type: evt, target: this }));
        },
        setAttribute(k, v) { this.attrs[k] = String(v); },
        getAttribute(k) { return this.attrs[k] ?? null; },
        focus() {}
    };
}

(async () => {
    const dom = new Map();
    [
        'broadcastPrepWizardModal', 'prepWizardSummaryBadge', 'wizardStepBadge_ready',
        'wizardStepTab_1', 'wizardStepTab_2', 'wizardStepTab_3', 'wizardStepTab_4', 'wizardStepTab_5',
        'wizardStepPanel_1', 'wizardStepPanel_2', 'wizardStepPanel_3', 'wizardStepPanel_4', 'wizardStepPanel_5',
        'btnWizardPrev', 'btnWizardNext', 'btnWizardStartBroadcast', 'btnWizardPinProduct',
        'wizardStepStatus_camera', 'wizardStepStatus_mic', 'wizardStepStatus_pinned_product', 'wizardStepStatus_payment_account',
        'wizardCameraSourceText', 'wizardMicVuTrack', 'wizardMicDbText', 'wizardPinnedProductText',
        'wizardRehearsalStatusText', 'wizardProductSelect', 'productSelect'
    ].forEach((id) => dom.set(id, makeEl(id)));

    let pinned = false;
    let pinCalls = 0;
    const pinBodies = [];
    const docListeners = {};
    const activeIntervals = new Set();

    const getPf = () => ({
        status: 'ok',
        all_ready: pinned,
        ready_count: pinned ? 3 : 2,
        total_count: 4,
        checks: [
            { id: 'camera', ok: true },
            { id: 'mic', ok: true },
            { id: 'pinned_product', ok: pinned, value: pinned ? '1' : '', label: pinned ? '1번: test' : '' },
            { id: 'payment_account', ok: false }
        ]
    });

    const sandbox = {
        console, Date, Math, Number, String, Boolean, Array, Object, Map, Set, Promise, Error, URLSearchParams,
        BroadcastChannel: class FakeBC { postMessage() {} addEventListener() {} },
        showToast() {},
        setInterval(fn, ms) { const id = globalThis.setInterval(fn, ms); activeIntervals.add(id); return id; },
        clearInterval(id) { activeIntervals.delete(id); globalThis.clearInterval(id); },
        setTimeout: globalThis.setTimeout,
        clearTimeout: globalThis.clearTimeout,
        fetch: async (url, opts) => {
            const u = String(url);
            if (u.startsWith('/api/products')) {
                return {
                    ok: true,
                    json: async () => ({
                        status: 'ok',
                        products: [{ num: 1, db_id: 1, name: 'test', price: 90000, total_stock: 15 }]
                    })
                };
            }
            if (u.startsWith('/api/overlay/pin-product')) {
                pinCalls += 1;
                pinBodies.push(JSON.parse(opts.body));
                await new Promise((r) => globalThis.setTimeout(r, 30));
                pinned = true;
                return { ok: true, json: async () => ({ status: 'ok' }) };
            }
            return { ok: true, json: async () => getPf() };
        },
        document: {
            createElement: (t) => makeEl(t),
            getElementById: (id) => dom.get(id) || null,
            querySelector: () => null,
            querySelectorAll: () => [],
            addEventListener(evt, fn) { (docListeners[evt] = docListeners[evt] || []).push(fn); }
        }
    };
    sandbox.window = sandbox;

    vm.runInNewContext(assistJs, sandbox);
    (docListeners.DOMContentLoaded || []).forEach((fn) => fn());
    await sandbox.StudioAssist.openPrepWizard({ initialStep: 3 });

    // 1) 빈 선택값: 다음 버튼 비활성화 & nextWizardStep() false
    const wizSel = dom.get('wizardProductSelect');
    const btnNext = dom.get('btnWizardNext');
    assert.strictEqual(sandbox.StudioAssist.getWizardState().currentStep, 3);
    assert.strictEqual(wizSel.value, '');
    assert.strictEqual(btnNext.disabled, true, 'btnWizardNext must be disabled when no product selected');
    assert.strictEqual(sandbox.StudioAssist.nextWizardStep(), false, 'nextWizardStep must fail when empty');

    // 2) 상품 "1" 선택 change -> 즉시 다음 버튼 활성화 + 자동 핀 고정 (중복 클릭/next 호출 시에도 1회 요청)
    wizSel.value = '1';
    wizSel.dispatchEvent('change');
    assert.strictEqual(btnNext.disabled, false, 'btnWizardNext must enable immediately on product select');

    const pPinBtn = sandbox.StudioAssist.pinWizardProduct();
    const pNext = sandbox.StudioAssist.nextWizardStep();
    const [_, advanced] = await Promise.all([pPinBtn, pNext]);
    assert.strictEqual(pinCalls, 1, `expected deduplicated single pin request, got ${pinCalls}`);
    assert.strictEqual(pinBodies[0].product_num, '1');
    assert.strictEqual(dom.get('wizardStepTab_3').classList.contains('is-ok'), true, 'step 3 must be ok after pin');
    assert.strictEqual(advanced, true, 'nextWizardStep must advance after auto-pin completes');
    assert.strictEqual(sandbox.StudioAssist.getWizardState().currentStep, 4, 'must move to step 4');

    // 3) change 이벤트 없이 바로 nextWizardStep() 호출 시에도 자동 핀 고정 후 4단계로 이동
    pinned = false;
    pinCalls = 0;
    await sandbox.StudioAssist.evaluatePreflightChecks();
    sandbox.StudioAssist.goToWizardStep(3);
    wizSel.value = '1';
    const movedDirect = await sandbox.StudioAssist.nextWizardStep();
    assert.strictEqual(pinCalls, 1, 'direct nextWizardStep must auto-pin once');
    assert.strictEqual(movedDirect, true);
    assert.strictEqual(sandbox.StudioAssist.getWizardState().currentStep, 4);

    // Cleanup timers
    activeIntervals.forEach((id) => globalThis.clearInterval(id));
    console.log('OK');
})().catch((err) => {
    console.error(err);
    process.exit(1);
});
"""
    env = dict(os.environ)
    env["ASSIST_JS_PATH"] = ASSIST_JS_PATH
    proc = subprocess.run(
        ["node", "-e", js_script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=15,
    )
    assert proc.returncode == 0, f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    assert "OK" in proc.stdout
