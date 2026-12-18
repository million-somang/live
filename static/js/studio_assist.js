/**
 * 골라방 LIVE — R1 방송 전 1분 자동 점검(Pre-flight Check) & R2 장면(Scene) 원클릭 프리셋 엔진
 * - R1: GET /api/studio/preflight 연동, #preflightCheckCard 4개 항목 상태 렌더링
 * - R1: #preflightPaymentModal 1클릭 계좌 저장 (POST /api/studio/preflight/payment-account)
 * - R1: 방송 시작 가드 (startSimulcastDirectRtmp 등 5개 함수 래핑 + 재적용 바이패스 + #preflightWarningModal 강제 시작)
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
        if (!videoEl || videoEl.style.display === 'none') return false;
        if (videoEl.readyState < 2 || !(videoEl.videoWidth > 0)) return false;
        const stream = videoEl.srcObject;
        if (!stream || typeof stream.getVideoTracks !== 'function') return false;
        return stream.getVideoTracks().some((t) => t && t.readyState === 'live');
    }

    // ------------------------------------------------------------------
    // 1. R1: 방송 전 1분 자동 점검 (Pre-flight Check)
    // ------------------------------------------------------------------
    let latestPreflightResult = null;
    let pendingBroadcastStartCallback = null;
    let preflightPollTimer = null;

    function getClientMediaSignals() {
        const monVid = document.getElementById('monitorVideo');
        const mv1Vid = document.getElementById('cam1MultiviewVideo');
        const mv2Vid = document.getElementById('cam2MultiviewVideo');
        const vdoIframe = document.getElementById('monitorVdoIframe');

        const camActive = Boolean(
            hasLiveVideoElement(monVid)
            || hasLiveVideoElement(mv1Vid)
            || hasLiveVideoElement(mv2Vid)
            || (vdoIframe && vdoIframe.style.display !== 'none' && Boolean(vdoIframe.getAttribute('src')))
        );

        let tel = null;
        if (typeof global.getStudioTelemetryState === 'function') {
            tel = global.getStudioTelemetryState();
        }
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

    function navigateToPreflightFix(checkIdOrTarget) {
        const key = String(checkIdOrTarget || '');
        if (key === 'camera' || key === 'video') {
            if (typeof global.switchTab === 'function') global.switchTab('tab-screen');
            if (typeof global.switchYtSubTab === 'function') global.switchYtSubTab('yt-subtab-video');
            document.getElementById('btnWebcam')?.focus();
        } else if (key === 'mic' || key === 'audio') {
            if (typeof global.switchTab === 'function') global.switchTab('tab-screen');
            if (typeof global.switchYtSubTab === 'function') global.switchYtSubTab('yt-subtab-audio');
            document.getElementById('btnStudioPcMic')?.focus();
        } else if (key === 'pinned_product' || key === 'product') {
            if (typeof global.switchTab === 'function') global.switchTab('tab-widgets');
            document.getElementById('productSelect')?.focus();
        } else if (key === 'payment_account' || key === 'payment') {
            openPreflightPaymentModal();
        }
    }

    function renderPreflightCard(pfData) {
        if (!pfData) return;
        latestPreflightResult = pfData;

        const summaryBadge = document.getElementById('pfOverallBadge')
            || document.querySelector('[data-pf-summary-badge="true"]');
        if (summaryBadge) {
            const readyCount = Number(pfData.ready_count ?? 0);
            const totalCount = Number(pfData.total_count ?? 4);
            const missingCount = Math.max(0, totalCount - readyCount);
            if (pfData.all_ready) {
                summaryBadge.innerText = `${readyCount}/${totalCount} 준비 완료`;
                summaryBadge.classList.add('is-ready', 'ax-pf-badge-ok');
                summaryBadge.classList.remove('is-warn', 'ax-pf-badge-warn');
            } else {
                summaryBadge.innerText = `${missingCount}개 확인 필요`;
                summaryBadge.classList.add('is-warn', 'ax-pf-badge-warn');
                summaryBadge.classList.remove('is-ready', 'ax-pf-badge-ok');
            }
        }

        const checks = Array.isArray(pfData.checks) ? pfData.checks : [];
        const fixLabelMap = {
            camera: '카메라 열기',
            mic: '마이크 켜기',
            pinned_product: '상품 선택',
            payment_account: '계좌 설정'
        };

        checks.forEach((chk) => {
            const row = document.getElementById(`pfItem_${chk.id}`);
            if (!row) return;
            row.classList.toggle('is-ok', !!chk.ok);
            row.classList.toggle('is-fail', !chk.ok);

            const statusEl = row.querySelector('[data-pf-role="status"]');
            const msgEl = row.querySelector('[data-pf-role="message"]');
            const fixBtn = row.querySelector('[data-pf-role="fix-btn"]');

            if (statusEl) {
                statusEl.innerText = chk.ok ? '✅ 완료' : '⚠️ 확인 필요';
            }
            if (msgEl) {
                if (!chk.ok) {
                    const parts = [chk.cause, chk.resolution].filter(Boolean);
                    msgEl.innerText = parts.join(' ');
                    msgEl.style.display = 'block';
                } else if (chk.warning) {
                    msgEl.innerText = `⚠️ ${chk.warning}`;
                    msgEl.style.display = 'block';
                } else {
                    msgEl.innerText = '';
                    msgEl.style.display = 'none';
                }
            }
            if (fixBtn) {
                fixBtn.innerText = fixLabelMap[chk.id] || '설정하기';
                fixBtn.style.display = (!chk.ok || chk.id === 'payment_account') ? 'inline-flex' : 'none';
                fixBtn.onclick = () => navigateToPreflightFix(chk.id);
            }
        });
    }

    async function evaluatePreflightChecks(options = {}) {
        const sig = getClientMediaSignals();
        const qs = new URLSearchParams({
            client_cam: sig.client_cam,
            client_mic: sig.client_mic,
            client_mic_db: sig.client_mic_db
        }).toString();

        try {
            const res = await fetch(`/api/studio/preflight?${qs}`);
            if (!res.ok) return latestPreflightResult;
            const data = await res.json();
            renderPreflightCard(data);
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
        }
    }

    // ------------------------------------------------------------------
    // 2. R1: 입금 계좌 설정 모달 (#preflightPaymentModal)
    // ------------------------------------------------------------------
    function openPreflightPaymentModal() {
        const modal = document.getElementById('preflightPaymentModal');
        if (modal) modal.style.display = 'flex';
        const bankInp = document.getElementById('pfBankNameInput');
        if (bankInp) setTimeout(() => bankInp.focus(), 40);
    }

    function closePreflightPaymentModal() {
        const modal = document.getElementById('preflightPaymentModal');
        if (modal) modal.style.display = 'none';
    }

    async function savePreflightPaymentAccount(ev) {
        if (ev) ev.preventDefault();
        const bankInp = document.getElementById('pfBankNameInput');
        const numInp = document.getElementById('pfAccountNumberInput');
        const holderInp = document.getElementById('pfAccountHolderInput');
        const guideInp = document.getElementById('pfGuideTextInput');
        const btn = document.getElementById('btnSavePreflightPayment');

        const bankName = bankInp ? bankInp.value.trim() : '';
        const accountNumber = numInp ? numInp.value.trim() : '';
        const accountHolder = holderInp ? holderInp.value.trim() : '';
        const guideText = guideInp ? guideInp.value.trim() : '';

        if (!bankName || bankName.length < 2) {
            toast('은행명을 2글자 이상 입력해 주세요.');
            if (bankInp) bankInp.focus();
            return;
        }
        if (accountNumber.replace(/\D/g, '').length < 6) {
            toast('계좌번호(숫자 6자리 이상)를 정확히 입력해 주세요.');
            if (numInp) numInp.focus();
            return;
        }
        if (!accountHolder) {
            toast('예금주명을 입력해 주세요.');
            if (holderInp) holderInp.focus();
            return;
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
                return;
            }
            if (data.preflight) {
                renderPreflightCard(data.preflight);
            } else {
                await evaluatePreflightChecks();
            }
            closePreflightPaymentModal();
            toast('💳 결제/입금 계좌 정보가 저장되었습니다.');
        } catch (e) {
            toast('계좌 저장 통신 오류: ' + e.message);
        } finally {
            if (btn) {
                btn.disabled = false;
                btn.innerText = '💾 계좌 저장 후 재점검';
            }
        }
    }

    // ------------------------------------------------------------------
    // 3. R1: 방송 시작 전 가드 (#preflightWarningModal)
    // ------------------------------------------------------------------
    function openPreflightWarningModal(pfData, proceedCallback) {
        pendingBroadcastStartCallback = proceedCallback;
        const modal = document.getElementById('preflightWarningModal');
        const listEl = document.getElementById('preflightWarningList');

        const checks = Array.isArray(pfData && pfData.checks) ? pfData.checks : [];
        const failed = checks.filter((c) => !c.ok);

        if (listEl) {
            if (!listEl.dataset.pfDelegated) {
                listEl.dataset.pfDelegated = '1';
                listEl.addEventListener('click', (ev) => {
                    const btn = ev.target && ev.target.closest ? ev.target.closest('[data-pf-fix-id]') : null;
                    if (!btn) return;
                    const fixId = btn.getAttribute('data-pf-fix-id') || '';
                    closePreflightWarningModal();
                    if (fixId) navigateToPreflightFix(fixId);
                });
            }
            if (failed.length === 0) {
                listEl.innerHTML = '<div style="font-size:0.82rem; color:#475569;">점검 상태를 다시 확인해 주세요.</div>';
            } else {
                listEl.innerHTML = failed.map((c) => `
                    <div class="ax-pf-warn-row" style="padding:10px 12px; border:1px solid #fecaca; background:#fff1f2; border-radius:10px; display:flex; justify-content:space-between; align-items:flex-start; gap:10px;">
                        <div style="min-width:0; flex:1;">
                            <div style="font-size:0.84rem; font-weight:800; color:#be123c;">⚠️ ${escapeHtml(c.label || '')}</div>
                            <div style="font-size:0.76rem; color:#0f172a; margin-top:3px;">${escapeHtml(c.cause || '')}</div>
                            <div style="font-size:0.74rem; color:#475569; margin-top:2px;">해결 방법: ${escapeHtml(c.resolution || '')}</div>
                        </div>
                        <button type="button" class="btn-guide-mini" data-pf-fix-id="${escapeHtml(c.id)}">해결하기</button>
                    </div>
                `).join('');
            }
        }

        if (modal) {
            modal.style.display = 'flex';
        }
    }

    function closePreflightWarningModal() {
        const modal = document.getElementById('preflightWarningModal');
        if (modal) modal.style.display = 'none';
    }

    function goToFirstPreflightFix() {
        const checks = Array.isArray(latestPreflightResult && latestPreflightResult.checks) ? latestPreflightResult.checks : [];
        const firstFailed = checks.find((c) => !c.ok);
        closePreflightWarningModal();
        pendingBroadcastStartCallback = null;
        if (firstFailed) {
            navigateToPreflightFix(firstFailed.id);
        }
    }

    function forceStartBroadcastBypassPreflight() {
        const cb = pendingBroadcastStartCallback;
        pendingBroadcastStartCallback = null;
        closePreflightWarningModal();
        if (typeof cb === 'function') {
            return cb();
        }
        return null;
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
                if (pf && pf.all_ready === true) {
                    return origFn.apply(this, args);
                }

                openPreflightWarningModal(pf, () => origFn.apply(this, args));
                return null;
            };
            wrapped.__preflightGuarded = true;
            wrapped.__originalFn = origFn;
            global[fnName] = wrapped;
        });
    }

    // ------------------------------------------------------------------
    // 4. R2: 장면(Scene) 원클릭 프리셋
    // ------------------------------------------------------------------
    let activeSceneId = '';

    function syncSceneButtonsUI(sceneId, sceneLabel) {
        activeSceneId = String(sceneId || '');
        document.querySelectorAll('#scenePresetBar [data-scene-id], .ax-scene-btn[data-scene-id]').forEach((btn) => {
            const isMatch = btn.getAttribute('data-scene-id') === activeSceneId;
            btn.classList.toggle('active', isMatch);
            btn.setAttribute('aria-pressed', isMatch ? 'true' : 'false');
        });
        const badge = document.getElementById('activeSceneBadge');
        if (badge) {
            badge.innerText = sceneLabel ? `🎬 ${sceneLabel}` : '🎬 기본 화면';
        }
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
            syncSceneButtonsUI(targetId, label);
            syncMirroredStudioControlsFromScene(data);
            broadcastSceneSyncToOverlay(data);
            toast(`🎬 장면 전환: [${label}] 프리셋이 적용되었습니다.`);
            return data;
        } catch (e) {
            toast('장면 프리셋 전환 오류: ' + e.message);
            return null;
        }
    }

    // ------------------------------------------------------------------
    // 5. 초기화 & 전역 API 노출
    // ------------------------------------------------------------------
    const StudioAssist = {
        evaluatePreflightChecks,
        navigateToPreflightFix,
        openPreflightPaymentModal,
        closePreflightPaymentModal,
        savePreflightPaymentAccount,
        openPreflightWarningModal,
        closePreflightWarningModal,
        goToFirstPreflightFix,
        forceStartBroadcastBypassPreflight,
        applyScenePreset,
        loadScenePresets,
        getLatestPreflight: () => latestPreflightResult
    };

    global.StudioAssist = StudioAssist;
    Object.assign(global, {
        evaluatePreflightChecks,
        openPreflightPaymentModal,
        closePreflightPaymentModal,
        savePreflightPaymentAccount,
        closePreflightWarningModal,
        goToFirstPreflightFix,
        forceStartBroadcastBypassPreflight,
        applyScenePreset,
        loadScenePresets
    });

    // 즉시 또는 DOMContentLoaded 시 가드 설치 (unified_studio_obs.js 로드 순서 무관 보호)
    installBroadcastStartGuard();

    document.addEventListener('DOMContentLoaded', () => {
        installBroadcastStartGuard();

        const paymentForm = document.getElementById('preflightPaymentForm');
        if (paymentForm && !paymentForm.dataset.assistBound) {
            paymentForm.dataset.assistBound = '1';
            paymentForm.addEventListener('submit', savePreflightPaymentAccount);
        }

        const btnRefresh = document.getElementById('btnRefreshPreflight');
        if (btnRefresh && !btnRefresh.dataset.assistBound) {
            btnRefresh.dataset.assistBound = '1';
            btnRefresh.addEventListener('click', () => evaluatePreflightChecks({ showToast: true }));
        }

        evaluatePreflightChecks();
        loadScenePresets();

        if (!preflightPollTimer) {
            preflightPollTimer = setInterval(() => {
                evaluatePreflightChecks();
            }, 4000);
        }
    });
})(window);
