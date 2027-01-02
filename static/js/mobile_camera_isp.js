/**
 * Live Bridge — Mobile Camera Hardware ISP Collapsible Mini Toolbar (window.MobileCameraIsp)
 *
 * Exposes only hardware capabilities actually reported by MediaStreamTrack.getCapabilities():
 *  - Zoom (quick presets from [1, 1.5, 2, 3] filtered to [min, max] + fine slider)
 *  - Exposure Compensation (EV slider clamped to [-2, +2] intersected with device range + 0 EV reset)
 *  - Focus / Exposure Lock toggle (manual <-> continuous)
 *  - Rear Torch / Flash toggle
 *  - One-tap Reset All
 *
 * Hides the trigger pill entirely when a device/track exposes 0 controllable ISP capabilities.
 * Throttles continuous slider applyConstraints calls to 120ms and guards every call with try/catch.
 */
(function (root) {
    'use strict';

    var STYLE_ID = 'mobileCameraIspStyle';
    var THROTTLE_MS = 120;
    var ZOOM_PRESETS = [1, 1.5, 2, 3];

    function clamp(val, min, max) {
        if (val < min) return min;
        if (val > max) return max;
        return val;
    }

    function injectStyles() {
        if (typeof document === 'undefined' || !document.head || document.getElementById(STYLE_ID)) return;
        var style = document.createElement('style');
        style.id = STYLE_ID;
        style.textContent = [
            '.mob-isp-wrap {',
            '  position: absolute;',
            '  z-index: 44;',
            '  display: none;',
            '  flex-direction: column;',
            '  align-items: flex-end;',
            '  gap: 6px;',
            '  pointer-events: none;',
            '  box-sizing: border-box;',
            '}',
            '.mob-isp-wrap.is-visible { display: flex; }',
            '.mob-isp-wrap.pos-top-right { top: 52px; right: 10px; }',
            '.mob-isp-wrap.pos-host-top-right { top: 10px; right: 10px; }',
            '.mob-isp-pill {',
            '  pointer-events: auto;',
            '  background: rgba(15, 23, 42, 0.72);',
            '  color: #f8fafc;',
            '  border: 1px solid rgba(148, 163, 184, 0.42);',
            '  border-radius: 999px;',
            '  padding: 5px 10px;',
            '  font-size: 11px;',
            '  font-weight: 700;',
            '  line-height: 1.2;',
            '  backdrop-filter: blur(8px);',
            '  -webkit-backdrop-filter: blur(8px);',
            '  cursor: pointer;',
            '  white-space: nowrap;',
            '  touch-action: manipulation;',
            '}',
            '.mob-isp-pill.is-active {',
            '  background: rgba(79, 70, 229, 0.88);',
            '  border-color: #a5b4fc;',
            '}',
            '.mob-isp-panel {',
            '  pointer-events: auto;',
            '  display: none;',
            '  width: 248px;',
            '  max-width: calc(100vw - 24px);',
            '  background: rgba(15, 23, 42, 0.88);',
            '  border: 1px solid rgba(148, 163, 184, 0.36);',
            '  border-radius: 12px;',
            '  padding: 9px 10px;',
            '  color: #f8fafc;',
            '  font-size: 11px;',
            '  line-height: 1.3;',
            '  backdrop-filter: blur(12px);',
            '  -webkit-backdrop-filter: blur(12px);',
            '  box-shadow: 0 10px 24px rgba(0, 0, 0, 0.42);',
            '  box-sizing: border-box;',
            '}',
            '.mob-isp-panel.is-open { display: block; }',
            '.mob-isp-row {',
            '  display: flex;',
            '  align-items: center;',
            '  justify-content: space-between;',
            '  gap: 5px;',
            '  margin-bottom: 7px;',
            '  flex-wrap: wrap;',
            '}',
            '.mob-isp-row:last-child { margin-bottom: 0; }',
            '.mob-isp-label {',
            '  font-size: 10.5px;',
            '  font-weight: 700;',
            '  color: #cbd5e1;',
            '  white-space: nowrap;',
            '}',
            '.mob-isp-btn {',
            '  background: rgba(30, 41, 59, 0.92);',
            '  border: 1px solid rgba(148, 163, 184, 0.36);',
            '  color: #e2e8f0;',
            '  border-radius: 999px;',
            '  padding: 3px 8px;',
            '  font-size: 10.5px;',
            '  font-weight: 700;',
            '  cursor: pointer;',
            '  white-space: nowrap;',
            '  touch-action: manipulation;',
            '}',
            '.mob-isp-btn.is-active {',
            '  background: rgba(79, 70, 229, 0.88);',
            '  border-color: #a5b4fc;',
            '  color: #fff;',
            '}',
            '.mob-isp-btn.is-torch-on {',
            '  background: rgba(245, 158, 11, 0.9);',
            '  border-color: #fde68a;',
            '  color: #0f172a;',
            '}',
            '.mob-isp-slider {',
            '  flex: 1;',
            '  min-width: 90px;',
            '  accent-color: #6366f1;',
            '  height: 20px;',
            '}',
            '.mob-isp-val {',
            '  min-width: 34px;',
            '  text-align: right;',
            '  font-size: 10.5px;',
            '  font-variant-numeric: tabular-nums;',
            '  color: #e2e8f0;',
            '}'
        ].join('\n');
        document.head.appendChild(style);
    }

    function detectSupportedCaps(track) {
        var out = {
            zoom: null,
            exposure: null,
            canFocusLock: false,
            canExposureLock: false,
            canAeAfLock: false,
            torch: false,
            count: 0
        };
        if (!track || typeof track.getCapabilities !== 'function') return out;
        var caps = null;
        try {
            caps = track.getCapabilities() || {};
        } catch (e) {
            return out;
        }
        if (caps.zoom && typeof caps.zoom.min === 'number' && typeof caps.zoom.max === 'number' && caps.zoom.max > caps.zoom.min) {
            var zStep = (typeof caps.zoom.step === 'number' && caps.zoom.step > 0) ? caps.zoom.step : 0.1;
            out.zoom = { min: caps.zoom.min, max: caps.zoom.max, step: zStep };
            out.count += 1;
        }
        if (caps.exposureCompensation && typeof caps.exposureCompensation.min === 'number' && typeof caps.exposureCompensation.max === 'number' && caps.exposureCompensation.max > caps.exposureCompensation.min) {
            var evMin = Math.max(caps.exposureCompensation.min, -2);
            var evMax = Math.min(caps.exposureCompensation.max, 2);
            if (evMax > evMin) {
                var evStep = (typeof caps.exposureCompensation.step === 'number' && caps.exposureCompensation.step > 0) ? caps.exposureCompensation.step : 0.1;
                out.exposure = { min: evMin, max: evMax, step: evStep };
                out.count += 1;
            }
        }
        if (Array.isArray(caps.focusMode) && caps.focusMode.indexOf('manual') !== -1 && caps.focusMode.indexOf('continuous') !== -1) {
            out.canFocusLock = true;
        }
        if (Array.isArray(caps.exposureMode) && caps.exposureMode.indexOf('manual') !== -1 && caps.exposureMode.indexOf('continuous') !== -1) {
            out.canExposureLock = true;
        }
        if (out.canFocusLock || out.canExposureLock) {
            out.canAeAfLock = true;
            out.count += 1;
        }
        if (caps.torch === true) {
            out.torch = true;
            out.count += 1;
        }
        return out;
    }

    function createController(options) {
        var opts = (options && typeof options === 'object') ? options : {};
        var containerEl = opts.containerEl || (typeof document !== 'undefined' ? document.body : null);
        var position = String(opts.position || 'top-right');
        var onStatusChange = typeof opts.onStatusChange === 'function' ? opts.onStatusChange : null;

        injectStyles();

        var track = null;
        var caps = detectSupportedCaps(null);
        var isOpen = false;
        var state = {
            zoom: 1,
            ev: 0,
            locked: false,
            torch: false
        };
        var throttleTimers = { zoom: null, ev: null };
        var pendingValues = { zoom: null, ev: null };
        var lastApplyTs = { zoom: 0, ev: 0 };

        var hasDom = (typeof document !== 'undefined' && typeof document.createElement === 'function');
        var wrapEl = null;
        var pillEl = null;
        var panelEl = null;
        var zoomRowEl = null;
        var zoomPresetsEl = null;
        var zoomSliderEl = null;
        var zoomValEl = null;
        var evRowEl = null;
        var evSliderEl = null;
        var evValEl = null;
        var evResetBtn = null;
        var toggleRowEl = null;
        var lockBtnEl = null;
        var torchBtnEl = null;
        var resetAllBtnEl = null;

        if (hasDom) {
            wrapEl = document.createElement('div');
            wrapEl.className = 'mob-isp-wrap ' + (position === 'host-top-right' ? 'pos-host-top-right' : 'pos-top-right');
            wrapEl.setAttribute('data-no-panel-toggle', 'true');
            wrapEl.style.display = 'none';

            wrapEl.innerHTML = [
                '<button type="button" class="mob-isp-pill" data-mob-isp-pill="1" data-no-panel-toggle="true" aria-expanded="false">🎛️ 카메라</button>',
                '<div class="mob-isp-panel" data-mob-isp-panel="1" data-no-panel-toggle="true" role="region" aria-label="카메라 하드웨어 제어">',
                '  <div class="mob-isp-row" data-mob-isp-zoom-row="1" style="display:none;">',
                '    <span class="mob-isp-label">🔍 줌</span>',
                '    <div data-mob-isp-zoom-presets="1" style="display:flex;gap:4px;flex-wrap:wrap;"></div>',
                '    <div style="display:flex;align-items:center;gap:6px;width:100%;">',
                '      <input type="range" class="mob-isp-slider" data-mob-isp-zoom-slider="1" min="1" max="3" step="0.1" value="1">',
                '      <span class="mob-isp-val" data-mob-isp-zoom-val="1">1.0x</span>',
                '    </div>',
                '  </div>',
                '  <div class="mob-isp-row" data-mob-isp-ev-row="1" style="display:none;">',
                '    <span class="mob-isp-label">☀️ 노출</span>',
                '    <input type="range" class="mob-isp-slider" data-mob-isp-ev-slider="1" min="-2" max="2" step="0.1" value="0">',
                '    <span class="mob-isp-val" data-mob-isp-ev-val="1">0.0</span>',
                '    <button type="button" class="mob-isp-btn" data-mob-isp-ev-reset="1">0 EV</button>',
                '  </div>',
                '  <div class="mob-isp-row" data-mob-isp-toggle-row="1" style="display:none;">',
                '    <button type="button" class="mob-isp-btn" data-mob-isp-lock="1" style="display:none;">🔒 초점·노출 잠금</button>',
                '    <button type="button" class="mob-isp-btn" data-mob-isp-torch="1" style="display:none;">🔦 라이트</button>',
                '  </div>',
                '  <div class="mob-isp-row" style="justify-content:flex-end;">',
                '    <button type="button" class="mob-isp-btn" data-mob-isp-reset="1">↺ 초기화</button>',
                '  </div>',
                '</div>'
            ].join('');

            ['click', 'pointerdown', 'touchstart'].forEach(function (evName) {
                wrapEl.addEventListener(evName, function (ev) {
                    try { ev.stopPropagation(); } catch (e) {}
                }, false);
            });

            if (containerEl && typeof containerEl.appendChild === 'function') {
                containerEl.appendChild(wrapEl);
            }

            pillEl = wrapEl.querySelector('[data-mob-isp-pill]');
            panelEl = wrapEl.querySelector('[data-mob-isp-panel]');
            zoomRowEl = wrapEl.querySelector('[data-mob-isp-zoom-row]');
            zoomPresetsEl = wrapEl.querySelector('[data-mob-isp-zoom-presets]');
            zoomSliderEl = wrapEl.querySelector('[data-mob-isp-zoom-slider]');
            zoomValEl = wrapEl.querySelector('[data-mob-isp-zoom-val]');
            evRowEl = wrapEl.querySelector('[data-mob-isp-ev-row]');
            evSliderEl = wrapEl.querySelector('[data-mob-isp-ev-slider]');
            evValEl = wrapEl.querySelector('[data-mob-isp-ev-val]');
            evResetBtn = wrapEl.querySelector('[data-mob-isp-ev-reset]');
            toggleRowEl = wrapEl.querySelector('[data-mob-isp-toggle-row]');
            lockBtnEl = wrapEl.querySelector('[data-mob-isp-lock]');
            torchBtnEl = wrapEl.querySelector('[data-mob-isp-torch]');
            resetAllBtnEl = wrapEl.querySelector('[data-mob-isp-reset]');
        }

        function notifyStatus(msg) {
            if (onStatusChange) {
                try { onStatusChange(msg, getState()); } catch (e) {}
            }
        }

        function safeApplyAdvanced(constraintObj) {
            if (!track || typeof track.applyConstraints !== 'function') {
                return Promise.resolve(false);
            }
            try {
                var p = track.applyConstraints({ advanced: [constraintObj] });
                if (p && typeof p.then === 'function') {
                    return p.then(function () { return true; }).catch(function () { return false; });
                }
                return Promise.resolve(true);
            } catch (e) {
                return Promise.resolve(false);
            }
        }

        function scheduleThrottledApply(key, value, fn) {
            var now = Date.now();
            var elapsed = now - lastApplyTs[key];
            if (throttleTimers[key]) {
                clearTimeout(throttleTimers[key]);
                throttleTimers[key] = null;
            }
            if (elapsed >= THROTTLE_MS) {
                lastApplyTs[key] = now;
                pendingValues[key] = null;
                return fn(value);
            }
            pendingValues[key] = value;
            throttleTimers[key] = setTimeout(function () {
                throttleTimers[key] = null;
                lastApplyTs[key] = Date.now();
                var v = pendingValues[key];
                pendingValues[key] = null;
                if (v !== null) fn(v);
            }, THROTTLE_MS - elapsed);
            return Promise.resolve(true);
        }

        function clearTimers() {
            if (throttleTimers.zoom) {
                clearTimeout(throttleTimers.zoom);
                throttleTimers.zoom = null;
            }
            if (throttleTimers.ev) {
                clearTimeout(throttleTimers.ev);
                throttleTimers.ev = null;
            }
            pendingValues.zoom = null;
            pendingValues.ev = null;
        }

        function setZoom(val, immediate) {
            if (!caps.zoom) return Promise.resolve(false);
            var clamped = clamp(Number(val) || caps.zoom.min, caps.zoom.min, caps.zoom.max);
            state.zoom = Math.round(clamped * 100) / 100;
            renderState();
            if (immediate) {
                lastApplyTs.zoom = Date.now();
                return safeApplyAdvanced({ zoom: state.zoom });
            }
            return scheduleThrottledApply('zoom', state.zoom, function (z) {
                return safeApplyAdvanced({ zoom: z });
            });
        }

        function setExposure(val, immediate) {
            if (!caps.exposure) return Promise.resolve(false);
            var clamped = clamp(Number(val) || 0, caps.exposure.min, caps.exposure.max);
            state.ev = Math.round(clamped * 100) / 100;
            renderState();
            if (immediate) {
                lastApplyTs.ev = Date.now();
                return safeApplyAdvanced({ exposureCompensation: state.ev });
            }
            return scheduleThrottledApply('ev', state.ev, function (e) {
                return safeApplyAdvanced({ exposureCompensation: e });
            });
        }

        function setLocked(flag) {
            if (!caps.canAeAfLock) return Promise.resolve(false);
            state.locked = Boolean(flag);
            var mode = state.locked ? 'manual' : 'continuous';
            var payload = {};
            if (caps.canFocusLock) payload.focusMode = mode;
            if (caps.canExposureLock) payload.exposureMode = mode;
            renderState();
            return safeApplyAdvanced(payload).then(function (ok) {
                notifyStatus(state.locked ? '초점·노출 잠금' : '초점·노출 자동');
                return ok;
            });
        }

        function setTorch(flag) {
            if (!caps.torch) return Promise.resolve(false);
            state.torch = Boolean(flag);
            renderState();
            return safeApplyAdvanced({ torch: state.torch }).then(function (ok) {
                notifyStatus(state.torch ? '라이트 ON' : '라이트 OFF');
                return ok;
            });
        }

        function resetAll() {
            clearTimers();
            var jobs = [];
            if (caps.zoom) jobs.push(setZoom(clamp(1, caps.zoom.min, caps.zoom.max), true));
            if (caps.exposure) jobs.push(setExposure(clamp(0, caps.exposure.min, caps.exposure.max), true));
            if (caps.canAeAfLock) jobs.push(setLocked(false));
            if (caps.torch) jobs.push(setTorch(false));
            return Promise.all(jobs).then(function () {
                notifyStatus('카메라 설정 초기화');
                return true;
            });
        }

        function renderState() {
            if (!hasDom || !wrapEl) return;
            var hasAny = caps.count > 0 && Boolean(track);
            wrapEl.style.display = hasAny ? 'flex' : 'none';
            if (wrapEl.classList) {
                wrapEl.classList.toggle('is-visible', hasAny);
            }
            if (!hasAny) {
                isOpen = false;
                if (panelEl && panelEl.classList) panelEl.classList.remove('is-open');
                if (pillEl) {
                    pillEl.setAttribute('aria-expanded', 'false');
                    if (pillEl.classList) pillEl.classList.remove('is-active');
                }
                return;
            }
            if (panelEl && panelEl.classList) panelEl.classList.toggle('is-open', isOpen);
            if (pillEl) {
                pillEl.setAttribute('aria-expanded', isOpen ? 'true' : 'false');
                if (pillEl.classList) pillEl.classList.toggle('is-active', isOpen);
            }
            if (zoomRowEl) zoomRowEl.style.display = caps.zoom ? 'flex' : 'none';
            if (caps.zoom && zoomSliderEl && zoomValEl) {
                zoomSliderEl.min = String(caps.zoom.min);
                zoomSliderEl.max = String(caps.zoom.max);
                zoomSliderEl.step = String(caps.zoom.step);
                zoomSliderEl.value = String(state.zoom);
                zoomValEl.textContent = state.zoom.toFixed(1) + 'x';
                if (zoomPresetsEl) {
                    var btns = zoomPresetsEl.querySelectorAll('button');
                    for (var i = 0; i < btns.length; i++) {
                        var bz = Number(btns[i].getAttribute('data-zoom-preset'));
                        btns[i].classList.toggle('is-active', Math.abs(bz - state.zoom) < 0.08);
                    }
                }
            }
            if (evRowEl) evRowEl.style.display = caps.exposure ? 'flex' : 'none';
            if (caps.exposure && evSliderEl && evValEl) {
                evSliderEl.min = String(caps.exposure.min);
                evSliderEl.max = String(caps.exposure.max);
                evSliderEl.step = String(caps.exposure.step);
                evSliderEl.value = String(state.ev);
                evValEl.textContent = (state.ev > 0 ? '+' : '') + state.ev.toFixed(1);
            }
            if (toggleRowEl) toggleRowEl.style.display = (caps.canAeAfLock || caps.torch) ? 'flex' : 'none';
            if (lockBtnEl) {
                lockBtnEl.style.display = caps.canAeAfLock ? 'inline-flex' : 'none';
                lockBtnEl.classList.toggle('is-active', state.locked);
                lockBtnEl.textContent = state.locked ? '🔒 잠금됨' : '🔓 초점·노출 잠금';
            }
            if (torchBtnEl) {
                torchBtnEl.style.display = caps.torch ? 'inline-flex' : 'none';
                torchBtnEl.classList.toggle('is-torch-on', state.torch);
                torchBtnEl.textContent = state.torch ? '🔦 라이트 ON' : '🔦 라이트';
            }
        }

        function rebuildZoomPresets() {
            if (!hasDom || !zoomPresetsEl) return;
            zoomPresetsEl.innerHTML = '';
            if (!caps.zoom) return;
            ZOOM_PRESETS.forEach(function (preset) {
                if (preset < caps.zoom.min - 0.001 || preset > caps.zoom.max + 0.001) return;
                var b = document.createElement('button');
                b.type = 'button';
                b.className = 'mob-isp-btn';
                b.setAttribute('data-zoom-preset', String(preset));
                b.textContent = preset + 'x';
                b.addEventListener('click', function () { setZoom(preset, true); });
                zoomPresetsEl.appendChild(b);
            });
        }

        if (hasDom) {
            if (pillEl) {
                pillEl.addEventListener('click', function () {
                    isOpen = !isOpen;
                    renderState();
                });
            }
            if (zoomSliderEl) {
                zoomSliderEl.addEventListener('input', function () {
                    setZoom(zoomSliderEl.value, false);
                });
            }
            if (evSliderEl) {
                evSliderEl.addEventListener('input', function () {
                    setExposure(evSliderEl.value, false);
                });
            }
            if (evResetBtn) {
                evResetBtn.addEventListener('click', function () {
                    setExposure(0, true);
                });
            }
            if (lockBtnEl) {
                lockBtnEl.addEventListener('click', function () {
                    setLocked(!state.locked);
                });
            }
            if (torchBtnEl) {
                torchBtnEl.addEventListener('click', function () {
                    setTorch(!state.torch);
                });
            }
            if (resetAllBtnEl) {
                resetAllBtnEl.addEventListener('click', function () {
                    resetAll();
                });
            }
        }

        function bindTrack(videoTrack) {
            clearTimers();
            track = videoTrack || null;
            caps = detectSupportedCaps(track);
            state.locked = false;
            state.torch = false;
            state.zoom = caps.zoom ? clamp(1, caps.zoom.min, caps.zoom.max) : 1;
            state.ev = caps.exposure ? clamp(0, caps.exposure.min, caps.exposure.max) : 0;
            if (track && typeof track.getSettings === 'function') {
                try {
                    var settings = track.getSettings() || {};
                    if (caps.zoom && typeof settings.zoom === 'number') {
                        state.zoom = clamp(settings.zoom, caps.zoom.min, caps.zoom.max);
                    }
                    if (caps.exposure && typeof settings.exposureCompensation === 'number') {
                        state.ev = clamp(settings.exposureCompensation, caps.exposure.min, caps.exposure.max);
                    }
                } catch (e) {}
            }
            rebuildZoomPresets();
            renderState();
            return caps;
        }

        function unbind() {
            clearTimers();
            track = null;
            caps = detectSupportedCaps(null);
            isOpen = false;
            state.zoom = 1;
            state.ev = 0;
            state.locked = false;
            state.torch = false;
            renderState();
        }

        function getState() {
            return {
                hasTrack: Boolean(track),
                visible: Boolean(track && caps.count > 0),
                isOpen: isOpen,
                caps: Object.assign({}, caps),
                state: Object.assign({}, state)
            };
        }

        function destroy() {
            clearTimers();
            if (wrapEl && wrapEl.parentNode) {
                try { wrapEl.parentNode.removeChild(wrapEl); } catch (e) {}
            }
        }

        return {
            bindTrack: bindTrack,
            unbind: unbind,
            setZoom: setZoom,
            setExposure: setExposure,
            setLocked: setLocked,
            setTorch: setTorch,
            resetAll: resetAll,
            getState: getState,
            destroy: destroy
        };
    }

    var defaultCtrl = null;
    var api = {
        detectSupportedCaps: detectSupportedCaps,
        createController: createController,
        attach: function (options) {
            if (defaultCtrl && typeof defaultCtrl.destroy === 'function') {
                defaultCtrl.destroy();
            }
            defaultCtrl = createController(options);
            return defaultCtrl;
        },
        bindTrack: function (track) { return defaultCtrl ? defaultCtrl.bindTrack(track) : null; },
        unbind: function () { if (defaultCtrl) defaultCtrl.unbind(); },
        resetAll: function () { return defaultCtrl ? defaultCtrl.resetAll() : Promise.resolve(false); },
        getState: function () { return defaultCtrl ? defaultCtrl.getState() : null; }
    };

    if (typeof root !== 'undefined' && root) {
        root.MobileCameraIsp = api;
    }
    if (typeof module !== 'undefined' && module && module.exports) {
        module.exports = api;
    }
})(typeof window !== 'undefined' ? window : globalThis);
