/**
 * Live Bridge Mobile Camera Pro Controls
 * Shared collapsible compact drawer for:
 *  - AE Lock (exposureMode: 'manual' <-> 'continuous')
 *  - Exposure Compensation slider (brightness) + 0 reset
 *  - AF Lock (focusMode: 'manual' <-> 'continuous') + Macro ('상품 접사') / Portrait Auto ('인물 자동')
 *  - Focus Distance slider (when supported by device)
 *  - Rear Optical Lens Switcher (wide / main / telephoto when multiple rear lenses exist)
 *
 * Gracefully hides unsupported controls per MediaStreamTrack.getCapabilities()
 * so iOS Safari / older Android WebViews never throw or break camera startup.
 */
(function (global) {
    'use strict';

    const STYLE_ID = 'mobileCamProControlsStyle';

    function injectStyles() {
        if (typeof document === 'undefined' || document.getElementById(STYLE_ID)) return;
        const style = document.createElement('style');
        style.id = STYLE_ID;
        style.textContent = [
            '.mc-pro-drawer {',
            '  position: absolute;',
            '  left: 8px;',
            '  right: 8px;',
            '  bottom: 58px;',
            '  z-index: 45;',
            '  background: rgba(15, 23, 42, 0.88);',
            '  border: 1px solid rgba(148, 163, 184, 0.35);',
            '  border-radius: 14px;',
            '  padding: 10px 12px;',
            '  color: #f8fafc;',
            '  font-size: 12px;',
            '  line-height: 1.35;',
            '  backdrop-filter: blur(12px);',
            '  -webkit-backdrop-filter: blur(12px);',
            '  box-shadow: 0 10px 28px rgba(0, 0, 0, 0.45);',
            '  display: none;',
            '  max-width: 440px;',
            '  margin: 0 auto;',
            '  box-sizing: border-box;',
            '}',
            '.mc-pro-drawer.is-open { display: block; }',
            '.mc-pro-head {',
            '  display: flex;',
            '  align-items: center;',
            '  justify-content: space-between;',
            '  margin-bottom: 8px;',
            '  gap: 8px;',
            '}',
            '.mc-pro-title { font-weight: 700; font-size: 12px; color: #e2e8f0; }',
            '.mc-pro-close {',
            '  background: rgba(255, 255, 255, 0.1);',
            '  border: 1px solid rgba(255, 255, 255, 0.2);',
            '  color: #f8fafc;',
            '  border-radius: 999px;',
            '  padding: 2px 9px;',
            '  font-size: 11px;',
            '  cursor: pointer;',
            '}',
            '.mc-pro-row {',
            '  display: flex;',
            '  flex-wrap: wrap;',
            '  align-items: center;',
            '  gap: 6px;',
            '  margin-bottom: 7px;',
            '}',
            '.mc-pro-row:last-child { margin-bottom: 0; }',
            '.mc-pro-chip {',
            '  background: rgba(30, 41, 59, 0.9);',
            '  border: 1px solid rgba(148, 163, 184, 0.35);',
            '  color: #e2e8f0;',
            '  border-radius: 999px;',
            '  padding: 5px 10px;',
            '  font-size: 11px;',
            '  font-weight: 600;',
            '  cursor: pointer;',
            '  white-space: nowrap;',
            '  touch-action: manipulation;',
            '}',
            '.mc-pro-chip.is-active {',
            '  background: rgba(79, 70, 229, 0.85);',
            '  border-color: #818cf8;',
            '  color: #fff;',
            '}',
            '.mc-pro-chip:disabled { opacity: 0.4; cursor: not-allowed; }',
            '.mc-pro-slider-wrap {',
            '  display: flex;',
            '  align-items: center;',
            '  gap: 8px;',
            '  width: 100%;',
            '}',
            '.mc-pro-slider-label {',
            '  min-width: 66px;',
            '  font-size: 11px;',
            '  color: #cbd5e1;',
            '  font-weight: 600;',
            '}',
            '.mc-pro-slider {',
            '  flex: 1;',
            '  accent-color: #6366f1;',
            '  height: 22px;',
            '}',
            '.mc-pro-val {',
            '  min-width: 38px;',
            '  text-align: right;',
            '  font-size: 11px;',
            '  font-variant-numeric: tabular-nums;',
            '  color: #e2e8f0;',
            '}',
            '.mc-pro-hint {',
            '  font-size: 11px;',
            '  color: #fbbf24;',
            '  background: rgba(120, 53, 15, 0.35);',
            '  border: 1px solid rgba(251, 191, 36, 0.35);',
            '  border-radius: 8px;',
            '  padding: 5px 8px;',
            '}',
            '.mc-pro-lens-label {',
            '  font-size: 11px;',
            '  color: #94a3b8;',
            '  margin-right: 2px;',
            '}'
        ].join('\n');
        document.head.appendChild(style);
    }

    function classifyLensLabel(label, idx) {
        const s = String(label || '').toLowerCase();
        if (/ultra|wide|0\.5|0\.6|super\s*wide|광각/.test(s)) return '0.5x 광각';
        if (/tele|zoom|periscope|3x|2x|5x|망원/.test(s)) return '망원';
        if (/macro|접사/.test(s)) return '접사';
        if (/main|standard|back camera 0|camera2 0|표준|메인/.test(s)) return '1x 메인';
        return `렌즈 ${idx + 1}`;
    }

    function isLikelyFrontCamera(label) {
        return /front|user|selfie|facetime|전면/.test(String(label || '').toLowerCase());
    }

    function loadSavedState(storageKey) {
        const fallback = {
            aeLocked: false,
            exposureCompensation: null,
            afLocked: false,
            focusMode: 'continuous',
            focusDistance: null,
            selectedDeviceId: ''
        };
        if (!storageKey || typeof localStorage === 'undefined') return fallback;
        try {
            const raw = localStorage.getItem(storageKey);
            if (!raw) return fallback;
            const parsed = JSON.parse(raw);
            if (!parsed || typeof parsed !== 'object') return fallback;
            return Object.assign(fallback, parsed);
        } catch (e) {
            return fallback;
        }
    }

    function saveState(storageKey, state) {
        if (!storageKey || typeof localStorage === 'undefined') return;
        try {
            localStorage.setItem(storageKey, JSON.stringify(state));
        } catch (e) {}
    }

    function createController(options) {
        const opts = options && typeof options === 'object' ? options : {};
        const containerEl = opts.containerEl || (typeof document !== 'undefined' ? document.body : null);
        const toggleBtnEl = opts.toggleBtnEl || null;
        const getTrack = typeof opts.getTrack === 'function' ? opts.getTrack : () => null;
        const getFacingMode = typeof opts.getFacingMode === 'function' ? opts.getFacingMode : () => 'environment';
        const onSelectDeviceId = typeof opts.onSelectDeviceId === 'function' ? opts.onSelectDeviceId : null;
        const storageKey = String(opts.storageKey || 'livebridge_mobile_cam_pro_v1');

        injectStyles();

        const state = loadSavedState(storageKey);
        let currentTrack = null;
        let currentCaps = {};
        let currentFacing = String(getFacingMode() || 'environment');
        let isOpen = false;
        let rearLenses = [];
        let applySeq = 0;

        // Build drawer DOM
        const drawer = document.createElement('div');
        drawer.className = 'mc-pro-drawer';
        drawer.setAttribute('data-no-panel-toggle', 'true');
        drawer.setAttribute('role', 'region');
        drawer.setAttribute('aria-label', '모바일 카메라 프로 제어');

        drawer.innerHTML = [
            '<div class="mc-pro-head" data-no-panel-toggle="true">',
            '  <span class="mc-pro-title">🎛️ 카메라 프로 제어</span>',
            '  <button type="button" class="mc-pro-close" data-mc-pro-close="1" data-no-panel-toggle="true">닫기</button>',
            '</div>',
            '<div class="mc-pro-row" data-mc-pro-lock-row="1" data-no-panel-toggle="true">',
            '  <button type="button" class="mc-pro-chip" data-mc-pro-ae="1" data-no-panel-toggle="true">☀️ 노출 자동</button>',
            '  <button type="button" class="mc-pro-chip" data-mc-pro-af="1" data-no-panel-toggle="true">🎯 초점 자동</button>',
            '  <button type="button" class="mc-pro-chip" data-mc-pro-macro="1" data-no-panel-toggle="true">🔍 상품 접사</button>',
            '  <button type="button" class="mc-pro-chip" data-mc-pro-portrait="1" data-no-panel-toggle="true">👤 인물 자동</button>',
            '</div>',
            '<div class="mc-pro-row" data-mc-pro-exp-row="1" data-no-panel-toggle="true" style="display:none;">',
            '  <div class="mc-pro-slider-wrap">',
            '    <span class="mc-pro-slider-label">밝기 보정</span>',
            '    <input type="range" class="mc-pro-slider" data-mc-pro-exp-slider="1" data-no-panel-toggle="true" min="-2" max="2" step="0.1" value="0">',
            '    <span class="mc-pro-val" data-mc-pro-exp-val="1">0.0</span>',
            '    <button type="button" class="mc-pro-chip" data-mc-pro-exp-reset="1" data-no-panel-toggle="true" style="padding:3px 7px;">0</button>',
            '  </div>',
            '</div>',
            '<div class="mc-pro-row" data-mc-pro-focus-row="1" data-no-panel-toggle="true" style="display:none;">',
            '  <div class="mc-pro-slider-wrap">',
            '    <span class="mc-pro-slider-label">초점 거리</span>',
            '    <input type="range" class="mc-pro-slider" data-mc-pro-focus-slider="1" data-no-panel-toggle="true" min="0" max="1" step="0.02" value="0.2">',
            '    <span class="mc-pro-val" data-mc-pro-focus-val="1">-</span>',
            '  </div>',
            '</div>',
            '<div class="mc-pro-row" data-mc-pro-lens-row="1" data-no-panel-toggle="true" style="display:none;"></div>',
            '<div class="mc-pro-hint" data-mc-pro-hint="1" data-no-panel-toggle="true" style="display:none;"></div>'
        ].join('');

        // Stop pointer/click bubbling so host_mobile panel toggle doesn't fire
        ['click', 'pointerdown', 'touchstart'].forEach((evName) => {
            drawer.addEventListener(evName, (ev) => {
                try { ev.stopPropagation(); } catch (e) {}
            }, false);
        });

        if (containerEl) {
            containerEl.appendChild(drawer);
        }

        const btnClose = drawer.querySelector('[data-mc-pro-close]');
        const btnAe = drawer.querySelector('[data-mc-pro-ae]');
        const btnAf = drawer.querySelector('[data-mc-pro-af]');
        const btnMacro = drawer.querySelector('[data-mc-pro-macro]');
        const btnPortrait = drawer.querySelector('[data-mc-pro-portrait]');
        const expRow = drawer.querySelector('[data-mc-pro-exp-row]');
        const expSlider = drawer.querySelector('[data-mc-pro-exp-slider]');
        const expVal = drawer.querySelector('[data-mc-pro-exp-val]');
        const btnExpReset = drawer.querySelector('[data-mc-pro-exp-reset]');
        const focusRow = drawer.querySelector('[data-mc-pro-focus-row]');
        const focusSlider = drawer.querySelector('[data-mc-pro-focus-slider]');
        const focusVal = drawer.querySelector('[data-mc-pro-focus-val]');
        const lensRow = drawer.querySelector('[data-mc-pro-lens-row]');
        const hintEl = drawer.querySelector('[data-mc-pro-hint]');

        function setOpen(nextOpen) {
            isOpen = Boolean(nextOpen);
            drawer.classList.toggle('is-open', isOpen);
            if (toggleBtnEl) {
                toggleBtnEl.setAttribute('aria-pressed', isOpen ? 'true' : 'false');
                if (toggleBtnEl.classList) toggleBtnEl.classList.toggle('active', isOpen);
            }
            if (isOpen) {
                const tr = currentTrack || getTrack();
                if (tr) {
                    bindTrack(tr, getFacingMode());
                } else {
                    refreshLensList();
                    updateUI();
                }
            }
        }

        function safeCaps(track) {
            try {
                if (track && typeof track.getCapabilities === 'function') {
                    return track.getCapabilities() || {};
                }
            } catch (e) {}
            return {};
        }

        function safeSettings(track) {
            try {
                if (track && typeof track.getSettings === 'function') {
                    return track.getSettings() || {};
                }
            } catch (e) {}
            return {};
        }

        async function safeApplyAdvanced(advObj) {
            const track = currentTrack || getTrack();
            if (!track || typeof track.applyConstraints !== 'function') return false;
            const mySeq = ++applySeq;
            try {
                await track.applyConstraints({ advanced: [advObj] });
                return mySeq === applySeq;
            } catch (e) {
                return false;
            }
        }

        function setHint(msg) {
            if (!hintEl) return;
            if (msg) {
                hintEl.textContent = msg;
                hintEl.style.display = 'block';
            } else {
                hintEl.textContent = '';
                hintEl.style.display = 'none';
            }
        }

        function updateUI() {
            const caps = currentCaps || {};
            const expModes = Array.isArray(caps.exposureMode) ? caps.exposureMode : [];
            const focModes = Array.isArray(caps.focusMode) ? caps.focusMode : [];
            const canAe = expModes.includes('manual');
            const canAf = focModes.includes('manual');
            const canExpComp = Boolean(caps.exposureCompensation && typeof caps.exposureCompensation.min === 'number' && typeof caps.exposureCompensation.max === 'number');
            const canFocusDist = Boolean(caps.focusDistance && typeof caps.focusDistance.min === 'number' && typeof caps.focusDistance.max === 'number');

            if (btnAe) {
                btnAe.disabled = !canAe;
                btnAe.classList.toggle('is-active', Boolean(canAe && state.aeLocked));
                btnAe.textContent = state.aeLocked ? '🔒 노출 고정' : '☀️ 노출 자동';
            }
            if (btnAf) {
                btnAf.disabled = !canAf;
                btnAf.classList.toggle('is-active', Boolean(canAf && state.afLocked));
                btnAf.textContent = state.afLocked ? '🔒 초점 고정' : '🎯 초점 자동';
            }
            if (btnMacro) {
                btnMacro.disabled = !(canAf && canFocusDist);
                const isMacro = Boolean(canFocusDist && state.afLocked && state.focusDistance !== null && state.focusDistance <= caps.focusDistance.min + (caps.focusDistance.max - caps.focusDistance.min) * 0.12);
                btnMacro.classList.toggle('is-active', isMacro);
            }
            if (btnPortrait) {
                btnPortrait.disabled = !focModes.includes('continuous') && !canAf;
                btnPortrait.classList.toggle('is-active', Boolean(canAf && !state.afLocked));
            }

            if (expRow && expSlider && expVal) {
                if (canExpComp) {
                    expRow.style.display = 'flex';
                    const mn = caps.exposureCompensation.min;
                    const mx = caps.exposureCompensation.max;
                    const st = Number(caps.exposureCompensation.step) || 0.1;
                    expSlider.min = String(mn);
                    expSlider.max = String(mx);
                    expSlider.step = String(st);
                    const cur = state.exposureCompensation !== null ? Math.max(mn, Math.min(mx, Number(state.exposureCompensation))) : Number(safeSettings(currentTrack).exposureCompensation || 0);
                    expSlider.value = String(cur);
                    expVal.textContent = (cur >= 0 ? '+' : '') + Number(cur).toFixed(1);
                } else {
                    expRow.style.display = 'none';
                }
            }

            if (focusRow && focusSlider && focusVal) {
                if (canFocusDist) {
                    focusRow.style.display = 'flex';
                    const mn = caps.focusDistance.min;
                    const mx = caps.focusDistance.max;
                    const st = Number(caps.focusDistance.step) || Math.max(0.01, (mx - mn) / 50);
                    focusSlider.min = String(mn);
                    focusSlider.max = String(mx);
                    focusSlider.step = String(st);
                    const cur = state.focusDistance !== null ? Math.max(mn, Math.min(mx, Number(state.focusDistance))) : Number(safeSettings(currentTrack).focusDistance || mn);
                    focusSlider.value = String(cur);
                    focusVal.textContent = Number(cur).toFixed(2);
                } else {
                    focusRow.style.display = 'none';
                }
            }

            if (!canAe && !canAf && !canExpComp && !canFocusDist && rearLenses.length <= 1) {
                setHint('현재 브라우저·기기에서는 수동 노출/초점/멀티렌즈 제어가 제한됩니다 (Android Chrome 권장).');
            } else {
                setHint('');
            }
        }

        async function refreshLensList() {
            if (!lensRow) return;
            rearLenses = [];
            if (currentFacing !== 'environment' || !navigator.mediaDevices || typeof navigator.mediaDevices.enumerateDevices !== 'function') {
                lensRow.style.display = 'none';
                lensRow.innerHTML = '';
                return;
            }
            try {
                const devices = await navigator.mediaDevices.enumerateDevices();
                const videoInputs = (devices || []).filter((d) => d && d.kind === 'videoinput' && d.deviceId);
                const rear = videoInputs.filter((d) => !isLikelyFrontCamera(d.label));
                rearLenses = rear;
                if (rear.length <= 1) {
                    lensRow.style.display = 'none';
                    lensRow.innerHTML = '';
                    return;
                }
                const curDeviceId = String(safeSettings(currentTrack).deviceId || state.selectedDeviceId || '');
                lensRow.innerHTML = '<span class="mc-pro-lens-label">후면 렌즈</span>';
                rear.forEach((d, idx) => {
                    const chip = document.createElement('button');
                    chip.type = 'button';
                    chip.className = 'mc-pro-chip' + (d.deviceId === curDeviceId ? ' is-active' : '');
                    chip.setAttribute('data-no-panel-toggle', 'true');
                    chip.textContent = classifyLensLabel(d.label, idx);
                    chip.title = d.label || `후면 렌즈 ${idx + 1}`;
                    chip.addEventListener('click', (ev) => {
                        ev.stopPropagation();
                        state.selectedDeviceId = d.deviceId;
                        saveState(storageKey, state);
                        lensRow.querySelectorAll('.mc-pro-chip').forEach((c) => c.classList.remove('is-active'));
                        chip.classList.add('is-active');
                        if (onSelectDeviceId) {
                            Promise.resolve(onSelectDeviceId(d.deviceId)).catch(() => {});
                        }
                    });
                    lensRow.appendChild(chip);
                });
                lensRow.style.display = 'flex';
            } catch (e) {
                lensRow.style.display = 'none';
            }
        }

        async function applySavedStateToTrack() {
            const caps = currentCaps || {};
            const expModes = Array.isArray(caps.exposureMode) ? caps.exposureMode : [];
            const focModes = Array.isArray(caps.focusMode) ? caps.focusMode : [];
            if (state.aeLocked && expModes.includes('manual')) {
                await safeApplyAdvanced({ exposureMode: 'manual' });
            }
            if (state.exposureCompensation !== null && caps.exposureCompensation) {
                const v = Math.max(caps.exposureCompensation.min, Math.min(caps.exposureCompensation.max, Number(state.exposureCompensation)));
                await safeApplyAdvanced({ exposureCompensation: v });
            }
            if (state.afLocked && focModes.includes('manual')) {
                const adv = { focusMode: 'manual' };
                if (state.focusDistance !== null && caps.focusDistance) {
                    adv.focusDistance = Math.max(caps.focusDistance.min, Math.min(caps.focusDistance.max, Number(state.focusDistance)));
                }
                await safeApplyAdvanced(adv);
            }
        }

        function bindTrack(videoTrack, facingMode) {
            currentTrack = videoTrack || null;
            if (facingMode) currentFacing = String(facingMode);
            currentCaps = currentTrack ? safeCaps(currentTrack) : {};
            refreshLensList();
            updateUI();
            if (currentTrack) {
                applySavedStateToTrack().catch(() => {});
            }
        }

        // Bind events
        if (toggleBtnEl) {
            toggleBtnEl.addEventListener('click', (ev) => {
                try { ev.stopPropagation(); } catch (e) {}
                setOpen(!isOpen);
            });
        }
        if (btnClose) {
            btnClose.addEventListener('click', () => setOpen(false));
        }
        if (btnAe) {
            btnAe.addEventListener('click', async () => {
                const expModes = Array.isArray(currentCaps.exposureMode) ? currentCaps.exposureMode : [];
                if (!expModes.includes('manual')) return;
                const next = !state.aeLocked;
                const targetMode = next ? 'manual' : (expModes.includes('continuous') ? 'continuous' : 'single-shot');
                const ok = await safeApplyAdvanced({ exposureMode: targetMode });
                if (ok) {
                    state.aeLocked = next;
                    saveState(storageKey, state);
                    updateUI();
                }
            });
        }
        if (btnAf) {
            btnAf.addEventListener('click', async () => {
                const focModes = Array.isArray(currentCaps.focusMode) ? currentCaps.focusMode : [];
                if (!focModes.includes('manual')) return;
                const next = !state.afLocked;
                const targetMode = next ? 'manual' : (focModes.includes('continuous') ? 'continuous' : 'single-shot');
                const ok = await safeApplyAdvanced({ focusMode: targetMode });
                if (ok) {
                    state.afLocked = next;
                    state.focusMode = targetMode;
                    saveState(storageKey, state);
                    updateUI();
                }
            });
        }
        if (btnMacro) {
            btnMacro.addEventListener('click', async () => {
                if (!currentCaps.focusDistance) return;
                const minDist = Number(currentCaps.focusDistance.min);
                const ok = await safeApplyAdvanced({ focusMode: 'manual', focusDistance: minDist });
                if (ok) {
                    state.afLocked = true;
                    state.focusMode = 'manual';
                    state.focusDistance = minDist;
                    saveState(storageKey, state);
                    updateUI();
                }
            });
        }
        if (btnPortrait) {
            btnPortrait.addEventListener('click', async () => {
                const focModes = Array.isArray(currentCaps.focusMode) ? currentCaps.focusMode : [];
                const mode = focModes.includes('continuous') ? 'continuous' : 'single-shot';
                const ok = await safeApplyAdvanced({ focusMode: mode });
                if (ok) {
                    state.afLocked = false;
                    state.focusMode = mode;
                    saveState(storageKey, state);
                    updateUI();
                }
            });
        }
        if (expSlider) {
            expSlider.addEventListener('input', () => {
                const v = Number(expSlider.value);
                if (expVal) expVal.textContent = (v >= 0 ? '+' : '') + v.toFixed(1);
                state.exposureCompensation = v;
                saveState(storageKey, state);
                safeApplyAdvanced({ exposureCompensation: v });
            });
        }
        if (btnExpReset) {
            btnExpReset.addEventListener('click', () => {
                const zero = 0;
                state.exposureCompensation = zero;
                saveState(storageKey, state);
                if (expSlider) expSlider.value = '0';
                if (expVal) expVal.textContent = '+0.0';
                safeApplyAdvanced({ exposureCompensation: zero });
            });
        }
        if (focusSlider) {
            focusSlider.addEventListener('input', () => {
                const v = Number(focusSlider.value);
                if (focusVal) focusVal.textContent = v.toFixed(2);
                state.afLocked = true;
                state.focusMode = 'manual';
                state.focusDistance = v;
                saveState(storageKey, state);
                safeApplyAdvanced({ focusMode: 'manual', focusDistance: v });
                updateUI();
            });
        }

        function dispose() {
            if (drawer && drawer.parentNode) drawer.parentNode.removeChild(drawer);
        }

        return {
            bindTrack: bindTrack,
            setOpen: setOpen,
            isOpen: () => isOpen,
            getState: () => Object.assign({}, state),
            refreshLensList: refreshLensList,
            dispose: dispose
        };
    }

    global.MobileCamProControls = {
        createController: createController,
        classifyLensLabel: classifyLensLabel
    };
})(typeof window !== 'undefined' ? window : globalThis);
