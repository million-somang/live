/**
 * 골라방 LIVE — R1 방송 전 5단계 준비 마법사(Pre-Broadcast Prep Wizard) & R2 장면(Scene) 원클릭 프리셋 엔진
 * - R1: GET /api/studio/preflight 연동, #broadcastPrepWizardModal 5단계(① 카메라 → ② 마이크 → ③ 핀 상품 → ④ 입금 계좌 → ⑤ 10초 리허설) 상태 머신
 * - R1: 단계 ①~④ 엄격한 게이팅(강제 시작 바이패스 없음) + 인라인 조치(웹캠/QR/VDO, PC 마이크+실시간 VU, 핀 상품 고정, 계좌 저장)
 * - R1: 방송 시작 가드 (startSimulcastDirectRtmp 등 5개 함수 래핑 + 유튜브 재적용 바이패스 + 페이지 세션 완료 추적)
 * - R2: #scenePresetBar 4종 프리셋 전환 (POST /api/studio/scene) + 스튜디오 미러 토글 + BroadcastChannel + iframe 동기화
 */
(function (global) {
    'use strict';

    const toast = (msg) => {
        if (typeof global.showToast === 'function') global.showToast(msg);
    };

    const syncChannel = global.__UNIFIED_SYNC_CHANNEL__ || (function () {
        try {
            return new BroadcastChannel('obs_overlay_sync');
        } catch (e) {
            return { postMessage: function () {}, addEventListener: function () {} };
        }
    })();

    function getCsrfToken() {
        if (global.StudioCommon && typeof global.StudioCommon.getCsrfToken === 'function') {
            return global.StudioCommon.getCsrfToken();
        }
        if (global.__CSRF_TOKEN__) return String(global.__CSRF_TOKEN__);
        const meta = document.querySelector('meta[name="csrf-token"]');
        return meta ? String(meta.getAttribute('content') || '') : '';
    }

    function escapeHtml(str) {
        if (global.StudioCommon && typeof global.StudioCommon.escapeHtml === 'function') {
            return global.StudioCommon.escapeHtml(str);
        }
        return String(str == null ? '' : str)
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#39;');
    }

    function hasLiveVideoElement(videoEl) {
        if (!videoEl || (videoEl.style && videoEl.style.display === 'none')) return false;
        if (videoEl.readyState < 2 || !(videoEl.videoWidth > 0)) return false;
        const stream = videoEl.srcObject;
        if (!stream || typeof stream.getVideoTracks !== 'function') return false;
        return stream.getVideoTracks().some((t) => t && t.readyState === 'live');
    }

    function hasLiveCameraImageElement(imgEl, tel) {
        if (!imgEl || (imgEl.style && imgEl.style.display === 'none')) return false;
        const rawSrc = (typeof imgEl.getAttribute === 'function' ? imgEl.getAttribute('src') : null) || imgEl.src || '';
        const src = String(rawSrc).trim();
        if (!src) return false;
        if (imgEl.dataset && (imgEl.dataset.standby === '1' || imgEl.dataset.placeholder === '1')) return false;
        if (imgEl.classList && typeof imgEl.classList.contains === 'function'
            && (imgEl.classList.contains('is-standby') || imgEl.classList.contains('is-placeholder'))) {
            return false;
        }
        if (/(?:standby|placeholder|waiting[_-]?frame)/i.test(src)) return false;
        if (!imgEl.complete || !(Number(imgEl.naturalWidth) > 0) || !(Number(imgEl.naturalHeight) > 0)) return false;
        if (tel !== null && typeof tel === 'object' && !tel.isCameraConnected) return false;
        return true;
    }

    // ------------------------------------------------------------------
    // 1. R1: 방송 전 5단계 준비 마법사 & 실시간 신호 감지
    // ------------------------------------------------------------------
    const WIZARD_STEP_KEYS = {
        1: 'camera',
        2: 'mic',
        3: 'pinned_product',
        4: 'payment_account',
        5: 'rehearsal'
    };

    let latestPreflightResult = null;
    let pendingBroadcastStartCallback = null;
    let preflightPollTimer = null;
    let preflightPollMs = 0;

    let wizardSessionCompleted = false;
    let wizardOpen = false;
    let wizardCurrentStep = 1;
    let wizardVuTimer = null;
    let wizardLastRehearsalState = { recording: false, hasResult: false };

    function getClientMediaSignals() {
        const monVid = document.getElementById('monitorVideo');
        const mv1Vid = document.getElementById('cam1MultiviewVideo');
        const mv2Vid = document.getElementById('cam2MultiviewVideo');
        const monImg = document.getElementById('monitorStreamImg');
        const mv1Img = document.getElementById('cam1MultiviewImg');
        const vdoIframe = document.getElementById('monitorVdoIframe');

        let tel = null;
        if (typeof global.getStudioTelemetryState === 'function') {
            tel = global.getStudioTelemetryState();
        }

        const camActive = Boolean(
            hasLiveVideoElement(monVid)
            || hasLiveVideoElement(mv1Vid)
            || hasLiveVideoElement(mv2Vid)
            || hasLiveCameraImageElement(monImg, tel)
            || hasLiveCameraImageElement(mv1Img, tel)
            || (vdoIframe && (!vdoIframe.style || vdoIframe.style.display !== 'none') && Boolean(vdoIframe.getAttribute('src')))
            || Boolean(tel && tel.isCameraConnected)
        );

        const micStream = typeof global.getStudioMicStream === 'function' ? global.getStudioMicStream() : null;
        const hasLiveMicTrack = Boolean(
            micStream
            && typeof micStream.getAudioTracks === 'function'
            && micStream.getAudioTracks().some((t) => t && t.readyState === 'live')
        );
        const localPcDb = tel ? Number(tel.localPcDb ?? -60.0) : -60.0;
        const audioDb = tel ? Number(tel.audioDb ?? -60.0) : -60.0;
        const effDb = Math.max(localPcDb, audioDb);
        const micActive = Boolean(
            hasLiveMicTrack
            || (tel && (tel.localPcLevelPct > 2.0 || tel.audioLevelPct > 2.0 || (tel.micSource && tel.micSource !== 'none' && effDb > -55.0)))
        );

        return {
            client_cam: camActive ? '1' : '0',
            client_mic: micActive ? '1' : '0',
            client_mic_db: effDb.toFixed(1)
        };
    }

    function getCheckById(checkId, pfData = latestPreflightResult) {
        const checks = Array.isArray(pfData && pfData.checks) ? pfData.checks : [];
        return checks.find((c) => c && c.id === checkId) || null;
    }

    function isStepSatisfied(step, pfData = latestPreflightResult) {
        const s = Number(step);
        if (s === 5) return true;
        const key = WIZARD_STEP_KEYS[s];
        if (!key) return false;
        const chk = getCheckById(key, pfData);
        return Boolean(chk && chk.ok === true);
    }

    function getFirstUnmetStep(pfData = latestPreflightResult) {
        for (let s = 1; s <= 4; s += 1) {
            if (!isStepSatisfied(s, pfData)) {
                return s;
            }
        }
        return null;
    }

    function areAllRequiredStepsReady(pfData = latestPreflightResult) {
        return Boolean(pfData && pfData.all_ready === true && getFirstUnmetStep(pfData) === null);
    }

    function normalizeWizardStep(rawStep, fallback = 1) {
        const parsed = Number(rawStep);
        if (!Number.isFinite(parsed)) return fallback;
        const intStep = Math.trunc(parsed);
        if (intStep < 1) return 1;
        if (intStep > 5) return 5;
        return intStep;
    }

    function isStepReachable(targetStep, pfData = latestPreflightResult) {
        const step = normalizeWizardStep(targetStep, 1);
        const limit = Math.min(4, step - 1);
        for (let s = 1; s <= limit; s += 1) {
            if (!isStepSatisfied(s, pfData)) {
                return false;
            }
        }
        return true;
    }

    function getCameraSourceSummary() {
        const monVid = document.getElementById('monitorVideo');
        const mv1Vid = document.getElementById('cam1MultiviewVideo');
        const mv2Vid = document.getElementById('cam2MultiviewVideo');
        const monImg = document.getElementById('monitorStreamImg');
        const mv1Img = document.getElementById('cam1MultiviewImg');
        const vdoIframe = document.getElementById('monitorVdoIframe');
        const tel = typeof global.getStudioTelemetryState === 'function' ? global.getStudioTelemetryState() : null;

        if (hasLiveVideoElement(monVid)) {
            return 'PC 웹캠 / 로컬 화면 캡처 송출 중';
        }
        if (hasLiveVideoElement(mv1Vid) || hasLiveVideoElement(mv2Vid)) {
            return '멀티뷰 로컬 카메라 연결됨';
        }
        if (vdoIframe && (!vdoIframe.style || vdoIframe.style.display !== 'none') && Boolean(vdoIframe.getAttribute('src'))) {
            return 'VDO.Ninja 무선 카메라 연결됨';
        }
        if ((tel && tel.isCameraConnected) || hasLiveCameraImageElement(monImg, tel) || hasLiveCameraImageElement(mv1Img, tel)) {
            return '스마트폰 QR 무선 카메라 연결됨';
        }
        return '감지된 카메라 없음';
    }

    function ensureWizardVuSegments() {
        const track = document.getElementById('wizardMicVuTrack');
        if (!track || (track.children && track.children.length > 0)) return track;
        for (let i = 0; i < 18; i += 1) {
            const seg = document.createElement('span');
            seg.className = 'yt-vu-seg';
            track.appendChild(seg);
        }
        return track;
    }

    function updateWizardMicLiveUI() {
        const track = ensureWizardVuSegments();
        const tel = typeof global.getStudioTelemetryState === 'function' ? global.getStudioTelemetryState() : null;
        const micStream = typeof global.getStudioMicStream === 'function' ? global.getStudioMicStream() : null;
        const hasLiveMicTrack = Boolean(
            micStream
            && typeof micStream.getAudioTracks === 'function'
            && micStream.getAudioTracks().some((t) => t && t.readyState === 'live')
        );

        const localPcDb = tel ? Number(tel.localPcDb ?? -60.0) : -60.0;
        const audioDb = tel ? Number(tel.audioDb ?? -60.0) : -60.0;
        const effDb = Math.max(localPcDb, audioDb);
        const localPct = tel ? Number(tel.localPcLevelPct ?? 0) : 0;
        const audioPct = tel ? Number(tel.audioLevelPct ?? 0) : 0;
        const effPct = Math.max(0, Math.min(100, Math.max(localPct, audioPct)));

        if (track && track.children && track.children.length > 0) {
            const segs = track.children;
            const total = segs.length;
            const activeCount = Math.round((effPct / 100) * total);
            const greenLimit = Math.floor(total * 0.66);
            const yellowLimit = Math.floor(total * 0.86);
            for (let i = 0; i < total; i += 1) {
                const seg = segs[i];
                let cls = 'yt-vu-seg';
                if (i < activeCount) {
                    if (i >= yellowLimit) cls += ' on-red';
                    else if (i >= greenLimit) cls += ' on-yellow';
                    else cls += ' on-green';
                }
                if (seg.className !== cls) seg.className = cls;
            }
        }

        const dbEl = document.getElementById('wizardMicDbText');
        if (dbEl) {
            dbEl.innerText = `${effDb.toFixed(1)} dB (${Math.round(effPct)}%)`;
        }

        const btnPcMic = document.getElementById('btnWizardTogglePcMic');
        if (btnPcMic) {
            const studioPcBtn = document.getElementById('btnStudioPcMic');
            const isPcMicOn = Boolean(
                hasLiveMicTrack
                || (studioPcBtn && studioPcBtn.classList && studioPcBtn.classList.contains('active'))
                || (tel && tel.micSource === 'pc')
            );
            btnPcMic.classList.toggle('active', isPcMicOn);
            btnPcMic.innerText = isPcMicOn ? '🔴 PC 마이크 송출 중' : '🎙️ PC 마이크 켜기';
        }
    }

    function syncWizardVuTimer() {
        if (wizardOpen && wizardCurrentStep === 2) {
            updateWizardMicLiveUI();
            if (!wizardVuTimer) {
                wizardVuTimer = setInterval(updateWizardMicLiveUI, 60);
            }
        } else if (wizardVuTimer) {
            clearInterval(wizardVuTimer);
            wizardVuTimer = null;
        }
    }

    function syncWizardPollTimer() {
        const desiredMs = wizardOpen ? 1200 : 4000;
        if (preflightPollTimer && preflightPollMs === desiredMs) return;
        if (preflightPollTimer) {
            clearInterval(preflightPollTimer);
            preflightPollTimer = null;
        }
        preflightPollMs = desiredMs;
        preflightPollTimer = setInterval(() => {
            evaluatePreflightChecks();
        }, desiredMs);
    }

    function setPanelVisibility(panel, isVisible) {
        if (!panel) return;
        panel.classList.toggle('is-active', isVisible);
        panel.hidden = !isVisible;
        if (!panel.style) return;
        if (isVisible) {
            panel.style.display = '';
            if (typeof global.getComputedStyle === 'function') {
                try {
                    if (global.getComputedStyle(panel).display === 'none') {
                        panel.style.display = 'block';
                    }
                } catch (e) {}
            } else {
                panel.style.display = 'block';
            }
        } else {
            panel.style.display = 'none';
        }
    }

    function getCurrentPinnedProductDisplay(pinnedChk) {
        if (!pinnedChk || !pinnedChk.ok) {
            return '고정된 상품 없음';
        }
        const cardName = document.getElementById('stockCardName');
        const nameText = cardName && cardName.innerText ? cardName.innerText.trim() : '';
        const prodSel = document.getElementById('productSelect');
        let optLabel = '';
        if (prodSel && prodSel.options && prodSel.selectedIndex >= 0) {
            const txt = (prodSel.options[prodSel.selectedIndex].text || '').trim();
            if (txt && !txt.includes('--')) optLabel = txt;
        }
        const base = (nameText && nameText !== '-') ? nameText : (optLabel || '고정 상품 활성');
        return pinnedChk.warning ? `${base} (⚠️ ${pinnedChk.warning})` : base;
    }

    function renderWizardState() {
        const pf = latestPreflightResult;
        const readyCount = pf ? Number(pf.ready_count ?? 0) : 0;
        const totalCount = pf ? Number(pf.total_count ?? 4) : 4;
        const allReady = areAllRequiredStepsReady(pf);

        const recState = {
            recording: Boolean(
                (global.StudioClipRecorder && typeof global.StudioClipRecorder.isRehearsalRecording === 'function' && global.StudioClipRecorder.isRehearsalRecording())
                || wizardLastRehearsalState.recording
            ),
            hasResult: Boolean(
                (global.StudioClipRecorder && typeof global.StudioClipRecorder.hasRehearsalRecording === 'function' && global.StudioClipRecorder.hasRehearsalRecording())
                || wizardLastRehearsalState.hasResult
            )
        };

        const summaryBadge = document.getElementById('prepWizardSummaryBadge');
        if (summaryBadge) {
            summaryBadge.innerText = allReady
                ? `필수 ${readyCount}/${totalCount} 준비 완료`
                : `필수 ${readyCount}/${totalCount} 완료`;
            summaryBadge.classList.toggle('is-ready', allReady);
            summaryBadge.classList.toggle('is-warn', !allReady);
            summaryBadge.classList.toggle('ax-pill-muted', !allReady);
        }

        const readyPill = document.getElementById('wizardStepBadge_ready');
        if (readyPill) {
            readyPill.classList.toggle('is-ready', allReady);
        }

        for (let step = 1; step <= 5; step += 1) {
            const tab = document.getElementById(`wizardStepTab_${step}`);
            const reachable = isStepReachable(step, pf);
            if (tab) {
                tab.classList.toggle('is-active', wizardCurrentStep === step);
                if (step <= 4) {
                    const ok = isStepSatisfied(step, pf);
                    tab.classList.toggle('is-ok', ok);
                    tab.classList.toggle('is-fail', !ok);
                } else {
                    tab.classList.add('is-optional');
                    tab.classList.toggle('is-ok', recState.hasResult);
                }
                tab.disabled = !reachable;
                tab.setAttribute('aria-disabled', reachable ? 'false' : 'true');
            }
            const panel = document.getElementById(`wizardStepPanel_${step}`);
            setPanelVisibility(panel, wizardCurrentStep === step);
        }

        // Step 1: 카메라
        const camChk = getCheckById('camera', pf);
        const camBox = document.getElementById('wizardStepStatus_camera');
        if (camBox) {
            const ok = Boolean(camChk && camChk.ok);
            camBox.classList.toggle('is-ok', ok);
            camBox.classList.toggle('is-fail', !ok);
            camBox.innerText = ok
                ? '✅ 카메라 또는 화면 신호가 정상 수신되고 있습니다.'
                : ([camChk && camChk.cause, camChk && camChk.resolution].filter(Boolean).join(' ') || '카메라 또는 화면 캡처 신호가 아직 수신되지 않았습니다.');
        }
        const camSrcEl = document.getElementById('wizardCameraSourceText');
        if (camSrcEl) {
            camSrcEl.innerText = getCameraSourceSummary();
        }
        const btnWebcam = document.getElementById('btnWizardToggleWebcam');
        if (btnWebcam) {
            const mainWebcamBtn = document.getElementById('btnWebcam');
            const monVid = document.getElementById('monitorVideo');
            const isWebcamOn = Boolean((mainWebcamBtn && mainWebcamBtn.classList && mainWebcamBtn.classList.contains('active')) || hasLiveVideoElement(monVid));
            btnWebcam.classList.toggle('active', isWebcamOn);
            btnWebcam.innerText = isWebcamOn ? '💻 PC 웹캠 끄기' : '💻 PC 웹캠 켜기';
        }

        // Step 2: 마이크
        const micChk = getCheckById('mic', pf);
        const micBox = document.getElementById('wizardStepStatus_mic');
        if (micBox) {
            const ok = Boolean(micChk && micChk.ok);
            micBox.classList.toggle('is-ok', ok);
            micBox.classList.toggle('is-fail', !ok);
            micBox.innerText = ok
                ? '✅ 마이크 입력 음량이 정상 감지되었습니다.'
                : ([micChk && micChk.cause, micChk && micChk.resolution].filter(Boolean).join(' ') || '마이크 입력 신호가 감지되지 않았습니다.');
        }
        updateWizardMicLiveUI();

        // Step 3: 핀 상품
        const pinChk = getCheckById('pinned_product', pf);
        const pinBox = document.getElementById('wizardStepStatus_pinned_product');
        if (pinBox) {
            const ok = Boolean(pinChk && pinChk.ok);
            pinBox.classList.toggle('is-ok', ok);
            pinBox.classList.toggle('is-fail', !ok);
            if (ok) {
                pinBox.innerText = (pinChk && pinChk.warning)
                    ? `✅ 판매 상품이 화면에 고정되었습니다. ⚠️ ${pinChk.warning}`
                    : '✅ 판매 상품이 방송 화면에 정상 고정되었습니다.';
            } else {
                pinBox.innerText = [pinChk && pinChk.cause, pinChk && pinChk.resolution].filter(Boolean).join(' ') || '방송 화면에 고정(핀)된 판매 상품이 없습니다.';
            }
        }
        const pinnedTextEl = document.getElementById('wizardPinnedProductText');
        if (pinnedTextEl) {
            pinnedTextEl.innerText = getCurrentPinnedProductDisplay(pinChk);
        }

        // Step 4: 입금 계좌
        const payChk = getCheckById('payment_account', pf);
        const payBox = document.getElementById('wizardStepStatus_payment_account');
        if (payBox) {
            const ok = Boolean(payChk && payChk.ok);
            payBox.classList.toggle('is-ok', ok);
            payBox.classList.toggle('is-fail', !ok);
            payBox.innerText = ok
                ? '✅ 고객 주문서 안내용 결제·입금 계좌가 등록되었습니다.'
                : ([payChk && payChk.cause, payChk && payChk.resolution].filter(Boolean).join(' ') || '결제·입금 계좌 정보를 입력해 주세요.');
        }
        const payNote = document.getElementById('wizardPaymentConfiguredNote');
        if (payNote && payNote.style) {
            payNote.style.display = (payChk && payChk.ok) ? 'block' : 'none';
        }

        // Step 5: 10초 리허설
        const rehText = document.getElementById('wizardRehearsalStatusText');
        if (rehText) {
            if (recState.recording) {
                rehText.innerText = '⏺️ 10초 리허설 녹화가 진행 중입니다. 원할 때 중지하거나 10초 후 자동 완료됩니다.';
            } else if (recState.hasResult) {
                rehText.innerText = '✅ 리허설 녹화가 완료되었습니다. 재생 영상 확인 후 바로 방송을 시작할 수 있습니다.';
            } else {
                rehText.innerText = '리허설을 생략하고 바로 방송을 시작할 수도 있습니다.';
            }
        }

        // Footer buttons
        const btnPrev = document.getElementById('btnWizardPrev');
        if (btnPrev) {
            btnPrev.disabled = wizardCurrentStep <= 1;
        }
        const btnNext = document.getElementById('btnWizardNext');
        if (btnNext) {
            const showNext = wizardCurrentStep < 5;
            if (btnNext.style) btnNext.style.display = showNext ? 'inline-flex' : 'none';
            const hasSelectedProductOnStep3 = wizardCurrentStep === 3 && Boolean(getSelectedWizardProductValue());
            btnNext.disabled = !(isStepSatisfied(wizardCurrentStep, pf) || hasSelectedProductOnStep3);
        }
        const btnStart = document.getElementById('btnWizardStartBroadcast');
        if (btnStart) {
            const showStart = wizardCurrentStep === 5;
            if (btnStart.style) btnStart.style.display = showStart ? 'inline-flex' : 'none';
            btnStart.disabled = !allReady;
            btnStart.innerText = recState.hasResult ? '🔴 바로 방송 시작' : '⏭️ 리허설 건너뛰고 바로 방송 시작';
        }
    }

    let preflightInFlight = false;
    async function evaluatePreflightChecks(options = {}) {
        if (preflightInFlight && !options.showToast) {
            return latestPreflightResult;
        }
        preflightInFlight = true;
        const sig = getClientMediaSignals();
        const qs = new URLSearchParams({
            client_cam: sig.client_cam,
            client_mic: sig.client_mic,
            client_mic_db: sig.client_mic_db
        }).toString();

        const ctrl = (typeof AbortController !== 'undefined') ? new AbortController() : null;
        const timerId = ctrl ? setTimeout(() => { try { ctrl.abort(); } catch (e) {} }, 4000) : null;
        try {
            const res = await fetch(`/api/studio/preflight?${qs}`, {
                signal: ctrl ? ctrl.signal : undefined
            });
            if (!res.ok) return latestPreflightResult;
            const data = await res.json();
            latestPreflightResult = data;
            renderWizardState();
            if (options.showToast) {
                if (data.all_ready) {
                    toast('✅ 방송 전 4가지 필수 점검이 모두 준비 완료되었습니다!');
                } else {
                    const missing = (data.total_count || 4) - (data.ready_count || 0);
                    toast(`⚠️ 확인이 필요한 항목이 ${missing}건 있습니다.`);
                }
            }
            return data;
        } catch (e) {
            return latestPreflightResult;
        } finally {
            if (timerId) clearTimeout(timerId);
            preflightInFlight = false;
        }
    }

    let wizardPinInFlightPromise = null;
    let wizardPinInFlightVal = '';

    function getSelectedWizardProductValue() {
        const wizSel = document.getElementById('wizardProductSelect');
        return wizSel ? String(wizSel.value || '').trim() : '';
    }

    async function syncWizardProductSelect() {
        const wizSel = document.getElementById('wizardProductSelect');
        if (!wizSel) return;
        const mainSel = document.getElementById('productSelect');
        const prevWizVal = wizSel.value || (mainSel ? mainSel.value : '');

        if (typeof global.loadProductList === 'function') {
            try {
                await global.loadProductList();
            } catch (e) {}
            if (mainSel && mainSel.options && mainSel.options.length > 1) {
                wizSel.innerHTML = '';
                for (let i = 0; i < mainSel.options.length; i += 1) {
                    const srcOpt = mainSel.options[i];
                    const opt = document.createElement('option');
                    opt.value = srcOpt.value;
                    opt.text = srcOpt.text;
                    wizSel.appendChild(opt);
                }
                if (prevWizVal) wizSel.value = prevWizVal;
                if (!wizSel.value && mainSel.value) wizSel.value = mainSel.value;
                renderWizardState();
                return;
            }
        }

        try {
            const res = await fetch('/api/products');
            if (!res.ok) return;
            const data = await res.json();
            const products = data.products || data.items || [];
            const buildOptionsHtml = (targetSel) => {
                if (!targetSel) return;
                targetSel.innerHTML = '<option value="">-- 소개할 상품을 선택하세요 --</option>';
                products.forEach((p) => {
                    const opt = document.createElement('option');
                    const pNum = p.num || p.db_id;
                    opt.value = pNum;
                    const stock = p.total_stock !== undefined ? p.total_stock : 0;
                    const priceFormatted = Number(p.price || 0).toLocaleString();
                    opt.text = `${pNum}번: ${p.name} (${priceFormatted}원 | 잔여: ${stock}개)`;
                    targetSel.appendChild(opt);
                });
            };
            buildOptionsHtml(wizSel);
            if (mainSel) buildOptionsHtml(mainSel);
            if (prevWizVal) {
                wizSel.value = prevWizVal;
                if (mainSel) mainSel.value = prevWizVal;
            }
            renderWizardState();
        } catch (e) {}
    }

    function pinWizardProduct() {
        const wizSel = document.getElementById('wizardProductSelect');
        const mainSel = document.getElementById('productSelect');
        const val = wizSel ? String(wizSel.value || '').trim() : (mainSel ? String(mainSel.value || '').trim() : '');
        if (!val) {
            toast('화면에 고정할 상품을 먼저 선택해 주세요.');
            if (wizSel && typeof wizSel.focus === 'function') wizSel.focus();
            return Promise.resolve(null);
        }
        if (wizardPinInFlightPromise && wizardPinInFlightVal === val) {
            return wizardPinInFlightPromise;
        }

        const pinPromise = (async () => {
            if (mainSel) {
                mainSel.value = val;
            }
            if (typeof global.onProductSelectChange === 'function') {
                global.onProductSelectChange(val, false);
            }
            if (typeof global.applyPinProduct === 'function') {
                await global.applyPinProduct(val, false);
            } else {
                const headers = { 'Content-Type': 'application/json' };
                const csrfTok = getCsrfToken();
                if (csrfTok) headers['X-CSRF-Token'] = csrfTok;
                await fetch('/api/overlay/pin-product', {
                    method: 'POST',
                    headers,
                    body: JSON.stringify({ product_num: val })
                });
            }
            return evaluatePreflightChecks();
        })();

        wizardPinInFlightPromise = pinPromise;
        wizardPinInFlightVal = val;
        pinPromise.finally(() => {
            if (wizardPinInFlightPromise === pinPromise) {
                wizardPinInFlightPromise = null;
                wizardPinInFlightVal = '';
            }
        });
        return pinPromise;
    }

    async function saveWizardPaymentAccount(ev) {
        if (ev && typeof ev.preventDefault === 'function') ev.preventDefault();
        const bankInp = document.getElementById('wizardBankNameInput');
        const numInp = document.getElementById('wizardAccountNumberInput');
        const holderInp = document.getElementById('wizardAccountHolderInput');
        const guideInp = document.getElementById('wizardGuideTextInput');
        const btn = document.getElementById('btnWizardSavePayment');

        const bankName = bankInp ? bankInp.value.trim() : '';
        const accountNumber = numInp ? numInp.value.trim() : '';
        const accountHolder = holderInp ? holderInp.value.trim() : '';
        const guideText = guideInp ? guideInp.value.trim() : '';

        if (!bankName || bankName.length < 2) {
            toast('은행명을 2글자 이상 입력해 주세요.');
            if (bankInp && typeof bankInp.focus === 'function') bankInp.focus();
            return null;
        }
        if (accountNumber.replace(/\D/g, '').length < 6) {
            toast('계좌번호(숫자 6자리 이상)를 정확히 입력해 주세요.');
            if (numInp && typeof numInp.focus === 'function') numInp.focus();
            return null;
        }
        if (!accountHolder) {
            toast('예금주명을 입력해 주세요.');
            if (holderInp && typeof holderInp.focus === 'function') holderInp.focus();
            return null;
        }

        const headers = { 'Content-Type': 'application/json' };
        const csrfTok = getCsrfToken();
        if (csrfTok) headers['X-CSRF-Token'] = csrfTok;

        if (btn) {
            btn.disabled = true;
            btn.innerText = '저장 중...';
        }
        try {
            const res = await fetch('/api/studio/preflight/payment-account', {
                method: 'POST',
                headers,
                body: JSON.stringify({
                    bank_name: bankName,
                    account_number: accountNumber,
                    account_holder: accountHolder,
                    guide_text: guideText
                })
            });
            const data = await res.json();
            if (!res.ok || data.status === 'error') {
                toast(data.message || '입금 계좌 저장에 실패했습니다.');
                return null;
            }
            await evaluatePreflightChecks();
            toast('💳 결제/입금 계좌 정보가 저장되었습니다.');
            return data;
        } catch (e) {
            toast('계좌 저장 통신 오류: ' + e.message);
            return null;
        } finally {
            if (btn) {
                btn.disabled = false;
                btn.innerText = '💾 계좌 저장 후 확인';
            }
        }
    }

    function goToWizardStep(targetStep, options = {}) {
        const step = normalizeWizardStep(targetStep, 1);
        const firstUnmet = getFirstUnmetStep();
        if (step > 1 && firstUnmet !== null && step > firstUnmet) {
            if (!options.silent) {
                toast('이전 필수 단계를 먼저 완료해 주세요.');
            }
            if (wizardCurrentStep > firstUnmet) {
                wizardCurrentStep = firstUnmet;
            }
            renderWizardState();
            return false;
        }

        const prevStep = wizardCurrentStep;
        if (prevStep === 5 && step !== 5) {
            if (global.StudioClipRecorder) {
                if (typeof global.StudioClipRecorder.isRehearsalRecording === 'function' && global.StudioClipRecorder.isRehearsalRecording()) {
                    global.StudioClipRecorder.stopRehearsalRecording({ cancel: true });
                } else if (typeof global.StudioClipRecorder.stopVerticalCanvasLoop === 'function') {
                    global.StudioClipRecorder.stopVerticalCanvasLoop();
                }
            }
        }

        wizardCurrentStep = step;

        if (step === 3) {
            syncWizardProductSelect();
        }
        if (step === 5 && global.StudioClipRecorder) {
            if (typeof global.StudioClipRecorder.startVerticalCanvasLoop === 'function') {
                global.StudioClipRecorder.startVerticalCanvasLoop();
            }
            if (typeof global.StudioClipRecorder.prepareRehearsalStepUI === 'function') {
                global.StudioClipRecorder.prepareRehearsalStepUI();
            }
        }

        syncWizardVuTimer();
        renderWizardState();
        return true;
    }

    function nextWizardStep() {
        if (wizardCurrentStep >= 5) return false;
        if (wizardCurrentStep === 3 && !isStepSatisfied(3)) {
            if (getSelectedWizardProductValue()) {
                return pinWizardProduct().then(() => {
                    if (isStepSatisfied(3)) {
                        return goToWizardStep(4);
                    }
                    renderWizardState();
                    return false;
                });
            }
            toast('현재 단계의 필수 준비 항목을 먼저 완료해 주세요.');
            renderWizardState();
            return false;
        }
        if (!isStepSatisfied(wizardCurrentStep)) {
            toast('현재 단계의 필수 준비 항목을 먼저 완료해 주세요.');
            renderWizardState();
            return false;
        }
        return goToWizardStep(wizardCurrentStep + 1);
    }

    function prevWizardStep() {
        if (wizardCurrentStep <= 1) return false;
        return goToWizardStep(wizardCurrentStep - 1);
    }

    async function openPrepWizard(options = {}) {
        if (typeof options.pendingStartCallback === 'function') {
            pendingBroadcastStartCallback = options.pendingStartCallback;
        } else if (options.manual) {
            pendingBroadcastStartCallback = null;
        }

        let pf = null;
        if (options.preflightData) {
            latestPreflightResult = options.preflightData;
            pf = options.preflightData;
        } else {
            pf = await evaluatePreflightChecks();
        }

        const firstUnmet = getFirstUnmetStep(pf);
        let targetStep = 1;
        if (options.initialStep !== undefined && options.initialStep !== null) {
            const requested = normalizeWizardStep(options.initialStep, 1);
            targetStep = (firstUnmet !== null && requested > firstUnmet) ? firstUnmet : requested;
        } else if (firstUnmet !== null) {
            targetStep = firstUnmet;
        } else {
            targetStep = 1;
        }

        wizardOpen = true;
        wizardCurrentStep = targetStep;

        const modal = document.getElementById('broadcastPrepWizardModal');
        if (modal && modal.style) {
            modal.style.display = 'flex';
        }

        await syncWizardProductSelect();
        if (targetStep === 5 && global.StudioClipRecorder) {
            if (typeof global.StudioClipRecorder.startVerticalCanvasLoop === 'function') {
                global.StudioClipRecorder.startVerticalCanvasLoop();
            }
            if (typeof global.StudioClipRecorder.prepareRehearsalStepUI === 'function') {
                global.StudioClipRecorder.prepareRehearsalStepUI();
            }
        }

        syncWizardPollTimer();
        syncWizardVuTimer();
        renderWizardState();
        return getWizardState();
    }

    function closePrepWizard(options = {}) {
        if (global.StudioClipRecorder) {
            if (typeof global.StudioClipRecorder.stopRehearsalRecording === 'function') {
                global.StudioClipRecorder.stopRehearsalRecording({ cancel: true });
            } else if (typeof global.StudioClipRecorder.stopVerticalCanvasLoop === 'function') {
                global.StudioClipRecorder.stopVerticalCanvasLoop();
            }
        }

        wizardOpen = false;
        if (!options || options.preserveCallback !== true) {
            pendingBroadcastStartCallback = null;
        }

        const modal = document.getElementById('broadcastPrepWizardModal');
        if (modal && modal.style) {
            modal.style.display = 'none';
        }

        syncWizardPollTimer();
        syncWizardVuTimer();
        renderWizardState();
    }

    async function completeWizardAndStartBroadcast() {
        if (
            global.StudioClipRecorder
            && typeof global.StudioClipRecorder.isRehearsalRecording === 'function'
            && global.StudioClipRecorder.isRehearsalRecording()
        ) {
            global.StudioClipRecorder.stopRehearsalRecording({ cancel: true });
        }

        const pf = await evaluatePreflightChecks();
        if (!areAllRequiredStepsReady(pf)) {
            const firstUnmet = getFirstUnmetStep(pf) || 1;
            toast('필수 준비 항목(1~4단계)을 모두 완료해 주세요.');
            goToWizardStep(firstUnmet, { silent: true });
            return null;
        }

        wizardSessionCompleted = true;
        const cb = pendingBroadcastStartCallback;
        pendingBroadcastStartCallback = null;
        closePrepWizard({ preserveCallback: false });

        if (typeof cb === 'function') {
            return cb();
        }
        if (typeof global.startSimulcastDirectRtmp === 'function') {
            return global.startSimulcastDirectRtmp();
        }
        return true;
    }

    function onRehearsalStateChange(state = {}) {
        wizardLastRehearsalState = {
            recording: Boolean(state && state.recording),
            hasResult: Boolean(state && state.hasResult)
        };
        renderWizardState();
    }

    function getWizardState() {
        return {
            open: wizardOpen,
            currentStep: wizardCurrentStep,
            sessionCompleted: wizardSessionCompleted,
            allRequiredReady: areAllRequiredStepsReady(),
            firstUnmetStep: getFirstUnmetStep(),
            hasPendingStartCallback: typeof pendingBroadcastStartCallback === 'function'
        };
    }

    function installBroadcastStartGuard() {
        const targetNames = [
            'startSimulcastDirectRtmp',
            'startOneClickAutoSimulcast',
            'startYouTubeDirectRtmp',
            'startTikTokDirectRtmp',
            'startInstagramDirectRtmp'
        ];

        targetNames.forEach((fnName) => {
            const origFn = global[fnName];
            if (typeof origFn !== 'function' || origFn.__preflightGuarded) return;

            const wrapped = async function (...args) {
                // 이미 유튜브 송출 중 화질/비트레이트 재적용 시 차단하지 않고 즉시 실행
                if (fnName === 'startYouTubeDirectRtmp' && typeof global.getStudioTelemetryState === 'function') {
                    const tel = global.getStudioTelemetryState();
                    if (tel && tel.isYouTubeRtmpActive === true) {
                        return origFn.apply(this, args);
                    }
                }

                const pf = await evaluatePreflightChecks();
                const allRequiredReady = areAllRequiredStepsReady(pf);
                if (wizardSessionCompleted && allRequiredReady) {
                    return origFn.apply(this, args);
                }

                await openPrepWizard({
                    manual: false,
                    pendingStartCallback: () => origFn.apply(this, args),
                    preflightData: pf
                });
                return null;
            };
            wrapped.__preflightGuarded = true;
            wrapped.__originalFn = origFn;
            global[fnName] = wrapped;
        });
    }

    // ------------------------------------------------------------------
    // 2. R2: 장면(Scene) 원클릭 프리셋 팝오버
    // ------------------------------------------------------------------
    let activeSceneId = '';
    let userSelectedSceneThisSession = false;
    let scenePopoverEventsBound = false;

    function isScenePresetPopoverOpen() {
        const pop = document.getElementById('scenePresetBar');
        return !!(pop && pop.classList && pop.classList.contains('open'));
    }

    function openScenePresetPopover() {
        const pop = document.getElementById('scenePresetBar');
        const btn = document.getElementById('btnScenePresetPopover');
        if (pop) {
            if (pop.classList) pop.classList.add('open');
            pop.setAttribute('aria-hidden', 'false');
        }
        if (btn) btn.setAttribute('aria-expanded', 'true');
    }

    function closeScenePresetPopover() {
        const pop = document.getElementById('scenePresetBar');
        const btn = document.getElementById('btnScenePresetPopover');
        if (pop) {
            if (pop.classList) pop.classList.remove('open');
            pop.setAttribute('aria-hidden', 'true');
        }
        if (btn) btn.setAttribute('aria-expanded', 'false');
    }

    function toggleScenePresetPopover() {
        if (isScenePresetPopoverOpen()) {
            closeScenePresetPopover();
        } else {
            openScenePresetPopover();
        }
    }

    function bindScenePopoverEvents() {
        if (scenePopoverEventsBound) return;
        scenePopoverEventsBound = true;
        if (typeof document.addEventListener !== 'function') return;

        document.addEventListener('click', (evt) => {
            if (!isScenePresetPopoverOpen()) return;
            const wrap = document.getElementById('scenePresetPopoverWrap');
            if (wrap && typeof wrap.contains === 'function' && evt && evt.target && wrap.contains(evt.target)) {
                return;
            }
            closeScenePresetPopover();
        });

        document.addEventListener('keydown', (evt) => {
            if (!isScenePresetPopoverOpen()) return;
            if (evt && evt.key === 'Escape') {
                closeScenePresetPopover();
            }
        });
    }

    function syncSceneButtonsUI(sceneId, sceneLabel) {
        activeSceneId = String(sceneId || '');
        document.querySelectorAll('#scenePresetBar [data-scene-id], .ax-scene-btn[data-scene-id]').forEach((btn) => {
            const isMatch = btn.getAttribute('data-scene-id') === activeSceneId;
            btn.classList.toggle('active', isMatch);
            btn.setAttribute('aria-pressed', isMatch ? 'true' : 'false');
        });
        const badge = document.getElementById('activeSceneBadge');
        if (badge) {
            badge.innerText = sceneLabel ? String(sceneLabel) : '기본 화면';
        }
        const triggerBtn = document.getElementById('btnScenePresetPopover');
        if (triggerBtn && triggerBtn.classList) {
            triggerBtn.classList.toggle('has-scene', !!activeSceneId);
        }
    }

    function resetSceneSelectionUI() {
        syncSceneButtonsUI('', '');
    }

    function clearAllOverlaysAndScene() {
        if (typeof global.hideAllStudioOverlays === 'function') {
            global.hideAllStudioOverlays();
        }
        resetSceneSelectionUI();
        closeScenePresetPopover();
        toast('🚫 모든 자막·오버레이를 숨겼습니다.');
    }

    function syncMirroredStudioControlsFromScene(data) {
        const settings = (data && data.settings) || {};
        const timer = (data && data.timer) || {};
        const tickerMsg = (data && data.ticker_message) || settings.ticker_message || '';

        const themeSel = document.getElementById('themeSelect');
        if (themeSel && settings.theme) {
            themeSel.value = settings.theme;
        }

        const tickerInp = document.getElementById('tickerInput');
        if (tickerInp && tickerMsg) {
            tickerInp.value = tickerMsg;
        }

        const showPinned = settings.show_pinned !== undefined ? !!settings.show_pinned : true;
        ['toggleProductQuick', 'togglePinnedQuick', 'togglePinnedShow', 'togglePinnedBottomQuick', 'toggleProduct'].forEach((id) => {
            const el = document.getElementById(id);
            if (el) el.checked = showPinned;
        });

        const pinnedBadge = document.getElementById('pinnedVisStatusBadge');
        if (pinnedBadge) {
            pinnedBadge.innerText = showPinned ? '🟢 화면 표시 중' : '⚪ 화면 숨김';
            pinnedBadge.style.color = showPinned ? '#047857' : '#b91c1c';
            pinnedBadge.style.background = showPinned ? '#ecfdf5' : '#fef2f2';
            pinnedBadge.style.borderColor = showPinned ? '#6ee7b7' : '#fecaca';
        }
        const prodQuickBadge = document.getElementById('productQuickStatusBadge');
        if (prodQuickBadge) {
            prodQuickBadge.innerText = showPinned ? '표시 중' : '숨김';
            prodQuickBadge.classList.toggle('is-on', showPinned);
            prodQuickBadge.classList.toggle('is-off', !showPinned);
        }

        const showTicker = settings.show_ticker !== undefined ? !!settings.show_ticker : true;
        ['toggleTickerQuick', 'toggleTicker', 'toggleTickerStyle'].forEach((id) => {
            const el = document.getElementById(id);
            if (el) el.checked = showTicker;
        });

        const tickerBadge = document.getElementById('tickerStatusBadge');
        if (tickerBadge) {
            tickerBadge.innerText = showTicker ? '송출 중' : '숨김';
            tickerBadge.style.color = showTicker ? '#047857' : '#b91c1c';
            tickerBadge.style.background = showTicker ? '#ecfdf5' : '#fef2f2';
            tickerBadge.style.borderColor = showTicker ? '#6ee7b7' : '#fecaca';
        }
        const tickerQuickBadge = document.getElementById('tickerQuickStatusBadge');
        if (tickerQuickBadge) {
            tickerQuickBadge.innerText = showTicker ? '송출 중' : '숨김';
            tickerQuickBadge.classList.toggle('is-on', showTicker);
            tickerQuickBadge.classList.toggle('is-off', !showTicker);
        }

        const showTimer = settings.show_timer !== undefined ? !!settings.show_timer : false;
        ['toggleTimerQuick', 'toggleTimerShow', 'toggleTimerBottomQuick'].forEach((id) => {
            const el = document.getElementById(id);
            if (el) el.checked = showTimer;
        });

        const timerLabelInp = document.getElementById('timerLabelInput');
        if (timerLabelInp && timer.label) {
            timerLabelInp.value = timer.label;
        }
        const sceneBadgeEl = document.getElementById('toggleSceneBadgeShow');
        if (sceneBadgeEl && settings.show_scene_badge !== undefined) {
            sceneBadgeEl.checked = !!settings.show_scene_badge;
        }
    }

    function broadcastSceneSyncToOverlay(data) {
        const settings = (data && data.settings) || {};
        const timer = (data && data.timer) || {};
        const activeScene = (data && data.active_scene) || null;
        const tickerMessage = (data && data.ticker_message) || settings.ticker_message || '';

        const sceneMsg = {
            type: 'SCENE_PRESET_UPDATE',
            active_scene: activeScene,
            settings: settings,
            timer: timer,
            ticker_message: tickerMessage
        };
        const settingsMsg = {
            type: 'SETTINGS_UPDATE',
            settings: settings
        };
        const timerMsg = {
            type: 'TIMER_CHANGE',
            active: !!timer.active,
            minutes: Number(timer.minutes || 0),
            label: timer.label || ''
        };

        try {
            syncChannel.postMessage(sceneMsg);
            syncChannel.postMessage(settingsMsg);
            syncChannel.postMessage(timerMsg);
        } catch (e) {}

        const iframe = document.getElementById('overlayIframe');
        if (iframe && iframe.contentWindow) {
            try {
                iframe.contentWindow.postMessage(sceneMsg, '*');
                iframe.contentWindow.postMessage(settingsMsg, '*');
                iframe.contentWindow.postMessage(timerMsg, '*');
                if (typeof iframe.contentWindow.fetchOverlayData === 'function') {
                    iframe.contentWindow.fetchOverlayData();
                }
            } catch (e) {}
        }
    }

    async function loadScenePresets() {
        try {
            const res = await fetch('/api/studio/scenes');
            if (!res.ok) return null;
            const data = await res.json();
            if (global.__studioCleanOverlaysApplied && !userSelectedSceneThisSession) {
                resetSceneSelectionUI();
                return data;
            }
            if (data.active_scene && data.active_scene.scene_id) {
                syncSceneButtonsUI(data.active_scene.scene_id, data.active_scene.label);
            }
            return data;
        } catch (e) {
            return null;
        }
    }

    async function applyScenePreset(sceneId) {
        const targetId = String(sceneId || '').trim();
        if (!targetId) return null;

        const headers = { 'Content-Type': 'application/json' };
        const csrfTok = getCsrfToken();
        if (csrfTok) headers['X-CSRF-Token'] = csrfTok;

        try {
            const res = await fetch('/api/studio/scene', {
                method: 'POST',
                headers,
                body: JSON.stringify({ scene_id: targetId })
            });
            const data = await res.json();
            if (!res.ok || data.status === 'error') {
                toast(data.message || '장면 프리셋 전환에 실패했습니다.');
                return null;
            }
            const label = (data.active_scene && data.active_scene.label) || targetId;
            userSelectedSceneThisSession = true;
            if (typeof global.__markStudioOverlayTouched === 'function') global.__markStudioOverlayTouched();
            syncSceneButtonsUI(targetId, label);
            syncMirroredStudioControlsFromScene(data);
            broadcastSceneSyncToOverlay(data);
            closeScenePresetPopover();
            toast(`🎬 장면 전환: [${label}] 프리셋이 적용되었습니다.`);
            return data;
        } catch (e) {
            toast('장면 프리셋 전환 오류: ' + e.message);
            return null;
        }
    }

    // ------------------------------------------------------------------
    // 3. DOM 바인딩 & 전역 API 노출
    // ------------------------------------------------------------------
    function bindClickIfUnbound(id, handler) {
        const el = document.getElementById(id);
        if (!el || (el.dataset && el.dataset.assistBound)) return;
        if (typeof el.getAttribute === 'function' && el.getAttribute('onclick')) return;
        if (el.dataset) el.dataset.assistBound = '1';
        el.addEventListener('click', handler);
    }

    function bindWizardDomEvents() {
        const paymentForm = document.getElementById('wizardPaymentForm');
        if (paymentForm && (!paymentForm.dataset || !paymentForm.dataset.assistBound)) {
            if (paymentForm.dataset) paymentForm.dataset.assistBound = '1';
            paymentForm.addEventListener('submit', saveWizardPaymentAccount);
        }

        const wizSel = document.getElementById('wizardProductSelect');
        if (wizSel && typeof wizSel.addEventListener === 'function' && (!wizSel.dataset || !wizSel.dataset.assistBound)) {
            if (wizSel.dataset) wizSel.dataset.assistBound = '1';
            wizSel.addEventListener('change', () => {
                renderWizardState();
                if (getSelectedWizardProductValue()) {
                    pinWizardProduct();
                }
            });
        }

        bindClickIfUnbound('btnOpenPrepWizard', () => openPrepWizard({ manual: true }));
        bindClickIfUnbound('btnClosePrepWizard', () => closePrepWizard());
        bindClickIfUnbound('btnWizardPrev', () => prevWizardStep());
        bindClickIfUnbound('btnWizardNext', () => nextWizardStep());
        bindClickIfUnbound('btnWizardStartBroadcast', () => completeWizardAndStartBroadcast());
        bindClickIfUnbound('btnWizardPinProduct', () => pinWizardProduct());
        bindClickIfUnbound('btnWizardRefreshCamera', () => evaluatePreflightChecks({ showToast: true }));
        bindClickIfUnbound('btnWizardRefreshMic', () => evaluatePreflightChecks({ showToast: true }));
        bindClickIfUnbound('btnWizardOpenQrCam', () => {
            if (typeof global.openQrModal === 'function') global.openQrModal(1);
        });
        bindClickIfUnbound('btnWizardOpenVdoNinja', () => {
            if (typeof global.openVdoNinjaModal === 'function') global.openVdoNinjaModal();
        });
        bindClickIfUnbound('btnWizardToggleWebcam', () => {
            Promise.resolve(typeof global.toggleWebcam === 'function' && global.toggleWebcam())
                .finally(() => evaluatePreflightChecks());
        });
        bindClickIfUnbound('btnWizardTogglePcMic', () => {
            Promise.resolve(typeof global.toggleStudioPcMic === 'function' && global.toggleStudioPcMic())
                .finally(() => evaluatePreflightChecks());
        });

        for (let step = 1; step <= 5; step += 1) {
            bindClickIfUnbound(`wizardStepTab_${step}`, () => goToWizardStep(step));
        }
    }

    const StudioAssist = {
        evaluatePreflightChecks,
        openPrepWizard,
        closePrepWizard,
        goToWizardStep,
        nextWizardStep,
        prevWizardStep,
        saveWizardPaymentAccount,
        pinWizardProduct,
        completeWizardAndStartBroadcast,
        onRehearsalStateChange,
        isWizardSessionCompleted: () => wizardSessionCompleted,
        getWizardState,
        getLatestPreflight: () => latestPreflightResult,
        getClientMediaSignals,
        applyScenePreset,
        loadScenePresets,
        openScenePresetPopover,
        closeScenePresetPopover,
        toggleScenePresetPopover,
        resetSceneSelectionUI,
        clearAllOverlaysAndScene
    };

    global.StudioAssist = StudioAssist;
    Object.assign(global, {
        evaluatePreflightChecks,
        openPrepWizard,
        closePrepWizard,
        applyScenePreset,
        loadScenePresets,
        openScenePresetPopover,
        closeScenePresetPopover,
        toggleScenePresetPopover,
        resetSceneSelectionUI,
        clearAllOverlaysAndScene
    });

    // 즉시 또는 DOMContentLoaded 시 가드 설치 (unified_studio_obs.js 로드 순서 무관 보호)
    installBroadcastStartGuard();

    document.addEventListener('DOMContentLoaded', () => {
        installBroadcastStartGuard();
        bindWizardDomEvents();
        bindScenePopoverEvents();
        evaluatePreflightChecks();
        loadScenePresets();
        syncWizardPollTimer();
    });
})(window);
