/**
 * Live Bridge — 통합 스튜디오 우측 OBS 스튜디오 모듈
 * - 실시간 송출 미리보기 스케일링·해상도·비율·배경·미러링
 * - 2대 카메라 스위처(CAM 1 / CAM 2, 단독/작은창/상하/좌우), PC 웹캠, 무선 폰카메라, VDO.Ninja, 화면 공유
 * - 상품 선택·화면 고정(applyPinProduct 단일화)·재고 카드·특가 타이머·상단 자막·디자인/로고/이미지
 * - 유튜브/틱톡/인스타 RTMP 동시 송출, 자동 브릿지, 48kHz 마이크/모니터링, 영상·음성 정밀 진단, 새 방송/이전 기록 모달
 */
(function (global) {
    'use strict';

    const tKey = (k) => (typeof global.obsTenantStorageKey === 'function' ? global.obsTenantStorageKey(k) : k);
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

    function getObsBase() {
        if (global.StudioCommon && typeof global.StudioCommon.getObsBaseUrl === 'function') {
            const b = String(global.StudioCommon.getObsBaseUrl() || '').replace(/\/+$/, '');
            if (b) return b;
        }
        if (typeof global.__OBS_BASE_URL__ === 'string' && global.__OBS_BASE_URL__) {
            return global.__OBS_BASE_URL__.replace(/\/+$/, '');
        }
        if (typeof document !== 'undefined' && typeof document.querySelector === 'function') {
            const meta = document.querySelector('meta[name="obs-base-url"]');
            if (meta) {
                const c = String(meta.getAttribute('content') || '').trim().replace(/\/+$/, '');
                if (c) return c;
            }
        }
        const pathname = (global.location && global.location.pathname) ? String(global.location.pathname) : '';
        const m = pathname.match(/^\/([^/]+)\/obs(?:\/|$)/i);
        return m ? `/${m[1]}/obs` : '';
    }

    function obsUrl(path) {
        const raw = String(path || '').trim();
        if (!raw) return '';
        if (/^(?:https?:)?\/\//i.test(raw) || raw.startsWith('data:') || raw.startsWith('blob:')) {
            return raw;
        }
        const cleanPath = raw.startsWith('/') ? raw : `/${raw}`;
        const base = getObsBase();
        if (base && (cleanPath === base || cleanPath.startsWith(base + '/'))) {
            return cleanPath;
        }
        if (global.StudioCommon && typeof global.StudioCommon.obsUrl === 'function') {
            const viaCommon = global.StudioCommon.obsUrl(cleanPath);
            if (viaCommon && viaCommon !== cleanPath) return viaCommon;
        }
        if (!base) return cleanPath;
        if (cleanPath.startsWith('/overlay/obs')) {
            return `${base}/overlay${cleanPath.slice('/overlay/obs'.length)}`;
        }
        return `${base}${cleanPath}`;
    }

    function getObsCsrfToken() {
        if (global.StudioCommon && typeof global.StudioCommon.getCsrfToken === 'function') {
            return global.StudioCommon.getCsrfToken();
        }
        if (typeof global.__CSRF_TOKEN__ === 'string' && global.__CSRF_TOKEN__) {
            return global.__CSRF_TOKEN__.trim();
        }
        if (typeof document !== 'undefined' && typeof document.querySelector === 'function') {
            const meta = document.querySelector('meta[name="csrf-token"]');
            if (meta) return String(meta.getAttribute('content') || '').trim();
        }
        return '';
    }

    async function safeFetchJson(url, options) {
        const targetUrl = obsUrl(url);
        const opts = Object.assign({}, options || {});
        const timeoutMs = Number(opts.timeoutMs || 0);
        delete opts.timeoutMs;
        let ctrl = null;
        let timerId = null;
        if (timeoutMs > 0 && !opts.signal && typeof AbortController !== 'undefined') {
            ctrl = new AbortController();
            opts.signal = ctrl.signal;
            timerId = setTimeout(() => { try { ctrl.abort(); } catch (e) {} }, timeoutMs);
        }
        try {
            if (global.StudioCommon && typeof global.StudioCommon.studioFetchJson === 'function') {
                return await global.StudioCommon.studioFetchJson(targetUrl, opts);
            }
            const res = await global.fetch(targetUrl, opts);
            const ct = (res.headers && typeof res.headers.get === 'function' ? (res.headers.get('content-type') || '') : '').toLowerCase();
            let data = null;
            if (ct.includes('application/json')) {
                try {
                    data = await res.json();
                } catch (e) {
                    data = { status: 'error', message: `서버 응답 JSON 파싱 오류 (${res.status || 0})` };
                }
            } else {
                let text = '';
                try {
                    text = await res.text();
                } catch (e2) {
                    text = '';
                }
                if (text) {
                    try {
                        data = JSON.parse(text);
                    } catch (e3) {
                        const trimmed = text.trim();
                        data = {
                            status: 'error',
                            message: trimmed.startsWith('<') ? `서버 오류 (${res.status || 0})` : trimmed.slice(0, 200)
                        };
                    }
                }
            }
            return {
                ok: res.ok,
                status: res.status,
                res: res,
                data: (data && typeof data === 'object') ? data : {}
            };
        } finally {
            if (timerId) clearTimeout(timerId);
        }
    }

    function resolveCameraUrl(rawUrl, camSlot) {
        if (typeof global.resolveStudioCameraUrl === 'function' && global.resolveStudioCameraUrl !== resolveCameraUrl) {
            const resolved = global.resolveStudioCameraUrl(rawUrl, camSlot);
            return obsUrl(resolved);
        }
        const url = String(rawUrl || '').trim();
        if (!url) return '';
        if (/^(?:https?:)?\/\//i.test(url) || url.startsWith('data:') || url.startsWith('blob:')) {
            return url;
        }
        return obsUrl(url);
    }
    if (typeof global.resolveStudioCameraUrl !== 'function') {
        global.resolveStudioCameraUrl = resolveCameraUrl;
    }

    function isSubWindowRole() {
        return Boolean(global.UnifiedStudio && global.UnifiedStudio.isWindowSubRole);
    }

    function escapeStudioHtml(str) {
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

    // ------------------------------------------------------------------
    // 1. 실시간 송출 미리보기 뷰포트 리사이징 & 비율/해상도
    // ------------------------------------------------------------------
    let screenStream = null;
    let webcamStream = null;
    let isMobileActive = false;
    let isMirrored = false;
    let currentBgMode = 'transparent';
    let currentAspectRatio = '9:16';
    let currentResW = 720;
    let currentResH = 1280;

    function syncViewportBoxFit(box) {
        if (!box || !currentResW || !currentResH) return;
        const targetRatio = currentResW / currentResH;
        const ratioStr = `${currentResW} / ${currentResH}`;
        if (box.style.aspectRatio !== ratioStr) {
            box.style.aspectRatio = ratioStr;
        }
        box.style.maxWidth = '100%';
        box.style.maxHeight = '100%';

        const wrapper = box.parentElement;
        let fitByHeight = currentResW < currentResH;
        if (wrapper && wrapper.clientWidth > 0 && wrapper.clientHeight > 0) {
            const ws = global.getComputedStyle ? global.getComputedStyle(wrapper) : null;
            const padX = ws ? (parseFloat(ws.paddingLeft || '0') + parseFloat(ws.paddingRight || '0')) : 0;
            const padY = ws ? (parseFloat(ws.paddingTop || '0') + parseFloat(ws.paddingBottom || '0')) : 0;
            const availW = Math.max(1, wrapper.clientWidth - padX);
            const availH = Math.max(1, wrapper.clientHeight - padY);
            fitByHeight = (availW / availH) >= targetRatio;
        }

        if (fitByHeight) {
            if (box.style.height !== '100%') box.style.height = '100%';
            if (box.style.width !== 'auto') box.style.width = 'auto';
        } else {
            if (box.style.width !== '100%') box.style.width = '100%';
            if (box.style.height !== 'auto') box.style.height = 'auto';
        }
    }

    function resizeMonitorViewport() {
        const box = document.getElementById('viewportBox');
        const iframe = document.getElementById('overlayIframe');
        if (!box || !iframe) return;
        syncViewportBoxFit(box);
        const boxW = box.clientWidth;
        const boxH = box.clientHeight;
        if (!boxW || !boxH || !currentResW || !currentResH) return;

        const scaleW = boxW / currentResW;
        const scaleH = boxH / currentResH;
        const scale = Math.min(scaleW, scaleH);

        iframe.style.width = currentResW + 'px';
        iframe.style.height = currentResH + 'px';
        iframe.style.transform = `scale(${scale})`;
        iframe.style.transformOrigin = 'top left';

        const scaledW = currentResW * scale;
        const scaledH = currentResH * scale;
        const leftOffset = Math.max(0, (boxW - scaledW) / 2);
        const topOffset = Math.max(0, (boxH - scaledH) / 2);
        iframe.style.left = leftOffset + 'px';
        iframe.style.top = topOffset + 'px';
    }

    let monitorResizeObserver = null;
    function setupMonitorObserver() {
        const box = document.getElementById('viewportBox');
        if (!box || typeof ResizeObserver === 'undefined') return;
        if (monitorResizeObserver) monitorResizeObserver.disconnect();
        monitorResizeObserver = new ResizeObserver(() => {
            resizeMonitorViewport();
        });
        monitorResizeObserver.observe(box);
        if (box.parentElement) {
            monitorResizeObserver.observe(box.parentElement);
        }
    }

    global.addEventListener('resize', resizeMonitorViewport);
    global.addEventListener('load', () => {
        setupMonitorObserver();
        resizeMonitorViewport();
    });

    function onAspectRatioChange(ratio) {
        currentAspectRatio = ratio;
        const presetSelect = document.getElementById('resolutionPresetSelect');
        const customRow = document.getElementById('customResRow');
        if (ratio === '16:9') {
            if (presetSelect) presetSelect.value = '1280x720';
            currentResW = 1280;
            currentResH = 720;
            if (customRow) customRow.style.display = 'none';
        } else if (ratio === '9:16') {
            if (presetSelect) presetSelect.value = '720x1280';
            currentResW = 720;
            currentResH = 1280;
            if (customRow) customRow.style.display = 'none';
        } else if (ratio === '1:1') {
            if (presetSelect) presetSelect.value = '1080x1080';
            currentResW = 1080;
            currentResH = 1080;
            if (customRow) customRow.style.display = 'none';
        } else if (ratio === '4:3') {
            if (presetSelect) presetSelect.value = '1440x1080';
            currentResW = 1440;
            currentResH = 1080;
            if (customRow) customRow.style.display = 'none';
        } else if (ratio === 'custom') {
            if (presetSelect) presetSelect.value = 'custom';
            if (customRow) customRow.style.display = 'flex';
        }
        updateMonitorViewportRatio();
        saveWidgetSettings();
    }

    function onResolutionPresetChange(val) {
        const customRow = document.getElementById('customResRow');
        const aspectSelect = document.getElementById('aspectRatioSelect');
        if (val === 'custom') {
            if (customRow) customRow.style.display = 'flex';
            if (aspectSelect) aspectSelect.value = 'custom';
            currentAspectRatio = 'custom';
            return;
        }
        if (customRow) customRow.style.display = 'none';
        const parts = String(val || '').split('x');
        if (parts.length === 2) {
            currentResW = parseInt(parts[0], 10);
            currentResH = parseInt(parts[1], 10);
            if ((currentResW === 1920 && currentResH === 1080) || (currentResW === 1280 && currentResH === 720)) {
                currentAspectRatio = '16:9';
            } else if ((currentResW === 1080 && currentResH === 1920) || (currentResW === 720 && currentResH === 1280)) {
                currentAspectRatio = '9:16';
            } else if (currentResW === 1080 && currentResH === 1080) {
                currentAspectRatio = '1:1';
            } else if (currentResW === 1440 && currentResH === 1080) {
                currentAspectRatio = '4:3';
            }
            if (aspectSelect) aspectSelect.value = currentAspectRatio;
        }
        updateMonitorViewportRatio();
        saveWidgetSettings();
    }

    function applyCustomResolution() {
        const wInput = document.getElementById('inputResW');
        const hInput = document.getElementById('inputResH');
        const w = parseInt(wInput ? wInput.value : '0', 10);
        const h = parseInt(hInput ? hInput.value : '0', 10);
        if (!w || !h || w < 320 || h < 320) {
            toast('너비와 높이는 최소 320px 이상이어야 합니다.');
            return;
        }
        currentResW = w;
        currentResH = h;
        currentAspectRatio = 'custom';
        const aspectSel = document.getElementById('aspectRatioSelect');
        const presetSel = document.getElementById('resolutionPresetSelect');
        if (aspectSel) aspectSel.value = 'custom';
        if (presetSel) presetSel.value = 'custom';
        updateMonitorViewportRatio();
        saveWidgetSettings();
        toast(`해상도가 ${w} × ${h} 으로 적용되었습니다.`);
    }

    function updateMonitorViewportRatio() {
        const box = document.getElementById('viewportBox');
        const tag = document.getElementById('monitorAspectTag');
        const badge = document.getElementById('currentResBadge');
        const obsW = document.getElementById('obsGuideW');
        const obsH = document.getElementById('obsGuideH');

        const label = `${currentResW} × ${currentResH} (${currentAspectRatio})`;
        if (tag) tag.innerText = label;
        if (badge) badge.innerText = label;
        if (obsW) obsW.innerText = currentResW;
        if (obsH) obsH.innerText = currentResH;

        if (box) {
            syncViewportBoxFit(box);
        }
        resizeMonitorViewport();
        requestAnimationFrame(resizeMonitorViewport);
    }

    // ------------------------------------------------------------------
    // 2. 4대 탭 & 중앙 제어 모달(#studioControlModal) & 5단 서브탭 전환
    // ------------------------------------------------------------------
    function openStudioControlModal() {
        if (global.innerWidth <= 1279) {
            const panelObs = document.getElementById('panelObsStudio');
            if (panelObs && !panelObs.classList.contains('mobile-active') && typeof global.switchMobilePane === 'function') {
                global.switchMobilePane('obs');
            }
        }
        const modal = document.getElementById('studioControlModal');
        if (!modal) return;
        modal.style.display = 'flex';
        modal.setAttribute('aria-hidden', 'false');
    }

    function closeStudioControlModal() {
        const modal = document.getElementById('studioControlModal');
        if (modal) {
            modal.style.display = 'none';
            modal.setAttribute('aria-hidden', 'true');
        }
        document.querySelectorAll('.studio-tabs .tab-btn').forEach((b) => b.classList.remove('active'));
        document.querySelectorAll('#panelObsStudio .tab-content').forEach((c) => c.classList.remove('active'));
    }

    function switchTab(tabId) {
        if (tabId === 'tab-style') tabId = 'tab-ticker';
        if (!tabId || !document.getElementById(tabId)) tabId = 'tab-screen';
        openStudioControlModal();

        const modalScroll = document.querySelector('#studioControlModal .obs-tab-scroll');
        if (modalScroll) modalScroll.scrollTop = 0;

        document.querySelectorAll('.studio-tabs .tab-btn').forEach((b) => {
            b.classList.remove('active');
            const attrTab = b.getAttribute('data-studio-tab');
            const onclickStr = b.getAttribute('onclick') || '';
            if (attrTab === tabId || onclickStr.includes(tabId)) {
                b.classList.add('active');
            }
        });
        document.querySelectorAll('#panelObsStudio .tab-content').forEach((c) => c.classList.remove('active'));
        const targetContent = document.getElementById(tabId);
        if (targetContent) targetContent.classList.add('active');
    }

    function switchYtSubTab(subTabId, btnEl) {
        document.querySelectorAll('#tab-screen .yt-subtab-btn').forEach((b) => b.classList.remove('active'));
        document.querySelectorAll('#tab-screen .yt-subtab-panel').forEach((p) => p.classList.remove('active'));
        const targetPanel = document.getElementById(subTabId);
        if (targetPanel) targetPanel.classList.add('active');
        const activeBtn = btnEl || document.querySelector(`#tab-screen .yt-subtab-btn[data-subtab="${subTabId}"]`);
        if (activeBtn) activeBtn.classList.add('active');
        try {
            localStorage.setItem(tKey('obs_studio_yt_subtab'), subTabId);
        } catch (e) {}
    }

    // ------------------------------------------------------------------
    // 3. 실제 화면 공유 / PC 웹캠 / 스마트폰 카메라 (모바일 미지원 가드 포함)
    // ------------------------------------------------------------------
    async function startScreenShare() {
        if (!navigator.mediaDevices || typeof navigator.mediaDevices.getDisplayMedia !== 'function') {
            toast('현재 브라우저에서는 화면 공유 기능을 지원하지 않습니다. 카메라 연결을 이용해 주세요.');
            return;
        }
        try {
            screenStream = await navigator.mediaDevices.getDisplayMedia({
                video: {
                    cursor: 'always',
                    displaySurface: 'window',
                    frameRate: { ideal: 30, max: 60 }
                },
                audio: {
                    echoCancellation: false,
                    noiseSuppression: false,
                    autoGainControl: false
                },
                systemAudio: 'include'
            });

            const video = document.getElementById('monitorVideo');
            const img = document.getElementById('monitorStreamImg');
            const vdoIframe = document.getElementById('monitorVdoIframe');
            const btnStart = document.getElementById('btnScreenShare');
            const btnStop = document.getElementById('btnStopScreen');

            if (video) {
                video.srcObject = screenStream;
                video.style.display = 'block';
            }
            if (img) img.style.display = 'none';
            if (vdoIframe) vdoIframe.style.display = 'none';
            if (btnStart) btnStart.style.display = 'none';
            if (btnStop) btnStop.style.display = 'inline-flex';

            if (screenStream.getAudioTracks && screenStream.getAudioTracks().length > 0) {
                connectExternalAudioStreamToRtmp(screenStream, '화면/VDO.Ninja 오디오');
            }
            changeBgMode('screen');
            hideAllOverlaysForCleanCameraStart();
            syncChannel.postMessage({ type: 'SCREEN_SHARE_ACTIVE', active: true });

            const vTracks = screenStream.getVideoTracks();
            if (vTracks && vTracks[0]) {
                vTracks[0].onended = () => stopScreenShare();
            }

            const hasAudio = screenStream.getAudioTracks && screenStream.getAudioTracks().length > 0;
            toast(hasAudio ? '✅ 화면 + 48kHz 오디오 동시 캡처가 연결되었습니다.' : '✅ PC/OBS 실제 화면 캡처가 연결되었습니다.');
        } catch (err) {
            console.warn('화면 캡처 취소/실패:', err);
            if (err && err.name !== 'AbortError' && err.name !== 'NotAllowedError') {
                toast('화면 공유 시작 실패: ' + err.message);
            }
        }
    }

    function stopScreenShare() {
        if (screenStream) {
            screenStream.getTracks().forEach((track) => track.stop());
            screenStream = null;
        }
        const video = document.getElementById('monitorVideo');
        if (video) {
            video.srcObject = null;
            video.style.display = 'none';
        }
        const btnStart = document.getElementById('btnScreenShare');
        const btnStop = document.getElementById('btnStopScreen');
        if (btnStart) btnStart.style.display = 'inline-flex';
        if (btnStop) btnStop.style.display = 'none';

        changeBgMode('transparent');
        syncChannel.postMessage({ type: 'SCREEN_SHARE_ACTIVE', active: false });
        toast('화면 캡처가 중지되었습니다.');
    }

    async function toggleWebcam() {
        const btn = document.getElementById('btnWebcam');
        const video = document.getElementById('monitorVideo');
        const img = document.getElementById('monitorStreamImg');

        if (webcamStream) {
            webcamStream.getTracks().forEach((t) => t.stop());
            webcamStream = null;
            if (video) {
                video.srcObject = null;
                video.style.display = 'none';
            }
            if (btn) {
                btn.classList.remove('active');
                btn.innerHTML = '<span>💻 PC 웹캠 켜기</span>';
            }
            changeBgMode('transparent');
            syncChannel.postMessage({ type: 'WEBCAM_TOGGLE', active: false });
        } else {
            if (!navigator.mediaDevices || typeof navigator.mediaDevices.getUserMedia !== 'function') {
                toast('현재 브라우저에서 웹캠 접근을 지원하지 않습니다.');
                return;
            }
            try {
                webcamStream = await navigator.mediaDevices.getUserMedia({ video: { width: 1280, height: 720 }, audio: false });
                if (video) {
                    video.srcObject = webcamStream;
                    video.style.display = 'block';
                }
                if (img) img.style.display = 'none';
                if (btn) {
                    btn.classList.add('active');
                    btn.innerHTML = '<span>💻 PC 웹캠 끄기</span>';
                }
                changeBgMode('screen');
                hideAllOverlaysForCleanCameraStart();
                syncChannel.postMessage({ type: 'WEBCAM_TOGGLE', active: true });
                toast('📷 PC 웹캠이 켜졌습니다.');
            } catch (e) {
                toast('웹캠 접근 권한을 확인해 주세요: ' + e.message);
            }
        }
    }

    // ------------------------------------------------------------------
    // 4. 스마트폰 무선 카메라 + WebRTC P2P + 2대 카메라 스위처
    // ------------------------------------------------------------------
    function _normalizeStudioCodecPref(val) {
        const v = String(val || '').trim().toLowerCase();
        return (v === 'h264' || v === 'auto' || v === 'vp8' || v === 'vp9') ? v : 'vp8';
    }
    function _normalizeStudioVideoProfile(val) {
        const v = String(val || '').trim().toLowerCase();
        return (v === 'ultra_low_latency' || v === 'fps30_540p' || v === 'fps30_480p' || v === 'hd720') ? v : 'hd720';
    }
    const studioVideoProfileByCam = { 1: 'hd720', 2: 'hd720' };
    let studioWebRtcCodecPref = 'vp8';
    try {
        studioWebRtcCodecPref = _normalizeStudioCodecPref(localStorage.getItem('studio_webrtc_codec_pref') || 'vp8');
    } catch (e) {}

    let studioWebRtcPc = null;
    let studioWebRtcRetryTimer = null;
    let studioWebRtcAttempts = 0;
    const MAX_STUDIO_WEBRTC_ATTEMPTS = 4;
    let lastStudioWebRtcAutoRetryTs = 0;
    let userManuallyDisabledMobileCam = false;
    let cachedStudioIceServers = null;
    let cachedStudioIceTs = 0;
    let studioWebRtcStream = null;
    let studioWebRtcCamSlot = 1;
    let studioWebRtcStatsTimer = null;
    let studioWebRtcStatsEarlyTimer = null;
    let studioWebRtcStatsInFlight = false;
    let studioWebRtcLiveStats = null;
    let studioWebRtcLowLatencyMeta = { applied: false, playoutDelayHint: null, jitterBufferTarget: null, resets: 0 };
    let studioWebRtcHighJbStreak = 0;
    let studioWebRtcSevereJbStreak = 0;
    let studioWebRtcLastDriftRecoveryTs = 0;
    let studioWebRtcPrevJbDelaySec = 0;
    let studioWebRtcPrevJbEmitted = 0;
    let studioWebRtcPrevJbMinDelaySec = 0;
    let studioWebRtcPrevProcDelaySec = 0;
    let studioWebRtcPrevAssemblySec = 0;
    let studioWebRtcPrevAssembledFrames = 0;
    let studioSwitchOsdTimer = null;
    let studioSharpenSliderOsdTimer = null;
    let pendingCodecSwitch = null;
    let pendingVideoProfileSwitch = null;

    function showStudioSwitchCompleteOsd(title, detail = '', icon = '✅', durationMs = 1000) {
        const banner = document.getElementById('studioSwitchOsdBanner');
        if (!banner) return;
        const iconEl = document.getElementById('studioSwitchOsdIcon');
        const titleEl = document.getElementById('studioSwitchOsdTitle');
        const detailEl = document.getElementById('studioSwitchOsdDetail');
        if (iconEl) iconEl.innerText = icon || '✅';
        if (titleEl) titleEl.innerText = String(title || '전환 완료');
        if (detailEl) {
            const d = String(detail || '').trim();
            detailEl.innerText = d;
            detailEl.style.display = d ? '' : 'none';
        }
        if (studioSwitchOsdTimer) {
            clearTimeout(studioSwitchOsdTimer);
            studioSwitchOsdTimer = null;
        }
        banner.classList.add('is-visible');
        const ms = Math.max(400, Number(durationMs) || 1000);
        studioSwitchOsdTimer = setTimeout(() => {
            banner.classList.remove('is-visible');
            studioSwitchOsdTimer = null;
        }, ms);
    }
    global.showStudioSwitchCompleteOsd = showStudioSwitchCompleteOsd;

    function _matchesVideoProfileResolution(targetProfile, w, h) {
        const longSide = Math.max(Number(w || 0), Number(h || 0));
        if (longSide <= 0) return false;
        const p = String(targetProfile || 'hd720').trim().toLowerCase();
        if (p === 'hd720') return longSide >= 1100;
        if (p === 'fps30_540p') return longSide >= 880 && longSide <= 1050;
        if (p === 'fps30_480p' || p === 'ultra_low_latency') return longSide <= 880;
        return false;
    }

    function _checkPendingMediaSwitchesComplete(rxStats, txStats) {
        const now = Date.now();
        if (pendingCodecSwitch) {
            if ((now - pendingCodecSwitch.startedAt) > 15000) {
                pendingCodecSwitch = null;
            } else if (rxStats && rxStats.width > 0 && (rxStats.codec || Number(rxStats.fps || 0) > 0)) {
                const done = pendingCodecSwitch;
                pendingCodecSwitch = null;
                const codecDisp = rxStats.codec ? String(rxStats.codec).toUpperCase() : done.target.toUpperCase();
                const detail = `${rxStats.width}×${rxStats.height}${rxStats.transportDetail ? ' · ' + rxStats.transportDetail : ''}`;
                showStudioSwitchCompleteOsd(`${codecDisp} 코덱 전환 완료`, detail, '🎬', 1000);
            }
        }
        if (pendingVideoProfileSwitch) {
            const p = pendingVideoProfileSwitch;
            if ((now - p.startedAt) > 15000) {
                if (p.fallbackTimer) clearTimeout(p.fallbackTimer);
                pendingVideoProfileSwitch = null;
                return;
            }
            const rw = rxStats ? Number(rxStats.width || 0) : 0;
            const rh = rxStats ? Number(rxStats.height || 0) : 0;
            const tw = (txStats && txStats.fresh) ? Number(txStats.send_width || 0) : 0;
            const th = (txStats && txStats.fresh) ? Number(txStats.send_height || 0) : 0;
            let matchedW = 0, matchedH = 0, matchedFps = null;
            if (rw > 0 && _matchesVideoProfileResolution(p.target, rw, rh)) {
                matchedW = rw;
                matchedH = rh;
                matchedFps = (rxStats && typeof rxStats.fps === 'number') ? rxStats.fps : null;
            } else if (tw > 0 && _matchesVideoProfileResolution(p.target, tw, th)) {
                matchedW = tw;
                matchedH = th;
                matchedFps = (txStats && typeof txStats.send_fps === 'number') ? txStats.send_fps : null;
            }
            if (matchedW > 0 && matchedH > 0) {
                if (p.fallbackTimer) clearTimeout(p.fallbackTimer);
                pendingVideoProfileSwitch = null;
                const fpsTxt = matchedFps !== null ? ` · ${Number(matchedFps).toFixed(1)} FPS` : '';
                showStudioSwitchCompleteOsd(`${p.label} 전환 완료`, `실측 ${matchedW}×${matchedH}${fpsTxt}`, '⚡', 1000);
            }
        }
    }

    function _applyStudioLowLatencyReceiver(receiver) {
        if (!receiver) return { applied: false, playoutDelayHint: null, jitterBufferTarget: null };
        if (global.LiveBridgeWebRtcHelper && typeof global.LiveBridgeWebRtcHelper.applyLowLatencyReceiverHints === 'function') {
            return global.LiveBridgeWebRtcHelper.applyLowLatencyReceiverHints(receiver);
        }
        let playoutSet = false;
        let jitterSet = false;
        if ('playoutDelayHint' in receiver) {
            try { receiver.playoutDelayHint = 0; playoutSet = true; } catch (e) {}
        }
        if ('jitterBufferTarget' in receiver) {
            try { receiver.jitterBufferTarget = 0; jitterSet = true; } catch (e) {}
        }
        return {
            applied: Boolean(playoutSet || jitterSet),
            playoutDelayHint: playoutSet ? 0 : null,
            jitterBufferTarget: jitterSet ? 0 : null
        };
    }
    let studioWebRtcPrevFrames = 0;
    let studioWebRtcPrevBytes = 0;
    let studioWebRtcPrevPktsRecv = 0;
    let studioWebRtcPrevPktsLost = 0;
    let studioWebRtcPrevDecodeTime = 0;
    let studioWebRtcPrevDecodedForTime = 0;
    let studioWebRtcPrevStatsTs = 0;

    let studioRenderedFrameTs = [];
    let studioRenderedFps = null;
    let studioBeautyRenderedFrameTs = [];
    let studioBeautyRenderedFps = null;
    let studioBeautyLastFrameTs = 0;
    let studioRvfcReceiveToDisplayMs = null;
    let studioRvfcProcessingMs = null;
    let studioRvfcLatencySamples = [];
    let studioRvfcHandle = null;
    let studioRvfcVideoEl = null;

    function _resetBeautyRenderedFps() {
        studioBeautyRenderedFrameTs = [];
        studioBeautyRenderedFps = null;
        studioBeautyLastFrameTs = 0;
    }

    function _recordBeautyRenderedFrame(nowMs) {
        const ts = typeof nowMs === 'number' ? nowMs : Date.now();
        studioBeautyLastFrameTs = ts;
        studioBeautyRenderedFrameTs.push(ts);
        const cutoff = ts - 2000;
        while (studioBeautyRenderedFrameTs.length > 0 && studioBeautyRenderedFrameTs[0] < cutoff) {
            studioBeautyRenderedFrameTs.shift();
        }
        if (studioBeautyRenderedFrameTs.length >= 2) {
            const spanSec = (ts - studioBeautyRenderedFrameTs[0]) / 1000;
            if (spanSec >= 0.25) {
                studioBeautyRenderedFps = Math.round(((studioBeautyRenderedFrameTs.length - 1) / spanSec) * 10) / 10;
            }
        }
    }

    function _isBeautyPreviewCanvasVisible() {
        const previewCanvas = document.getElementById('monitorBeautyPreviewCanvas');
        return Boolean(previewCanvas && previewCanvas.style.display !== 'none');
    }

    function _getEffectiveRenderedFps() {
        if (_isBeautyPreviewCanvasVisible() && studioBeautyRenderedFps !== null && (Date.now() - studioBeautyLastFrameTs) < 2500) {
            return studioBeautyRenderedFps;
        }
        return studioRenderedFps;
    }

    function _isStudioControlModalOpen() {
        const modal = document.getElementById('studioControlModal');
        return Boolean(modal && modal.style.display !== 'none' && modal.getAttribute('aria-hidden') === 'false');
    }

    function _isRenderedFpsModalOccluded(rx) {
        return Boolean(
            rx
            && rx.mode === 'webrtc'
            && rx.fps !== null && rx.fps >= 20
            && rx.renderedFps !== null && rx.renderedFps < 15
            && Number(rx.framesDropped || 0) === 0
            && Number(rx.freezeCount || 0) === 0
            && !_isBeautyPreviewCanvasVisible()
            && _isStudioControlModalOpen()
        );
    }

    const studioHttpFallbackStats = { 1: null, 2: null };
    const studioHttpFallbackWindows = { 1: [], 2: [] };
    const studioHttpFallbackTotals = { 1: 0, 2: 0 };
    const studioSenderTelemetryByCam = { 1: null, 2: null };
    let studioPlatformRtmpStates = { youtube: {}, tiktok: {}, instagram: {} };
    let studioLastVideoDiag = null;
    const studioBrowserUploadWin = [];
    let studioRxRoll60 = [];
    let studioLastRollSampleTs = 0;
    let studioTelemetryRenderTimer = null;

    function _stopRenderedFpsMonitor() {
        if (studioRvfcHandle !== null && studioRvfcVideoEl && typeof studioRvfcVideoEl.cancelVideoFrameCallback === 'function') {
            try { studioRvfcVideoEl.cancelVideoFrameCallback(studioRvfcHandle); } catch (e) {}
        }
        studioRvfcHandle = null;
        studioRvfcVideoEl = null;
        studioRenderedFrameTs = [];
        studioRenderedFps = null;
        studioRvfcReceiveToDisplayMs = null;
        studioRvfcProcessingMs = null;
        studioRvfcLatencySamples = [];
    }

    function _ensureRenderedFpsMonitor(videoEl) {
        if (!videoEl || typeof videoEl.requestVideoFrameCallback !== 'function') return;
        if (studioRvfcVideoEl === videoEl && studioRvfcHandle !== null) return;
        _stopRenderedFpsMonitor();
        studioRvfcVideoEl = videoEl;
        const onFrame = (now, metadata) => {
            if (studioRvfcVideoEl !== videoEl) return;
            const nowMs = Date.now();
            studioRenderedFrameTs.push(nowMs);
            const cutoff = nowMs - 2000;
            while (studioRenderedFrameTs.length > 0 && studioRenderedFrameTs[0] < cutoff) {
                studioRenderedFrameTs.shift();
            }
            if (studioRenderedFrameTs.length >= 2) {
                const spanSec = (nowMs - studioRenderedFrameTs[0]) / 1000;
                if (spanSec >= 0.25) {
                    studioRenderedFps = Math.round(((studioRenderedFrameTs.length - 1) / spanSec) * 10) / 10;
                }
            }
            if (metadata && typeof metadata === 'object') {
                if (
                    typeof metadata.presentationTime === 'number'
                    && typeof metadata.receiveTime === 'number'
                    && metadata.receiveTime > 0
                    && Number.isFinite(metadata.presentationTime)
                    && Number.isFinite(metadata.receiveTime)
                ) {
                    const r2d = Math.max(0, Math.min(5000, metadata.presentationTime - metadata.receiveTime));
                    studioRvfcLatencySamples.push({ ts: nowMs, r2d: r2d });
                    while (studioRvfcLatencySamples.length > 0 && studioRvfcLatencySamples[0].ts < cutoff) {
                        studioRvfcLatencySamples.shift();
                    }
                    if (studioRvfcLatencySamples.length > 0) {
                        let sum = 0;
                        for (let i = 0; i < studioRvfcLatencySamples.length; i++) sum += studioRvfcLatencySamples[i].r2d;
                        studioRvfcReceiveToDisplayMs = Math.round((sum / studioRvfcLatencySamples.length) * 10) / 10;
                    }
                }
                if (typeof metadata.processingDuration === 'number' && Number.isFinite(metadata.processingDuration) && metadata.processingDuration >= 0) {
                    studioRvfcProcessingMs = Math.round(metadata.processingDuration * 10000) / 10;
                }
            }
            try {
                studioRvfcHandle = videoEl.requestVideoFrameCallback(onFrame);
            } catch (e) {
                studioRvfcHandle = null;
            }
        };
        try {
            studioRvfcHandle = videoEl.requestVideoFrameCallback(onFrame);
        } catch (e) {
            studioRvfcHandle = null;
        }
    }

    function _recordStudioBrowserUpload(byteLen) {
        const now = Date.now();
        studioBrowserUploadWin.push({ ts: now, bytes: Number(byteLen || 0) });
        const cutoff = now - 3000;
        while (studioBrowserUploadWin.length > 0 && studioBrowserUploadWin[0].ts < cutoff) {
            studioBrowserUploadWin.shift();
        }
    }

    function _getStudioBrowserUploadStats() {
        const now = Date.now();
        const cutoff = now - 3000;
        while (studioBrowserUploadWin.length > 0 && studioBrowserUploadWin[0].ts < cutoff) {
            studioBrowserUploadWin.shift();
        }
        if (studioBrowserUploadWin.length === 0) return { fps: 0, kbps: 0 };
        const spanSec = Math.max(1.0, (now - studioBrowserUploadWin[0].ts) / 1000);
        let bytes = 0;
        for (let i = 0; i < studioBrowserUploadWin.length; i++) bytes += studioBrowserUploadWin[i].bytes;
        return {
            fps: Math.round((studioBrowserUploadWin.length / spanSec) * 10) / 10,
            kbps: Math.round(((bytes * 8) / (spanSec * 1000)) * 10) / 10
        };
    }

    async function fetchStudioWebRtcIceServers() {
        const fallback = [
            { urls: 'stun:stun.l.google.com:19302' },
            { urls: 'stun:stun1.l.google.com:19302' }
        ];
        if (cachedStudioIceServers && (Date.now() - cachedStudioIceTs) < 600000) {
            return cachedStudioIceServers;
        }
        try {
            const { ok, data } = await safeFetchJson(resolveCameraUrl('/api/camera/webrtc/ice-config'), { timeoutMs: 4500 });
            if (ok && data && Array.isArray(data.ice_servers) && data.ice_servers.length > 0) {
                cachedStudioIceServers = data.ice_servers;
                cachedStudioIceTs = Date.now();
                return cachedStudioIceServers;
            }
        } catch (e) {}
        return fallback;
    }

    function syncMultiviewWebRtcBinding(camSlot, stream) {
        const targetSlot = Number(camSlot) === 2 ? 2 : 1;
        const hasLiveStream = Boolean(stream && _isMediaStreamLive(stream));
        [1, 2].forEach((slot) => {
            const mvVid = document.getElementById(slot === 1 ? 'cam1MultiviewVideo' : 'cam2MultiviewVideo');
            const mvImg = document.getElementById(slot === 1 ? 'cam1MultiviewImg' : 'cam2MultiviewImg');
            const localWc = slot === 1 ? cam1LocalWebcamStream : cam2LocalWebcamStream;
            if (localWc && _isMediaStreamLive(localWc)) {
                return;
            }
            if (slot === targetSlot && hasLiveStream && mvVid && !isDualCamPreviewCollapsed) {
                mvVid.muted = true;
                mvVid.playsInline = true;
                mvVid.style.objectFit = 'cover';
                if (mvVid.srcObject !== stream) {
                    mvVid.srcObject = stream;
                    try {
                        const p = mvVid.play();
                        if (p && typeof p.catch === 'function') p.catch(() => {});
                    } catch (e) {}
                }
                mvVid.style.display = 'block';
                mvVid.classList.toggle('mirrored', !!isMirrored);
                if (mvImg) mvImg.style.display = 'none';
            } else {
                if (mvVid && mvVid.srcObject && mvVid.srcObject !== localWc) {
                    mvVid.srcObject = null;
                    mvVid.style.display = 'none';
                    mvVid.classList.remove('mirrored');
                }
                if (mvImg && mvImg.style.display === 'none') {
                    mvImg.style.display = 'block';
                }
            }
        });
    }

    function formatStudioWebRtcStatsBadge(statsObj) {
        if (!statsObj) return '';
        const w = Number(statsObj.width || 0);
        const h = Number(statsObj.height || 0);
        const transportTag = statsObj.transport ? ` ${statsObj.transport}` : '';
        if (statsObj.fps === null || statsObj.fps === undefined) {
            return (w > 0 && h > 0) ? `⚡ 연결 (${w}×${h})${transportTag}` : `⚡ 연결${transportTag}`;
        }
        const fpsNum = Math.max(0, Math.round(Number(statsObj.fps || 0)));
        if (w > 0 && h > 0) {
            return `⚡ ${fpsNum}f (${w}×${h})${transportTag}`;
        }
        return `⚡ ${fpsNum}f${transportTag}`;
    }

    function renderStudioWebRtcLiveBadge() {
        if (!studioWebRtcLiveStats || (Date.now() - studioWebRtcLiveStats.updatedAt) >= 5000) return;
        const slot = Number(studioWebRtcLiveStats.camSlot) === 2 ? 2 : 1;
        const localWc = slot === 1 ? cam1LocalWebcamStream : cam2LocalWebcamStream;
        if (localWc && _isMediaStreamLive(localWc)) return;
        const el = document.getElementById(slot === 1 ? 'cam1ConnStatusText' : 'cam2ConnStatusText');
        if (!el) return;
        el.innerText = formatStudioWebRtcStatsBadge(studioWebRtcLiveStats);
        el.style.color = studioWebRtcLiveStats.transport === 'TCP' ? '#f59e0b' : '#10b981';
        const parts = ['WebRTC'];
        if (studioWebRtcLiveStats.fps !== null && studioWebRtcLiveStats.fps !== undefined) {
            parts.push(`${Math.round(Number(studioWebRtcLiveStats.fps || 0))}fps`);
        }
        if (studioWebRtcLiveStats.width > 0 && studioWebRtcLiveStats.height > 0) {
            parts.push(`${studioWebRtcLiveStats.width}×${studioWebRtcLiveStats.height}`);
        }
        if (studioWebRtcLiveStats.transportDetail || studioWebRtcLiveStats.transport) {
            parts.push(studioWebRtcLiveStats.transportDetail || studioWebRtcLiveStats.transport);
        }
        if (typeof studioWebRtcLiveStats.kbps === 'number' && Number.isFinite(studioWebRtcLiveStats.kbps) && studioWebRtcLiveStats.kbps > 0) {
            parts.push(studioWebRtcLiveStats.kbps >= 1000
                ? `${(studioWebRtcLiveStats.kbps / 1000).toFixed(1)}Mbps`
                : `${Math.round(studioWebRtcLiveStats.kbps)}kbps`);
        }
        if (studioWebRtcLiveStats.codec) {
            parts.push(studioWebRtcLiveStats.codec);
        }
        el.title = parts.join(' · ');
    }

    function stopStudioWebRtcStatsPolling() {
        if (studioWebRtcStatsTimer) {
            clearInterval(studioWebRtcStatsTimer);
            studioWebRtcStatsTimer = null;
        }
        if (studioWebRtcStatsEarlyTimer) {
            clearTimeout(studioWebRtcStatsEarlyTimer);
            studioWebRtcStatsEarlyTimer = null;
        }
        _stopRenderedFpsMonitor();
        studioWebRtcStatsInFlight = false;
        studioWebRtcLiveStats = null;
        studioWebRtcPrevFrames = 0;
        studioWebRtcPrevBytes = 0;
        studioWebRtcPrevPktsRecv = 0;
        studioWebRtcPrevPktsLost = 0;
        studioWebRtcPrevDecodeTime = 0;
        studioWebRtcPrevDecodedForTime = 0;
        studioWebRtcPrevJbDelaySec = 0;
        studioWebRtcPrevJbEmitted = 0;
        studioWebRtcPrevJbMinDelaySec = 0;
        studioWebRtcPrevProcDelaySec = 0;
        studioWebRtcPrevAssemblySec = 0;
        studioWebRtcPrevAssembledFrames = 0;
        studioWebRtcSevereJbStreak = 0;
        studioWebRtcPrevStatsTs = 0;
    }

    function _flushStudioWebRtcVideoBuffer(pc, videoEl, softReconnect = false) {
        if (!pc) return;
        let resetAny = false;
        const streamRef = (videoEl && videoEl.srcObject) || studioWebRtcStream || null;
        const sinkIds = ['monitorVideo', 'cam1MultiviewVideo', 'cam2MultiviewVideo', 'subMonitorVideo'];
        const boundSinks = [];
        if (streamRef) {
            for (const sid of sinkIds) {
                const el = document.getElementById(sid);
                if (el && el.srcObject === streamRef) {
                    boundSinks.push({ id: sid, el: el });
                }
            }
            if (videoEl && videoEl.srcObject === streamRef && !boundSinks.some((s) => s.el === videoEl)) {
                boundSinks.push({ id: videoEl.id || '', el: videoEl });
            }
            // Step A: detach ALL bound <video> sinks first so Chromium's MediaStreamVideoTrack drops to 0 active sinks
            for (const s of boundSinks) {
                try { s.el.srcObject = null; } catch (e) {}
            }
        }
        // Step B: toggle 1ms->0ms (0.001->0) so Chromium flushes stale buffer instead of ignoring 0->0 no-op
        if (typeof pc.getReceivers === 'function') {
            try {
                for (const r of (pc.getReceivers() || [])) {
                    if (!r || !r.track || r.track.kind !== 'video') continue;
                    if ('jitterBufferTarget' in r) {
                        try { r.jitterBufferTarget = 1; r.jitterBufferTarget = 0; resetAny = true; } catch (e) {}
                    }
                    if ('playoutDelayHint' in r) {
                        try { r.playoutDelayHint = 0.001; r.playoutDelayHint = 0; resetAny = true; } catch (e) {}
                    }
                }
            } catch (e) {}
        }
        // Step C: re-attach active sinks (skipping multiview previews when dock is collapsed)
        if (streamRef) {
            for (const s of boundSinks) {
                if (isDualCamPreviewCollapsed && (s.id === 'cam1MultiviewVideo' || s.id === 'cam2MultiviewVideo')) {
                    continue;
                }
                try {
                    s.el.srcObject = streamRef;
                    const p = s.el.play();
                    if (p && typeof p.catch === 'function') p.catch(() => {});
                } catch (e) {}
            }
        }
        if (resetAny) {
            studioWebRtcLowLatencyMeta.applied = true;
            studioWebRtcLowLatencyMeta.resets = (studioWebRtcLowLatencyMeta.resets || 0) + 1;
        }
        if (
            softReconnect
            && (Date.now() - studioWebRtcLastDriftRecoveryTs) > 15000
            && isMobileActive
            && !webcamStream
            && !screenStream
        ) {
            studioWebRtcLastDriftRecoveryTs = Date.now();
            studioWebRtcAttempts = 0;
            showStudioSwitchCompleteOsd('지연 누적 자동 복구', 'WebRTC 버퍼 0ms 초기화', '⚡', 1000);
            connectStudioMobileWebRtc();
        }
    }

    function startStudioWebRtcStatsPolling(pc, camSlot, videoEl) {
        stopStudioWebRtcStatsPolling();
        if (!pc || typeof pc.getStats !== 'function') return;
        const slot = Number(camSlot) === 2 ? 2 : 1;
        if (videoEl) _ensureRenderedFpsMonitor(videoEl);
        const pollOnce = async () => {
            if (studioWebRtcPc !== pc || studioWebRtcStatsInFlight) return;
            studioWebRtcStatsInFlight = true;
            try {
                const stats = await pc.getStats();
                if (studioWebRtcPc !== pc || !stats) return;
                let fpsVal = null;
                let frameW = 0;
                let frameH = 0;
                let framesDecoded = 0;
                let bytesReceived = 0;
                let packetsReceived = 0;
                let packetsLost = 0;
                let jitterSec = null;
                let jbDelaySec = 0;
                let jbEmitted = 0;
                let jbMinDelaySec = 0;
                let totalProcDelaySec = 0;
                let totalAssemblySec = 0;
                let framesAssembled = 0;
                let framesDropped = 0;
                let freezeCount = 0;
                let totalFreezesDurationSec = 0;
                let totalDecodeTime = 0;
                let decoderImpl = '';
                let codecId = '';
                let selectedPairId = '';
                let activePair = null;
                let foundVideoInbound = false;
                stats.forEach((rep) => {
                    if (!rep) return;
                    if (rep.type === 'transport' && rep.selectedCandidatePairId) {
                        selectedPairId = rep.selectedCandidatePairId;
                    } else if (rep.type === 'candidate-pair' && (rep.nominated || rep.state === 'succeeded')) {
                        if (!activePair || rep.nominated) activePair = rep;
                    }
                    if (rep.type !== 'inbound-rtp') return;
                    const kind = rep.kind || rep.mediaType || '';
                    if (kind !== 'video') return;
                    foundVideoInbound = true;
                    if (typeof rep.framesPerSecond === 'number' && Number.isFinite(rep.framesPerSecond) && rep.framesPerSecond > 0) {
                        fpsVal = rep.framesPerSecond;
                    }
                    if (typeof rep.framesDecoded === 'number' && Number.isFinite(rep.framesDecoded)) {
                        framesDecoded = rep.framesDecoded;
                    }
                    if (typeof rep.bytesReceived === 'number' && Number.isFinite(rep.bytesReceived)) {
                        bytesReceived = rep.bytesReceived;
                    }
                    if (typeof rep.packetsReceived === 'number' && Number.isFinite(rep.packetsReceived)) {
                        packetsReceived = rep.packetsReceived;
                    }
                    if (typeof rep.packetsLost === 'number' && Number.isFinite(rep.packetsLost)) {
                        packetsLost = Math.max(0, rep.packetsLost);
                    }
                    if (typeof rep.jitter === 'number' && Number.isFinite(rep.jitter) && rep.jitter >= 0) {
                        jitterSec = rep.jitter;
                    }
                    if (typeof rep.jitterBufferDelay === 'number' && Number.isFinite(rep.jitterBufferDelay)) {
                        jbDelaySec = rep.jitterBufferDelay;
                    }
                    if (typeof rep.jitterBufferEmittedCount === 'number' && Number.isFinite(rep.jitterBufferEmittedCount)) {
                        jbEmitted = rep.jitterBufferEmittedCount;
                    }
                    if (typeof rep.jitterBufferMinimumDelay === 'number' && Number.isFinite(rep.jitterBufferMinimumDelay)) {
                        jbMinDelaySec = rep.jitterBufferMinimumDelay;
                    }
                    if (typeof rep.totalProcessingDelay === 'number' && Number.isFinite(rep.totalProcessingDelay)) {
                        totalProcDelaySec = rep.totalProcessingDelay;
                    }
                    if (typeof rep.totalAssemblyTime === 'number' && Number.isFinite(rep.totalAssemblyTime)) {
                        totalAssemblySec = rep.totalAssemblyTime;
                    }
                    if (typeof rep.framesAssembledFromMultiplePackets === 'number' && Number.isFinite(rep.framesAssembledFromMultiplePackets)) {
                        framesAssembled = rep.framesAssembledFromMultiplePackets;
                    }
                    if (typeof rep.framesDropped === 'number' && Number.isFinite(rep.framesDropped)) {
                        framesDropped = Math.max(0, Math.round(rep.framesDropped));
                    }
                    if (typeof rep.freezeCount === 'number' && Number.isFinite(rep.freezeCount)) {
                        freezeCount = Math.max(0, Math.round(rep.freezeCount));
                    }
                    if (typeof rep.totalFreezesDuration === 'number' && Number.isFinite(rep.totalFreezesDuration)) {
                        totalFreezesDurationSec = Math.max(0, Math.round(rep.totalFreezesDuration * 100) / 100);
                    }
                    if (typeof rep.totalDecodeTime === 'number' && Number.isFinite(rep.totalDecodeTime)) {
                        totalDecodeTime = rep.totalDecodeTime;
                    }
                    if (rep.decoderImplementation) {
                        decoderImpl = String(rep.decoderImplementation);
                    }
                    if (rep.codecId) codecId = rep.codecId;
                    if (typeof rep.frameWidth === 'number' && rep.frameWidth > 0) frameW = rep.frameWidth;
                    if (typeof rep.frameHeight === 'number' && rep.frameHeight > 0) frameH = rep.frameHeight;
                });
                const nowMs = Date.now();
                if (foundVideoInbound) {
                    const hadPrevSample = studioWebRtcPrevStatsTs > 0;
                    const dtSec = hadPrevSample ? ((nowMs - studioWebRtcPrevStatsTs) / 1000) : 0;
                    if (fpsVal === null && hadPrevSample && framesDecoded >= studioWebRtcPrevFrames && dtSec >= 0.4) {
                        fpsVal = (framesDecoded - studioWebRtcPrevFrames) / dtSec;
                    }
                    let kbpsVal = null;
                    if (hadPrevSample && bytesReceived >= studioWebRtcPrevBytes && dtSec > 0.1) {
                        kbpsVal = Math.round(((bytesReceived - studioWebRtcPrevBytes) * 8) / (dtSec * 1000));
                    }
                    let packetLossPct = null;
                    if (hadPrevSample && packetsReceived >= studioWebRtcPrevPktsRecv && packetsLost >= studioWebRtcPrevPktsLost) {
                        const dRecv = packetsReceived - studioWebRtcPrevPktsRecv;
                        const dLost = packetsLost - studioWebRtcPrevPktsLost;
                        if (dRecv + dLost > 0) {
                            packetLossPct = Math.round((dLost / (dRecv + dLost)) * 1000) / 10;
                        }
                    }
                    let decodeTimeMs = null;
                    if (hadPrevSample && framesDecoded > studioWebRtcPrevDecodedForTime && totalDecodeTime >= studioWebRtcPrevDecodeTime) {
                        decodeTimeMs = Math.round(((totalDecodeTime - studioWebRtcPrevDecodeTime) / (framesDecoded - studioWebRtcPrevDecodedForTime)) * 10000) / 10;
                    }
                    studioWebRtcPrevFrames = framesDecoded;
                    studioWebRtcPrevBytes = bytesReceived;
                    studioWebRtcPrevPktsRecv = packetsReceived;
                    studioWebRtcPrevPktsLost = packetsLost;
                    studioWebRtcPrevDecodeTime = totalDecodeTime;
                    studioWebRtcPrevDecodedForTime = framesDecoded;
                    studioWebRtcPrevStatsTs = nowMs;
                    let codecName = '';
                    if (codecId && typeof stats.get === 'function') {
                        const cRep = stats.get(codecId);
                        if (cRep && cRep.mimeType) {
                            codecName = String(cRep.mimeType).replace(/^video\//i, '').toUpperCase();
                        }
                    }
                    let transport = '';
                    let transportDetail = '';
                    let rttMs = null;
                    const pairRep = (selectedPairId && typeof stats.get === 'function' ? stats.get(selectedPairId) : null) || activePair;
                    if (pairRep) {
                        if (typeof pairRep.currentRoundTripTime === 'number' && Number.isFinite(pairRep.currentRoundTripTime) && pairRep.currentRoundTripTime >= 0) {
                            rttMs = Math.round(pairRep.currentRoundTripTime * 10000) / 10;
                        }
                        if (pairRep.localCandidateId && typeof stats.get === 'function') {
                            const localCand = stats.get(pairRep.localCandidateId);
                            if (localCand) {
                                if (localCand.candidateType === 'relay') {
                                    const rp = String(localCand.relayProtocol || localCand.protocol || 'udp').toUpperCase();
                                    transport = rp === 'UDP' ? 'UDP' : 'TCP';
                                    transportDetail = `TURN-${transport}`;
                                } else {
                                    const p = String(localCand.protocol || 'udp').toUpperCase();
                                    transport = 'P2P';
                                    transportDetail = `P2P-${p}`;
                                }
                            }
                        }
                    }
                    if (!frameW && videoEl && videoEl.videoWidth > 0) frameW = videoEl.videoWidth;
                    if (!frameH && videoEl && videoEl.videoHeight > 0) frameH = videoEl.videoHeight;
                    let jbDeltaMs = null;
                    if (hadPrevSample && jbEmitted > studioWebRtcPrevJbEmitted && jbDelaySec >= studioWebRtcPrevJbDelaySec) {
                        jbDeltaMs = Math.round(((jbDelaySec - studioWebRtcPrevJbDelaySec) / (jbEmitted - studioWebRtcPrevJbEmitted)) * 10000) / 10;
                    } else if (jbEmitted > 0) {
                        jbDeltaMs = Math.round((jbDelaySec / jbEmitted) * 10000) / 10;
                    }
                    let jbMinDeltaMs = null;
                    if (hadPrevSample && jbEmitted > studioWebRtcPrevJbEmitted && jbMinDelaySec >= studioWebRtcPrevJbMinDelaySec) {
                        jbMinDeltaMs = Math.round(((jbMinDelaySec - studioWebRtcPrevJbMinDelaySec) / (jbEmitted - studioWebRtcPrevJbEmitted)) * 10000) / 10;
                    }
                    let processingDelayMs = null;
                    if (hadPrevSample && framesDecoded > studioWebRtcPrevDecodedForTime && totalProcDelaySec >= studioWebRtcPrevProcDelaySec) {
                        processingDelayMs = Math.round(((totalProcDelaySec - studioWebRtcPrevProcDelaySec) / (framesDecoded - studioWebRtcPrevDecodedForTime)) * 10000) / 10;
                    }
                    let assemblyTimeMs = null;
                    if (hadPrevSample && framesAssembled > studioWebRtcPrevAssembledFrames && totalAssemblySec >= studioWebRtcPrevAssemblySec) {
                        assemblyTimeMs = Math.round(((totalAssemblySec - studioWebRtcPrevAssemblySec) / (framesAssembled - studioWebRtcPrevAssembledFrames)) * 10000) / 10;
                    }
                    studioWebRtcPrevJbDelaySec = jbDelaySec;
                    studioWebRtcPrevJbEmitted = jbEmitted;
                    studioWebRtcPrevJbMinDelaySec = jbMinDelaySec;
                    studioWebRtcPrevProcDelaySec = totalProcDelaySec;
                    studioWebRtcPrevAssemblySec = totalAssemblySec;
                    studioWebRtcPrevAssembledFrames = framesAssembled;
                    const jbAvgMs = jbDeltaMs;
                    const txCur = studioSenderTelemetryByCam[slot];
                    const txFresh = (txCur && txCur.fresh) ? txCur : null;
                    const senderMs = txFresh ? (Number(txFresh.encode_time_ms || 0) + Number(txFresh.packet_send_delay_ms || 0)) : 0;
                    const netOneWayMs = rttMs !== null ? rttMs * 0.5 : 0;
                    const rxPipeMs = Math.max(
                        studioRvfcReceiveToDisplayMs || 0,
                        (jbDeltaMs || 0) + (decodeTimeMs || 0) + (assemblyTimeMs || 0),
                        processingDelayMs || 0
                    );
                    const totalEstLatencyMs = Math.round(senderMs + netOneWayMs + rxPipeMs);
                    const rxDriftMs = Math.max(jbDeltaMs || 0, processingDelayMs || 0, studioRvfcReceiveToDisplayMs || 0);
                    const txPacerMs = txFresh ? Number(txFresh.packet_send_delay_ms || 0) : 0;
                    if (rxDriftMs > 350 || (totalEstLatencyMs > 480 && (rxDriftMs > 220 || txPacerMs > 150))) {
                        studioWebRtcSevereJbStreak += 1;
                        if (studioWebRtcSevereJbStreak >= 3) {
                            studioWebRtcSevereJbStreak = 0;
                            studioWebRtcHighJbStreak = 0;
                            _flushStudioWebRtcVideoBuffer(pc, videoEl, true);
                        }
                    } else {
                        studioWebRtcSevereJbStreak = 0;
                    }
                    if (rxDriftMs > 160) {
                        studioWebRtcHighJbStreak += 1;
                        if (studioWebRtcHighJbStreak >= 2) {
                            studioWebRtcHighJbStreak = 0;
                            _flushStudioWebRtcVideoBuffer(pc, videoEl, false);
                        }
                    } else {
                        studioWebRtcHighJbStreak = 0;
                    }
                    studioWebRtcLiveStats = {
                        camSlot: slot,
                        fps: fpsVal === null ? null : Math.min(120, Math.max(0, Math.round(fpsVal * 10) / 10)),
                        renderedFps: _getEffectiveRenderedFps(),
                        width: frameW,
                        height: frameH,
                        kbps: kbpsVal,
                        mbps: kbpsVal === null ? null : Math.round((kbpsVal / 1000) * 100) / 100,
                        kbPerSec: kbpsVal === null ? null : Math.round(kbpsVal / 8),
                        totalBytesMB: Math.round((bytesReceived / (1024 * 1024)) * 100) / 100,
                        rttMs: rttMs,
                        jitterMs: jitterSec === null ? null : Math.round(jitterSec * 10000) / 10,
                        jitterBufferDelayMs: jbAvgMs,
                        jitterBufferMinDelayMs: jbMinDeltaMs,
                        processingDelayMs: processingDelayMs,
                        assemblyTimeMs: assemblyTimeMs,
                        rvfcReceiveToDisplayMs: studioRvfcReceiveToDisplayMs,
                        rvfcProcessingMs: studioRvfcProcessingMs,
                        totalEstLatencyMs: totalEstLatencyMs,
                        packetsLost: packetsLost,
                        packetLossPct: packetLossPct,
                        framesDropped: framesDropped,
                        freezeCount: freezeCount,
                        totalFreezesDurationSec: totalFreezesDurationSec,
                        decodeTimeMs: decodeTimeMs,
                        decoderImpl: decoderImpl,
                        transport: transport,
                        transportDetail: transportDetail,
                        codec: codecName,
                        updatedAt: nowMs
                    };
                    renderStudioWebRtcLiveBadge();
                    _checkPendingMediaSwitchesComplete(studioWebRtcLiveStats, studioSenderTelemetryByCam[slot] || null);
                    try {
                        const txCurAp = studioSenderTelemetryByCam[slot];
                        runStudioAutoPilotTick(slot, studioWebRtcLiveStats, (txCurAp && txCurAp.fresh) ? txCurAp : null);
                    } catch (apErr) {}
                    if (typeof renderLiveVideoTelemetryUI === 'function') renderLiveVideoTelemetryUI();
                    if (fpsVal === null && !hadPrevSample && !studioWebRtcStatsEarlyTimer && studioWebRtcPc === pc) {
                        studioWebRtcStatsEarlyTimer = setTimeout(() => {
                            studioWebRtcStatsEarlyTimer = null;
                            pollOnce();
                        }, 600);
                    }
                }
            } catch (e) {} finally {
                studioWebRtcStatsInFlight = false;
            }
        };
        pollOnce();
        studioWebRtcStatsTimer = setInterval(pollOnce, 1500);
    }

    function stopStudioMobileWebRtc() {
        if (studioWebRtcRetryTimer) {
            clearTimeout(studioWebRtcRetryTimer);
            studioWebRtcRetryTimer = null;
        }
        stopStudioWebRtcStatsPolling();
        const prevSlot = studioWebRtcCamSlot;
        const prevStream = studioWebRtcStream;
        const prevPc = studioWebRtcPc;
        studioWebRtcStream = null;
        studioWebRtcPc = null;
        studioWebRtcHighJbStreak = 0;
        studioWebRtcLowLatencyMeta = { applied: false, playoutDelayHint: null, jitterBufferTarget: null, resets: 0 };
        if (prevPc) {
            try { prevPc.onconnectionstatechange = null; } catch (e) {}
            try { prevPc.ontrack = null; } catch (e) {}
            try { prevPc.onicecandidate = null; } catch (e) {}
            try { prevPc.onicegatheringstatechange = null; } catch (e) {}
            try { prevPc.close(); } catch (e) {}
        }
        if (prevStream) {
            const monVid = document.getElementById('monitorVideo');
            if (monVid && monVid.srcObject === prevStream && prevStream !== webcamStream && prevStream !== cam1LocalWebcamStream && prevStream !== cam2LocalWebcamStream && prevStream !== screenStream) {
                monVid.srcObject = null;
                monVid.style.display = 'none';
            }
            const subVid = document.getElementById('subMonitorVideo');
            if (subVid && subVid.srcObject === prevStream && prevStream !== webcamStream && prevStream !== cam1LocalWebcamStream && prevStream !== cam2LocalWebcamStream) {
                subVid.srcObject = null;
                subVid.style.display = 'none';
            }
        }
        syncMultiviewWebRtcBinding(prevSlot, null);
    }

    async function connectStudioMobileWebRtc() {
        stopStudioMobileWebRtc();
        if (!isMobileActive || !global.RTCPeerConnection) return;
        if (studioWebRtcAttempts >= MAX_STUDIO_WEBRTC_ATTEMPTS) return;
        studioWebRtcAttempts++;

        const video = document.getElementById('monitorVideo');
        const img = document.getElementById('monitorStreamImg');
        if (!video || !img) return;
        const activeMainCam = camSwitcherState.active_main_cam ? Number(camSwitcherState.active_main_cam) : 1;
        studioWebRtcCamSlot = activeMainCam;
        const peerId = 'studio_' + Math.random().toString(36).substring(2, 9);

        try {
            const iceServers = await fetchStudioWebRtcIceServers();
            const pc = new RTCPeerConnection({ iceServers: iceServers });
            studioWebRtcPc = pc;
            pc.addTransceiver('video', { direction: 'recvonly' });

            let connected = false;
            const activateStudioWebRtcVideoIfReady = () => {
                if (!isMobileActive || studioWebRtcPc !== pc || connected) return;
                if (video.videoWidth > 0 && video.readyState >= 2) {
                    connected = true;
                    studioWebRtcAttempts = 0;
                    if (typeof pc.getReceivers === 'function') {
                        try {
                            for (const r of (pc.getReceivers() || [])) {
                                if (r && r.track && r.track.kind === 'video') {
                                    const ll = _applyStudioLowLatencyReceiver(r);
                                    if (ll && ll.applied) studioWebRtcLowLatencyMeta = Object.assign({}, studioWebRtcLowLatencyMeta, ll);
                                }
                            }
                        } catch (e) {}
                    }
                    studioWebRtcStream = video.srcObject || studioWebRtcStream;
                    studioWebRtcCamSlot = activeMainCam;
                    video.style.objectFit = 'cover';
                    video.classList.toggle('mirrored', !!isMirrored);
                    video.style.display = 'block';
                    img.src = '';
                    img.style.display = 'none';
                    syncMultiviewWebRtcBinding(activeMainCam, studioWebRtcStream);
                    studioWebRtcLiveStats = {
                        camSlot: activeMainCam,
                        fps: null,
                        width: video.videoWidth || 0,
                        height: video.videoHeight || 0,
                        updatedAt: Date.now()
                    };
                    renderStudioWebRtcLiveBadge();
                    startStudioWebRtcStatsPolling(pc, activeMainCam, video);
                    if (camSwitcherState && camSwitcherState.layout_mode && camSwitcherState.layout_mode !== 'single') {
                        syncMainMonitorVideoSource();
                    }
                    toast('⚡ 스마트폰 초저지연 카메라 연결이 완료되었습니다.');
                    if (typeof pc.getStats === 'function') {
                        pc.getStats().then((stats) => {
                            let isRelay = false;
                            stats.forEach((rep) => {
                                if (rep.type === 'candidate-pair' && rep.nominated && rep.state === 'succeeded') {
                                    const lc = stats.get(rep.localCandidateId);
                                    const rc = stats.get(rep.remoteCandidateId);
                                    if ((lc && lc.candidateType === 'relay') || (rc && rc.candidateType === 'relay')) {
                                        isRelay = true;
                                    }
                                }
                            });
                            toast(isRelay ? '⚡ WebRTC TURN 릴레이(고속 30FPS) 연결됨' : '⚡ WebRTC P2P 직결(무지연 30FPS) 연결됨');
                        }).catch(() => {});
                    }
                }
            };

            pc.ontrack = (event) => {
                if (!isMobileActive || studioWebRtcPc !== pc) return;
                if (event && event.receiver) {
                    const ll = _applyStudioLowLatencyReceiver(event.receiver);
                    studioWebRtcLowLatencyMeta = Object.assign({}, studioWebRtcLowLatencyMeta, ll);
                }
                const incomingStream = (event.streams && event.streams[0])
                    ? event.streams[0]
                    : (event.track ? new MediaStream([event.track]) : null);
                if (incomingStream) {
                    studioWebRtcStream = incomingStream;
                    studioWebRtcCamSlot = activeMainCam;
                    video.muted = true;
                    video.playsInline = true;
                    video.style.objectFit = 'cover';
                    video.classList.toggle('mirrored', !!isMirrored);
                    video.srcObject = incomingStream;
                    video.onloadeddata = activateStudioWebRtcVideoIfReady;
                    video.onplaying = activateStudioWebRtcVideoIfReady;
                    video.play().then(activateStudioWebRtcVideoIfReady).catch(() => {});
                }
            };

            pc.onconnectionstatechange = () => {
                if (!isMobileActive || studioWebRtcPc !== pc) return;
                if (pc.connectionState === 'disconnected' || pc.connectionState === 'failed' || pc.connectionState === 'closed') {
                    stopStudioMobileWebRtc();
                    if (isMobileActive) {
                        video.srcObject = null;
                        video.style.display = 'none';
                        img.style.display = 'block';
                        requestImmediateStudioFramePump(camSwitcherState.active_main_cam || 1);
                        if (studioWebRtcAttempts < MAX_STUDIO_WEBRTC_ATTEMPTS) {
                            studioWebRtcRetryTimer = setTimeout(connectStudioMobileWebRtc, 3000);
                        }
                    }
                }
            };

            if (window.LiveBridgeWebRtcHelper) {
                if (studioWebRtcCodecPref === 'h264') {
                    window.LiveBridgeWebRtcHelper.preferH264OnPeer(pc);
                } else if ((studioWebRtcCodecPref === 'vp8' || studioWebRtcCodecPref === 'vp9') && typeof window.LiveBridgeWebRtcHelper.preferVideoCodecOnPeer === 'function') {
                    window.LiveBridgeWebRtcHelper.preferVideoCodecOnPeer(pc, studioWebRtcCodecPref);
                }
            }
            const offer = await pc.createOffer();
            await pc.setLocalDescription(offer);
            await new Promise((resolve) => {
                if (pc.iceGatheringState === 'complete') return resolve();
                let done = false;
                let relayTimer = null;
                const finish = () => {
                    if (done) return;
                    done = true;
                    clearTimeout(timer);
                    if (relayTimer) clearTimeout(relayTimer);
                    resolve();
                };
                const timer = setTimeout(finish, 3500);
                pc.onicecandidate = (ev) => {
                    if (!ev || !ev.candidate) {
                        finish();
                        return;
                    }
                    const isUdpRelay = (window.LiveBridgeWebRtcHelper && typeof window.LiveBridgeWebRtcHelper.isUdpRelayCandidate === 'function')
                        ? window.LiveBridgeWebRtcHelper.isUdpRelayCandidate(ev.candidate)
                        : ((ev.candidate.type === 'relay' || String(ev.candidate.candidate || '').includes(' typ relay')) && String(ev.candidate.relayProtocol || 'udp').toLowerCase() === 'udp');
                    if (isUdpRelay) {
                        if (!relayTimer) relayTimer = setTimeout(finish, 500);
                    }
                };
                pc.onicegatheringstatechange = () => {
                    if (pc.iceGatheringState === 'complete') finish();
                };
            });

            if (!isMobileActive || studioWebRtcPc !== pc) return;
            const offerCtrl = (typeof AbortController !== 'undefined') ? new AbortController() : null;
            const offerTimer = offerCtrl ? setTimeout(() => { try { offerCtrl.abort(); } catch (e) {} }, 4500) : null;
            try {
                await fetch(resolveCameraUrl(`/api/camera/webrtc/offer?cam=${activeMainCam}`, activeMainCam), {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    signal: offerCtrl ? offerCtrl.signal : undefined,
                    body: JSON.stringify({
                        peer_id: peerId,
                        cam: activeMainCam,
                        sdp: pc.localDescription.sdp,
                        type: pc.localDescription.type
                    })
                });
            } finally {
                if (offerTimer) clearTimeout(offerTimer);
            }

            const startWait = Date.now();
            const pollAnswer = async () => {
                if (!isMobileActive || studioWebRtcPc !== pc) return;
                if (Date.now() - startWait > 12000) {
                    if (!connected) {
                        stopStudioMobileWebRtc();
                        if (isMobileActive && studioWebRtcAttempts < MAX_STUDIO_WEBRTC_ATTEMPTS) {
                            studioWebRtcRetryTimer = setTimeout(connectStudioMobileWebRtc, 3000);
                        }
                    }
                    return;
                }
                try {
                    const { ok, data } = await safeFetchJson(resolveCameraUrl('/api/camera/webrtc/answer/' + peerId, activeMainCam), { timeoutMs: 4000 });
                    if (ok && data.status === 'answered' && data.sdp) {
                        try {
                            await pc.setRemoteDescription(new RTCSessionDescription({ type: data.type || 'answer', sdp: data.sdp }));
                        } catch (sdpErr) {
                            console.warn('[WebRTC] setRemoteDescription failed:', sdpErr);
                            stopStudioMobileWebRtc();
                            return;
                        }
                        setTimeout(() => {
                            activateStudioWebRtcVideoIfReady();
                            if (studioWebRtcPc === pc && !connected) {
                                stopStudioMobileWebRtc();
                                video.srcObject = null;
                                video.style.display = 'none';
                                img.style.display = 'block';
                                requestImmediateStudioFramePump(activeMainCam);
                            }
                        }, 8500);
                        return;
                    }
                } catch (e) {}
                studioWebRtcRetryTimer = setTimeout(pollAnswer, 700);
            };
            pollAnswer();
        } catch (err) {
            stopStudioMobileWebRtc();
        }
    }

    global.__getStudioWebRtcState = function () {
        return {
            connected: Boolean(studioWebRtcPc && studioWebRtcStream && _isMediaStreamLive(studioWebRtcStream)),
            camSlot: studioWebRtcCamSlot,
            liveStats: studioWebRtcLiveStats ? Object.assign({}, studioWebRtcLiveStats) : null
        };
    };

    const studioFramePumpRegistry = {};
    function requestImmediateStudioFramePump(camSlot) {
        const slot = Number(camSlot || (camSwitcherState && camSwitcherState.active_main_cam) || 1);
        const entry = studioFramePumpRegistry[slot];
        if (entry && typeof entry.kick === 'function') {
            entry.kick();
        }
    }
    global.requestImmediateStudioFramePump = requestImmediateStudioFramePump;

    function ensureMobileStreamImgHandlers(img) {
        if (!img || img._hasStreamRetryHandler) return;
        img._hasStreamRetryHandler = true;
        img.onerror = () => {
            if (!isMobileActive) return;
            setTimeout(() => {
                if (isMobileActive && img.style.display !== 'none') {
                    requestImmediateStudioFramePump(camSwitcherState.active_main_cam || 1);
                }
            }, 1200);
        };
    }

    function setMobileCamState(active, silent = false, forceReloadStream = false) {
        const wasAnyCamActive = !!(isMobileActive || webcamStream || screenStream);
        const btn = document.getElementById('btnMobileCam');
        const img = document.getElementById('monitorStreamImg');
        const video = document.getElementById('monitorVideo');
        if (img) ensureMobileStreamImgHandlers(img);

        isMobileActive = !!active;
        if (isMobileActive) {
            if (!wasAnyCamActive) {
                hideAllOverlaysForCleanCameraStart();
            }
            studioWebRtcAttempts = 0;
            const isVdoConnected = !!(vdoNinjaConfig && vdoNinjaConfig.receiver && vdoNinjaConfig.receiver.connected);
            const hasRealWebRtcVideo = !isVdoConnected && video && video.srcObject && video.readyState >= 2 && video.videoWidth > 0;
            if (!hasRealWebRtcVideo && img) {
                img.style.display = 'block';
                if (video) video.style.display = 'none';
                if (forceReloadStream || !img.src || !(img.complete && img.naturalWidth > 0)) {
                    requestImmediateStudioFramePump(camSwitcherState.active_main_cam || 1);
                }
            }
            if (btn) {
                btn.classList.add('active');
                btn.innerHTML = '<span>📱 폰카메라 끄기</span>';
            }
            changeBgMode('screen');
            syncChannel.postMessage({ type: 'MOBILE_CAM_TOGGLE', active: true });
            if (!silent) toast('📱 스마트폰 무선 카메라가 연결되었습니다.');
            if (!isVdoConnected) connectStudioMobileWebRtc();
            else stopStudioMobileWebRtc();
        } else {
            studioWebRtcAttempts = 0;
            stopStudioMobileWebRtc();
            if (video) {
                video.srcObject = null;
                video.style.display = 'none';
            }
            if (img) {
                img.src = '';
                img.style.display = 'none';
            }
            if (btn) {
                btn.classList.remove('active');
                btn.innerHTML = '<span>📱 내장 폰카메라 연결</span>';
            }
            changeBgMode('transparent');
            syncChannel.postMessage({ type: 'MOBILE_CAM_TOGGLE', active: false });
        }
    }

    function toggleMobileCam() {
        const nextState = !isMobileActive;
        userManuallyDisabledMobileCam = !nextState;
        setMobileCamState(nextState, false, true);
    }

    let lastCameraActiveState = false;
    let lastCam1ActiveState = false;
    let lastCam2ActiveState = false;
    let mobileCamSyncInFlight = false;

    async function syncMobileCameraAutoConnect() {
        cleanupDeadLocalWebcamStreams();
        if (webcamStream || screenStream || mobileCamSyncInFlight) return;
        mobileCamSyncInFlight = true;
        try {
            const { ok, data } = await safeFetchJson('/api/camera/host-info', { timeoutMs: 5000 });
            if (!ok) return;
            const isNowActive = !!(data.camera_active || data.vdo_connected);
            const c1Now = !!data.cam1_active;
            const c2Now = !!data.cam2_active;
            const c1Newly = !lastCam1ActiveState && c1Now;
            const c2Newly = !lastCam2ActiveState && c2Now;
            lastCam1ActiveState = c1Now;
            lastCam2ActiveState = c2Now;

            const newlyConnected = (!lastCameraActiveState && isNowActive) || c1Newly || c2Newly;
            lastCameraActiveState = isNowActive;

            if (c1Newly) {
                requestImmediateStudioFramePump(1);
                toast('🎥 [카메라 1] 스마트폰이 무선 연결되었습니다.');
            }
            if (c2Newly) {
                requestImmediateStudioFramePump(2);
                toast('🔎 [카메라 2] 스마트폰이 무선 연결되었습니다.');
            }

            if (newlyConnected) userManuallyDisabledMobileCam = false;
            if (!userManuallyDisabledMobileCam && isNowActive) {
                if (!isMobileActive) {
                    setMobileCamState(true, true, false);
                    syncMainMonitorVideoSource(true);
                } else {
                    if (currentBgMode === 'transparent') changeBgMode('screen');
                    const video = document.getElementById('monitorVideo');
                    const img = document.getElementById('monitorStreamImg');
                    if (img) ensureMobileStreamImgHandlers(img);
                    const isVdoConnected = !!(data.vdo_connected || (vdoNinjaConfig && vdoNinjaConfig.receiver && vdoNinjaConfig.receiver.connected));
                    const hasVideo = !isVdoConnected && video && video.srcObject && video.style.display !== 'none' && video.readyState >= 2 && video.videoWidth > 0 && _isMediaStreamLive(video.srcObject);
                    if (!hasVideo && img) {
                        if (video && video.style.display !== 'none') video.style.display = 'none';
                        if (!isVdoConnected && !studioWebRtcPc && (Date.now() - lastStudioWebRtcAutoRetryTs) >= 12000) {
                            lastStudioWebRtcAutoRetryTs = Date.now();
                            studioWebRtcAttempts = 0;
                            connectStudioMobileWebRtc();
                        }
                        const mainSlot = Number((data.switcher && data.switcher.active_main_cam) || camSwitcherState.active_main_cam || 1);
                        img.style.display = 'block';
                        if (newlyConnected || !img.src || !(img.complete && img.naturalWidth > 0)) {
                            requestImmediateStudioFramePump(mainSlot);
                        }
                    }
                }
            }
            if (data.switcher) {
                applyDualCameraSwitcherUI(data.switcher, data.cameras || null);
            }
        } catch (e) {} finally {
            mobileCamSyncInFlight = false;
        }
    }

    let camSwitcherState = {
        active_main_cam: 1,
        layout_mode: 'single',
        pip_position: 'bottom-right',
        pip_scale: 0.30,
        cam1_label: '카메라 1',
        cam2_label: '보조 · 카메라 2',
        cam1_mirrored: false,
        cam2_mirrored: false
    };
    let cam1LocalWebcamStream = null;
    let cam2LocalWebcamStream = null;
    let isDualCamPreviewCollapsed = false;

    function toggleDualCamPreviewCollapse() {
        isDualCamPreviewCollapsed = !isDualCamPreviewCollapsed;
        const dock = document.getElementById('dualCamMultiviewDock');
        const grid = document.getElementById('dualCamPreviewGrid');
        const btn = document.getElementById('btnToggleDualCamCollapse');
        if (dock) dock.classList.toggle('is-collapsed', isDualCamPreviewCollapsed);
        if (grid) grid.style.display = isDualCamPreviewCollapsed ? 'none' : '';
        if (btn) {
            btn.innerText = isDualCamPreviewCollapsed ? '▶ 펼치기' : '◀ 접기';
            btn.setAttribute('aria-expanded', String(!isDualCamPreviewCollapsed));
        }
        syncMultiviewWebRtcBinding(studioWebRtcCamSlot, studioWebRtcStream);
        requestAnimationFrame(resizeMonitorViewport);
    }

    async function switchMainCamera(camId) {
        const targetCam = Number(camId) === 2 ? 2 : 1;
        const prevCam = Number(camSwitcherState.active_main_cam || 1);
        isMobileActive = true;
        userManuallyDisabledMobileCam = false;
        try {
            const { ok, data } = await safeFetchJson('/api/camera/switcher', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ active_main_cam: targetCam }),
                timeoutMs: 4500
            });
            if (ok && data.switcher) {
                applyDualCameraSwitcherUI(data.switcher, data.cameras || null);
                if (prevCam !== targetCam && studioWebRtcPc) {
                    stopStudioMobileWebRtc();
                    studioWebRtcAttempts = 0;
                    connectStudioMobileWebRtc();
                }
                syncMainMonitorVideoSource(true);
                syncChannel.postMessage({ type: 'CAMERA_SWITCHER_UPDATE', switcher: data.switcher });
                if (isAnyDirectRtmpActive()) captureAndSendCompositeFrame(true);
                toast(targetCam === 1 ? '🎥 [카메라 1]로 송출 화면이 전환되었습니다.' : '🔎 [카메라 2]로 송출 화면이 전환되었습니다.');
            }
        } catch (e) {
            console.warn('카메라 스위칭 실패:', e);
        }
    }

    async function toggleMainCameraSwitch() {
        const nextCam = camSwitcherState.active_main_cam === 1 ? 2 : 1;
        await switchMainCamera(nextCam);
    }

    async function setCameraLayoutMode(mode) {
        const validModes = ['single', 'pip', 'split_v', 'split_h'];
        const nextMode = validModes.includes(mode) ? mode : 'single';
        try {
            const { ok, data } = await safeFetchJson('/api/camera/switcher', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ layout_mode: nextMode })
            });
            if (ok && data.switcher) {
                applyDualCameraSwitcherUI(data.switcher, data.cameras || null);
                syncMainMonitorVideoSource();
                syncChannel.postMessage({ type: 'CAMERA_SWITCHER_UPDATE', switcher: data.switcher });
                if (isAnyDirectRtmpActive()) captureAndSendCompositeFrame(true);
                const labels = {
                    single: '단독 화면',
                    pip: '작은창(PIP) 동시 보기',
                    split_v: '상하 2분할 보기',
                    split_h: '좌우 2분할 보기'
                };
                toast(`🎬 화면 배치 변경: ${labels[nextMode] || nextMode}`);
            }
        } catch (e) {}
    }

    async function setCameraPipPosition(pos) {
        try {
            const { ok, data } = await safeFetchJson('/api/camera/switcher', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ pip_position: pos })
            });
            if (ok && data.switcher) {
                applyDualCameraSwitcherUI(data.switcher, data.cameras || null);
                syncMainMonitorVideoSource();
                syncChannel.postMessage({ type: 'CAMERA_SWITCHER_UPDATE', switcher: data.switcher });
            }
        } catch (e) {}
    }

    async function toggleCamWebcam(camId) {
        const targetCam = Number(camId) === 2 ? 2 : 1;
        const previewVid = document.getElementById(targetCam === 1 ? 'cam1MultiviewVideo' : 'cam2MultiviewVideo');
        const previewImg = document.getElementById(targetCam === 1 ? 'cam1MultiviewImg' : 'cam2MultiviewImg');
        const btnQuick = document.getElementById(targetCam === 1 ? 'btnCam1QuickWebcam' : 'btnCam2QuickWebcam');
        const btnSub = document.getElementById(targetCam === 1 ? 'btnCam1WebcamSub' : 'btnCam2WebcamSub');
        const currentStream = targetCam === 1 ? cam1LocalWebcamStream : cam2LocalWebcamStream;

        if (currentStream) {
            currentStream.getTracks().forEach((t) => t.stop());
            if (targetCam === 1) cam1LocalWebcamStream = null;
            else cam2LocalWebcamStream = null;
            if (previewVid) {
                previewVid.srcObject = null;
                previewVid.style.display = 'none';
            }
            if (previewImg) previewImg.style.display = 'block';
            if (btnQuick) {
                btnQuick.style.background = 'rgba(15,23,42,0.88)';
                btnQuick.style.color = '#e2e8f0';
                btnQuick.innerText = '💻 웹캠';
            }
            if (btnSub) btnSub.classList.remove('active');
            syncMainMonitorVideoSource();
            toast(`📷 카메라 ${targetCam} PC 웹캠이 해제되었습니다.`);
            return;
        }

        if (!navigator.mediaDevices || typeof navigator.mediaDevices.getUserMedia !== 'function') {
            toast('현재 브라우저에서 웹캠 접근을 지원하지 않습니다.');
            return;
        }

        try {
            const constraints = { video: { width: { ideal: 1280 }, height: { ideal: 720 } }, audio: false };
            if (navigator.mediaDevices.enumerateDevices) {
                const devices = await navigator.mediaDevices.enumerateDevices();
                const videoInputs = devices.filter((d) => d.kind === 'videoinput' && d.deviceId);
                if (videoInputs.length >= 2) {
                    const chosen = videoInputs[targetCam === 1 ? 0 : 1];
                    if (chosen && chosen.deviceId) constraints.video.deviceId = { exact: chosen.deviceId };
                }
            }
            const stream = await navigator.mediaDevices.getUserMedia(constraints);
            if (targetCam === 1) {
                cam1LocalWebcamStream = stream;
                webcamStream = stream;
            } else {
                cam2LocalWebcamStream = stream;
            }
            if (previewVid) {
                previewVid.srcObject = stream;
                previewVid.style.display = 'block';
            }
            if (previewImg) previewImg.style.display = 'none';
            if (btnQuick) {
                btnQuick.style.background = '#10b981';
                btnQuick.style.color = '#ffffff';
                btnQuick.innerText = '💻 켜짐';
            }
            if (btnSub) btnSub.classList.add('active');
            changeBgMode('screen');
            hideAllOverlaysForCleanCameraStart();
            syncMainMonitorVideoSource();
            toast(`📷 카메라 ${targetCam} PC 웹캠이 연결되었습니다.`);
        } catch (e) {
            toast(`카메라 ${targetCam} 웹캠 연결 실패: ` + e.message);
        }
    }

    function _isMediaStreamLive(stream) {
        if (!stream || typeof stream.getVideoTracks !== 'function') return false;
        const tracks = stream.getVideoTracks();
        return tracks.length > 0 && tracks.some((t) => t && t.readyState === 'live' && t.enabled !== false);
    }

    function cleanupDeadLocalWebcamStreams() {
        if (webcamStream && !_isMediaStreamLive(webcamStream)) webcamStream = null;
        if (cam1LocalWebcamStream && !_isMediaStreamLive(cam1LocalWebcamStream)) {
            cam1LocalWebcamStream = null;
            const v1 = document.getElementById('cam1MultiviewVideo');
            const i1 = document.getElementById('cam1MultiviewImg');
            if (v1) { v1.srcObject = null; v1.style.display = 'none'; }
            if (i1) i1.style.display = 'block';
        }
        if (cam2LocalWebcamStream && !_isMediaStreamLive(cam2LocalWebcamStream)) {
            cam2LocalWebcamStream = null;
            const v2 = document.getElementById('cam2MultiviewVideo');
            const i2 = document.getElementById('cam2MultiviewImg');
            if (v2) { v2.srcObject = null; v2.style.display = 'none'; }
            if (i2) i2.style.display = 'block';
        }
        if (screenStream && !_isMediaStreamLive(screenStream)) screenStream = null;
    }

    function syncMainMonitorVideoSource(forceReload = false) {
        cleanupDeadLocalWebcamStreams();
        if (screenStream) return;
        const activeCam = Number(camSwitcherState.active_main_cam || 1);
        const subCam = activeCam === 1 ? 2 : 1;
        const layout = camSwitcherState.layout_mode || 'single';
        const mainVideo = document.getElementById('monitorVideo');
        const mainImg = document.getElementById('monitorStreamImg');
        const subWrap = document.getElementById('subCamLayerWrap');
        const subVideo = document.getElementById('subMonitorVideo');
        const subImg = document.getElementById('subMonitorStreamImg');
        const subBadge = document.getElementById('subCamBadgeOverlay');

        const topCamId = (layout === 'split_v' || layout === 'split_h') ? 1 : activeCam;
        const secondCamId = (layout === 'split_v' || layout === 'split_h') ? 2 : subCam;
        const topWebcam = topCamId === 1 ? (cam1LocalWebcamStream || webcamStream) : cam2LocalWebcamStream;
        const secondWebcam = secondCamId === 1 ? (cam1LocalWebcamStream || webcamStream) : cam2LocalWebcamStream;

        if (mainVideo && mainImg) {
            const posCss = (layout === 'split_v')
                ? { top: '0%', left: '0%', width: '100%', height: '50%' }
                : (layout === 'split_h')
                    ? { top: '0%', left: '0%', width: '50%', height: '100%' }
                    : { top: '0%', left: '0%', width: '100%', height: '100%' };
            [mainVideo, mainImg].forEach((el) => {
                el.style.top = posCss.top;
                el.style.left = posCss.left;
                el.style.width = posCss.width;
                el.style.height = posCss.height;
                el.style.objectFit = 'cover';
            });

            if (topWebcam && _isMediaStreamLive(topWebcam)) {
                if (mainVideo.srcObject !== topWebcam) mainVideo.srcObject = topWebcam;
                mainVideo.style.display = 'block';
                mainImg.style.display = 'none';
            } else if (
                topCamId === studioWebRtcCamSlot
                && studioWebRtcStream
                && _isMediaStreamLive(studioWebRtcStream)
            ) {
                if (mainVideo.srcObject !== studioWebRtcStream) {
                    mainVideo.srcObject = studioWebRtcStream;
                    try { mainVideo.play().catch(() => {}); } catch (e) {}
                }
                mainVideo.style.display = 'block';
                mainImg.style.display = 'none';
                syncMultiviewWebRtcBinding(topCamId, studioWebRtcStream);
            } else {
                const isMainHoldingLocalWc = Boolean(
                    mainVideo.srcObject
                    && (mainVideo.srcObject === webcamStream || mainVideo.srcObject === cam1LocalWebcamStream || mainVideo.srcObject === cam2LocalWebcamStream || mainVideo.srcObject === screenStream)
                    && _isMediaStreamLive(mainVideo.srcObject)
                );
                if (!isMainHoldingLocalWc && mainVideo.srcObject) {
                    mainVideo.srcObject = null;
                }
                mainVideo.style.display = 'none';
                const mvImg = document.getElementById(topCamId === 1 ? 'cam1MultiviewImg' : 'cam2MultiviewImg');
                if (mvImg && mvImg.src && mvImg.complete && mvImg.naturalWidth > 0) {
                    mainImg.src = mvImg.src;
                    if (mvImg.dataset && mvImg.dataset.frameSourceUrl && mainImg.dataset) {
                        mainImg.dataset.frameSourceUrl = mvImg.dataset.frameSourceUrl;
                    }
                } else {
                    requestImmediateStudioFramePump(topCamId);
                }
                mainImg.style.display = 'block';
            }
        }

        if (subWrap && subVideo && subImg) {
            if (layout === 'single') {
                subWrap.style.display = 'none';
            } else {
                subWrap.style.display = 'block';
                if (layout === 'pip') {
                    const pos = camSwitcherState.pip_position || 'bottom-right';
                    subWrap.style.width = '30%';
                    subWrap.style.height = '30%';
                    subWrap.style.borderRadius = '12px';
                    subWrap.style.border = '2.5px solid #38bdf8';
                    subWrap.style.boxShadow = '0 8px 24px rgba(0,0,0,0.6)';
                    subWrap.style.top = pos.includes('top') ? '3.5%' : 'auto';
                    subWrap.style.bottom = pos.includes('bottom') ? '14%' : 'auto';
                    subWrap.style.left = pos.includes('left') ? '3.5%' : 'auto';
                    subWrap.style.right = pos.includes('right') ? '3.5%' : 'auto';
                    if (subBadge) subBadge.innerText = `보조 · 카메라 ${secondCamId}`;
                } else if (layout === 'split_v') {
                    subWrap.style.top = '50%';
                    subWrap.style.bottom = 'auto';
                    subWrap.style.left = '0%';
                    subWrap.style.right = 'auto';
                    subWrap.style.width = '100%';
                    subWrap.style.height = '50%';
                    subWrap.style.borderRadius = '0px';
                    subWrap.style.border = 'none';
                    subWrap.style.borderTop = '2px solid #38bdf8';
                    subWrap.style.boxShadow = 'none';
                    if (subBadge) subBadge.innerText = '🔎 카메라 2 (하단)';
                } else if (layout === 'split_h') {
                    subWrap.style.top = '0%';
                    subWrap.style.bottom = 'auto';
                    subWrap.style.left = '50%';
                    subWrap.style.right = 'auto';
                    subWrap.style.width = '50%';
                    subWrap.style.height = '100%';
                    subWrap.style.borderRadius = '0px';
                    subWrap.style.border = 'none';
                    subWrap.style.borderLeft = '2px solid #38bdf8';
                    subWrap.style.boxShadow = 'none';
                    if (subBadge) subBadge.innerText = '🔎 카메라 2 (우측)';
                }

                if (secondWebcam && _isMediaStreamLive(secondWebcam)) {
                    if (subVideo.srcObject !== secondWebcam) subVideo.srcObject = secondWebcam;
                    subVideo.style.objectFit = 'cover';
                    subVideo.classList.toggle('mirrored', !!isMirrored);
                    subVideo.style.display = 'block';
                    subImg.style.display = 'none';
                } else if (
                    secondCamId === studioWebRtcCamSlot
                    && studioWebRtcStream
                    && _isMediaStreamLive(studioWebRtcStream)
                ) {
                    subVideo.muted = true;
                    subVideo.playsInline = true;
                    subVideo.style.objectFit = 'cover';
                    subVideo.classList.toggle('mirrored', !!isMirrored);
                    if (subVideo.srcObject !== studioWebRtcStream) {
                        subVideo.srcObject = studioWebRtcStream;
                        try { subVideo.play().catch(() => {}); } catch (e) {}
                    }
                    subVideo.style.display = 'block';
                    subImg.style.display = 'none';
                    syncMultiviewWebRtcBinding(secondCamId, studioWebRtcStream);
                } else {
                    if (subVideo.srcObject && subVideo.srcObject !== secondWebcam) {
                        subVideo.srcObject = null;
                    }
                    subVideo.style.display = 'none';
                    const subMvImg = document.getElementById(secondCamId === 1 ? 'cam1MultiviewImg' : 'cam2MultiviewImg');
                    if (subMvImg && subMvImg.src && subMvImg.complete && subMvImg.naturalWidth > 0) {
                        subImg.src = subMvImg.src;
                        if (subMvImg.dataset && subMvImg.dataset.frameSourceUrl && subImg.dataset) {
                            subImg.dataset.frameSourceUrl = subMvImg.dataset.frameSourceUrl;
                        }
                    } else if (forceReload || !subImg.src || !(subImg.complete && subImg.naturalWidth > 0)) {
                        requestImmediateStudioFramePump(secondCamId);
                    }
                    subImg.style.display = 'block';
                }
            }
        }
    }

    function applyDualCameraSwitcherUI(sw, camerasInfo) {
        if (camerasInfo && typeof camerasInfo === 'object') {
            if (camerasInfo['1'] && Object.prototype.hasOwnProperty.call(camerasInfo['1'], 'sender_telemetry')) {
                studioSenderTelemetryByCam[1] = camerasInfo['1'].sender_telemetry || null;
            }
            if (camerasInfo['2'] && Object.prototype.hasOwnProperty.call(camerasInfo['2'], 'sender_telemetry')) {
                studioSenderTelemetryByCam[2] = camerasInfo['2'].sender_telemetry || null;
            }
            if (camerasInfo['1'] && typeof camerasInfo['1'].video_profile === 'string') {
                studioVideoProfileByCam[1] = _normalizeStudioVideoProfile(camerasInfo['1'].video_profile);
            }
            if (camerasInfo['2'] && typeof camerasInfo['2'].video_profile === 'string') {
                studioVideoProfileByCam[2] = _normalizeStudioVideoProfile(camerasInfo['2'].video_profile);
            }
        }
        if (!sw) return;
        const prevCam = camSwitcherState.active_main_cam;
        const prevLayout = camSwitcherState.layout_mode;
        camSwitcherState = Object.assign({}, camSwitcherState, sw);
        const activeCam = Number(camSwitcherState.active_main_cam || 1);
        const layout = camSwitcherState.layout_mode || 'single';
        const layoutKrMap = { single: '', pip: ' · 작은창', split_v: ' · 상하', split_h: ' · 좌우' };
        const badgeText = `🔴 메인: 카메라 ${activeCam}${layoutKrMap[layout] || ''}`;

        const topBadge = document.getElementById('activeMainCamTopBadge');
        if (topBadge) {
            topBadge.innerText = badgeText;
            topBadge.style.borderColor = activeCam === 1 ? '#ef4444' : '#0284c7';
            topBadge.style.color = activeCam === 1 ? '#b91c1c' : '#0369a1';
            topBadge.style.background = activeCam === 1 ? '#fef2f2' : '#f0f9ff';
        }
        // 제거된 중복 ID (btnTopSwitchCam1, btnTopSwitchCam2 등) Null-Safe 가드
        const btnTop1 = document.getElementById('btnTopSwitchCam1');
        const btnTop2 = document.getElementById('btnTopSwitchCam2');
        if (btnTop1) btnTop1.classList.toggle('active', activeCam === 1);
        if (btnTop2) btnTop2.classList.toggle('active', activeCam === 2);

        const card1 = document.getElementById('multiviewCardCam1');
        const card2 = document.getElementById('multiviewCardCam2');
        const tally1 = document.getElementById('cam1TallyBadge');
        const tally2 = document.getElementById('cam2TallyBadge');
        if (card1 && tally1) {
            const isMain1 = (activeCam === 1 || layout === 'split_v' || layout === 'split_h');
            card1.style.borderColor = isMain1 ? '#2563eb' : '#475569';
            tally1.innerText = activeCam === 1 ? '🔵 메인' : '⚪ 보조';
            tally1.style.background = activeCam === 1 ? '#2563eb' : 'rgba(148,163,184,0.22)';
            tally1.style.color = activeCam === 1 ? '#ffffff' : '#cbd5e1';
        }
        if (card2 && tally2) {
            const isMain2 = (activeCam === 2 || layout === 'split_v' || layout === 'split_h');
            card2.style.borderColor = isMain2 ? '#2563eb' : '#475569';
            tally2.innerText = activeCam === 2 ? '🔵 메인' : '⚪ 보조';
            tally2.style.background = activeCam === 2 ? '#2563eb' : 'rgba(148,163,184,0.22)';
            tally2.style.color = activeCam === 2 ? '#ffffff' : '#cbd5e1';
        }

        ['single', 'pip', 'split_v', 'split_h'].forEach((m) => {
            const b = document.getElementById('btnCamLayout_' + m);
            if (!b) return;
            const active = (layout === m);
            b.style.borderColor = active ? '#2563eb' : '#cbd5e1';
            b.style.background = active ? '#eff6ff' : '#ffffff';
            b.style.color = active ? '#1d4ed8' : '#475569';
        });

        const pipRow = document.getElementById('pipPositionConfigRow');
        if (pipRow) pipRow.style.display = (layout === 'pip') ? 'flex' : 'none';
        const pipSel = document.getElementById('pipPositionSelect');
        if (pipSel && camSwitcherState.pip_position) pipSel.value = camSwitcherState.pip_position;

        if (camerasInfo) {
            const c1 = camerasInfo['1'] || camerasInfo[1] || {};
            const c2 = camerasInfo['2'] || camerasInfo[2] || {};
            const st1 = document.getElementById('cam1ConnStatusText');
            const st2 = document.getElementById('cam2ConnStatusText');
            const c1Active = !!(c1.active || c1.client_state === 'streaming' || cam1LocalWebcamStream || (activeCam === 1 && webcamStream));
            const c2Active = !!(c2.active || c2.client_state === 'streaming' || cam2LocalWebcamStream);
            const setStatus = (el, camObj, isAct, hasWc, slotNum) => {
                if (!el) return;
                const hasLiveRtcStats = (
                    !hasWc
                    && studioWebRtcPc
                    && studioWebRtcLiveStats
                    && Number(studioWebRtcLiveStats.camSlot) === slotNum
                    && (Date.now() - studioWebRtcLiveStats.updatedAt) < 5000
                );
                if (hasLiveRtcStats) {
                    el.innerText = formatStudioWebRtcStatsBadge(studioWebRtcLiveStats);
                    el.style.color = '#10b981';
                } else if (isAct) {
                    el.innerText = hasWc ? '웹캠' : `수신 (${camObj.fps || 0}f)`;
                    el.style.color = '#34d399';
                } else if (camObj.client_state === 'page_loaded' || camObj.client_state === 'requesting_camera') {
                    el.innerText = '권한 대기';
                    el.style.color = '#fde047';
                } else {
                    el.innerText = '대기';
                    el.style.color = '#94a3b8';
                }
            };
            setStatus(st1, c1, c1Active, !!cam1LocalWebcamStream, 1);
            setStatus(st2, c2, c2Active, !!cam2LocalWebcamStream, 2);
        }

        if (prevCam !== activeCam || prevLayout !== layout) {
            syncMainMonitorVideoSource();
        }
    }

    function initDualCameraMultiview() {
        const img1 = document.getElementById('cam1MultiviewImg');
        const img2 = document.getElementById('cam2MultiviewImg');

        function startMultiviewFramePump(imgEl, camSlot) {
            if (!imgEl) return;
            let inFlight = false;
            let lastSeq = null;
            let consecutive204 = 0;
            let abortCtrl = null;
            let timerId = null;
            let disposed = false;
            const blobUrls = [];
            const revokeTimers = new Set();

            const scheduleNext = (delayMs) => {
                if (disposed) return;
                if (timerId) clearTimeout(timerId);
                timerId = setTimeout(tick, Math.max(0, Number(delayMs) || 0));
            };

            const trackBlobUrl = (newUrl) => {
                blobUrls.push(newUrl);
                while (blobUrls.length > 2) {
                    const oldUrl = blobUrls.shift();
                    if (!oldUrl) continue;
                    const rt = setTimeout(() => {
                        revokeTimers.delete(rt);
                        try { URL.revokeObjectURL(oldUrl); } catch (e) {}
                    }, 500);
                    revokeTimers.add(rt);
                }
            };

            const applyDecodedFrame = (blobUrl, sourceUrl) => {
                imgEl.src = blobUrl;
                if (imgEl.dataset) imgEl.dataset.frameSourceUrl = sourceUrl;
                try {
                    if (!screenStream) {
                        const activeCam = Number(camSwitcherState.active_main_cam || 1);
                        const layout = camSwitcherState.layout_mode || 'single';
                        const topCamId = (layout === 'split_v' || layout === 'split_h') ? 1 : activeCam;
                        const secondCamId = (layout === 'split_v' || layout === 'split_h') ? 2 : (activeCam === 1 ? 2 : 1);
                        const topWc = topCamId === 1 ? (cam1LocalWebcamStream || webcamStream) : cam2LocalWebcamStream;
                        const secondWc = secondCamId === 1 ? (cam1LocalWebcamStream || webcamStream) : cam2LocalWebcamStream;

                        if (camSlot === topCamId && !topWc) {
                            const mainVideo = document.getElementById('monitorVideo');
                            const mainImg = document.getElementById('monitorStreamImg');
                            const hasLiveWebRtc = mainVideo && mainVideo.srcObject && mainVideo.style.display !== 'none' && mainVideo.readyState >= 2 && mainVideo.videoWidth > 0 && _isMediaStreamLive(mainVideo.srcObject);
                            if (!hasLiveWebRtc && mainImg) {
                                if (mainVideo && mainVideo.style.display !== 'none') mainVideo.style.display = 'none';
                                mainImg.src = blobUrl;
                                if (mainImg.dataset) mainImg.dataset.frameSourceUrl = sourceUrl;
                                if (mainImg.style.display !== 'block') mainImg.style.display = 'block';
                            }
                        }
                        if (layout !== 'single' && camSlot === secondCamId && !secondWc) {
                            const subImg = document.getElementById('subMonitorStreamImg');
                            const subVideo = document.getElementById('subMonitorVideo');
                            if (subImg) {
                                if (subVideo && subVideo.style.display !== 'none') subVideo.style.display = 'none';
                                subImg.src = blobUrl;
                                if (subImg.dataset) subImg.dataset.frameSourceUrl = sourceUrl;
                                if (subImg.style.display !== 'block') subImg.style.display = 'block';
                            }
                        }
                    }
                } catch (err) {}
            };

            const tick = async () => {
                if (disposed || inFlight) return;
                cleanupDeadLocalWebcamStreams();
                const localWc = camSlot === 1 ? cam1LocalWebcamStream : cam2LocalWebcamStream;
                const activeCamNow = Number(camSwitcherState.active_main_cam || 1);
                const layoutNow = camSwitcherState.layout_mode || 'single';
                const topCamNow = (layoutNow === 'split_v' || layoutNow === 'split_h') ? 1 : activeCamNow;
                const isMainCam = camSlot === topCamNow || (layoutNow !== 'single' && (layoutNow === 'split_v' || layoutNow === 'split_h'));
                const mainVideoEl = document.getElementById('monitorVideo');
                const mvVideoEl = document.getElementById(camSlot === 1 ? 'cam1MultiviewVideo' : 'cam2MultiviewVideo');
                const slotHasLiveWebRtc = Boolean(
                    camSlot === studioWebRtcCamSlot
                    && studioWebRtcStream
                    && _isMediaStreamLive(studioWebRtcStream)
                    && (
                        (mainVideoEl && mainVideoEl.srcObject === studioWebRtcStream && mainVideoEl.style.display !== 'none' && mainVideoEl.readyState >= 2 && mainVideoEl.videoWidth > 0)
                        || (mvVideoEl && mvVideoEl.srcObject === studioWebRtcStream && mvVideoEl.style.display !== 'none' && mvVideoEl.readyState >= 2 && mvVideoEl.videoWidth > 0)
                    )
                );
                if (localWc || slotHasLiveWebRtc || document.visibilityState === 'hidden') {
                    scheduleNext(slotHasLiveWebRtc ? 800 : 400);
                    return;
                }

                const slotActiveHint = camSlot === 1 ? lastCam1ActiveState : lastCam2ActiveState;
                if (!isMainCam && layoutNow === 'single' && lastSeq !== null && !slotActiveHint) {
                    scheduleNext(1200);
                    return;
                }

                inFlight = true;
                const ctrl = (typeof AbortController !== 'undefined') ? new AbortController() : null;
                abortCtrl = ctrl;
                const watchdogId = ctrl ? setTimeout(() => { try { ctrl.abort(); } catch (e) {} }, 2500) : null;
                let nextDelayMs = isMainCam ? 500 : 1000;
                try {
                    const fetchStartMs = Date.now();
                    const seqParam = lastSeq !== null ? `&after_seq=${encodeURIComponent(String(lastSeq))}` : '';
                    const rawUrl = `/api/camera/latest-frame?cam=${camSlot}${seqParam}&t=${Date.now()}`;
                    const nextUrl = typeof global.resolveStudioCameraUrl === 'function' ? global.resolveStudioCameraUrl(rawUrl, camSlot) : rawUrl;
                    const res = await global.fetch(nextUrl, {
                        cache: 'no-store',
                        credentials: 'same-origin',
                        signal: ctrl ? ctrl.signal : undefined
                    });
                    if (watchdogId) clearTimeout(watchdogId);
                    if (disposed) return;

                    const seqHdr = res.headers && typeof res.headers.get === 'function' ? res.headers.get('X-Frame-Seq') : null;
                    const actHdr = res.headers && typeof res.headers.get === 'function' ? res.headers.get('X-Camera-Active') : null;
                    const parsedSeq = (seqHdr !== null && seqHdr !== '' && /^\d+$/.test(seqHdr.trim())) ? parseInt(seqHdr.trim(), 10) : null;
                    const isCamActive = actHdr === '1';

                    if (res.status === 204) {
                        if (parsedSeq !== null) lastSeq = parsedSeq;
                        consecutive204 = Math.min(consecutive204 + 1, 20);
                        if (isMainCam && isCamActive) {
                            nextDelayMs = consecutive204 <= 2 ? 120 : (consecutive204 <= 5 ? 250 : 450);
                        } else {
                            nextDelayMs = isMainCam ? 600 : 1200;
                        }
                    } else if (res.ok && res.status === 200) {
                        const blob = await res.blob();
                        const fetchRttMs = Math.max(1, Date.now() - fetchStartMs);
                        if (disposed) return;
                        if (blob && blob.size > 0 && typeof URL !== 'undefined' && typeof URL.createObjectURL === 'function') {
                            const blobUrl = URL.createObjectURL(blob);
                            let decW = 0;
                            let decH = 0;
                            const decoded = await new Promise((resolve) => {
                                const dec = new Image();
                                let settled = false;
                                const finish = (ok) => {
                                    if (settled) return;
                                    settled = true;
                                    if (ok) {
                                        decW = dec.naturalWidth || 0;
                                        decH = dec.naturalHeight || 0;
                                    }
                                    resolve(ok);
                                };
                                dec.onload = () => finish(true);
                                dec.onerror = () => finish(false);
                                dec.src = blobUrl;
                            });
                            if (disposed) {
                                try { URL.revokeObjectURL(blobUrl); } catch (e) {}
                                return;
                            }
                            if (decoded) {
                                consecutive204 = 0;
                                const nowMs = Date.now();
                                const win = studioHttpFallbackWindows[camSlot] || (studioHttpFallbackWindows[camSlot] = []);
                                win.push({ ts: nowMs, bytes: blob.size });
                                const cutoff = nowMs - 3000;
                                while (win.length > 0 && win[0].ts < cutoff) win.shift();
                                studioHttpFallbackTotals[camSlot] = Number(studioHttpFallbackTotals[camSlot] || 0) + blob.size;
                                const spanSec = win.length >= 2 ? Math.max(0.5, (nowMs - win[0].ts) / 1000) : 1.0;
                                let sumBytes = 0;
                                for (let i = 0; i < win.length; i++) sumBytes += win[i].bytes;
                                const httpKbps = Math.round(((sumBytes * 8) / (spanSec * 1000)) * 10) / 10;
                                studioHttpFallbackStats[camSlot] = {
                                    camSlot: camSlot,
                                    width: decW,
                                    height: decH,
                                    fps: Math.round((win.length / spanSec) * 10) / 10,
                                    kbps: httpKbps,
                                    mbps: Math.round((httpKbps / 1000) * 100) / 100,
                                    kbPerSec: Math.round(httpKbps / 8),
                                    avgFrameKb: Math.round((sumBytes / Math.max(1, win.length)) / 102.4) / 10,
                                    totalBytesMB: Math.round((studioHttpFallbackTotals[camSlot] / (1024 * 1024)) * 100) / 100,
                                    rttMs: fetchRttMs,
                                    updatedAt: nowMs
                                };
                                trackBlobUrl(blobUrl);
                                applyDecodedFrame(blobUrl, nextUrl);
                                if (parsedSeq !== null) lastSeq = parsedSeq;
                                nextDelayMs = (isMainCam && (isCamActive || (parsedSeq !== null && parsedSeq > 0)))
                                    ? 80
                                    : (isMainCam ? 500 : 1000);
                            } else {
                                try { URL.revokeObjectURL(blobUrl); } catch (e) {}
                                nextDelayMs = isMainCam ? 350 : 1000;
                            }
                        }
                    } else {
                        nextDelayMs = isMainCam ? 450 : 1200;
                    }
                } catch (e) {
                    if (watchdogId) clearTimeout(watchdogId);
                    nextDelayMs = isMainCam ? 450 : 1200;
                } finally {
                    if (abortCtrl === ctrl) abortCtrl = null;
                    inFlight = false;
                    scheduleNext(nextDelayMs);
                }
            };

            const kick = () => {
                lastSeq = null;
                consecutive204 = 0;
                if (timerId) {
                    clearTimeout(timerId);
                    timerId = null;
                }
                if (!inFlight) {
                    tick();
                }
            };

            const cleanup = () => {
                disposed = true;
                if (timerId) {
                    clearTimeout(timerId);
                    timerId = null;
                }
                if (abortCtrl) {
                    try { abortCtrl.abort(); } catch (e) {}
                    abortCtrl = null;
                }
                revokeTimers.forEach((rt) => clearTimeout(rt));
                revokeTimers.clear();
                while (blobUrls.length) {
                    const u = blobUrls.pop();
                    try { URL.revokeObjectURL(u); } catch (e) {}
                }
            };

            studioFramePumpRegistry[camSlot] = { kick, cleanup };
            tick();
        }

        startMultiviewFramePump(img1, 1);
        startMultiviewFramePump(img2, 2);
        global.addEventListener('beforeunload', () => {
            Object.keys(studioFramePumpRegistry).forEach((k) => {
                const entry = studioFramePumpRegistry[k];
                if (entry && typeof entry.cleanup === 'function') entry.cleanup();
            });
        });

        function isModalVisible(el) {
            if (!el) return false;
            if (el.getClientRects().length === 0) return false;
            const cs = global.getComputedStyle ? global.getComputedStyle(el) : null;
            if (!cs) return el.style.display !== 'none';
            return cs.display !== 'none' && cs.visibility !== 'hidden';
        }

        global.addEventListener('keydown', (ev) => {
            if (ev.key === 'Escape') {
                const modalClosePriority = [
                    // 1순위 (z-index: 20020)
                    { id: 'qrModal', close: () => closeQrModal() },
                    { id: 'vdoNinjaModal', close: () => closeVdoNinjaModal() },
                    // 2순위 (z-index: 20000)
                    { id: 'quickProductPickerModal', close: () => closeQuickProductPicker() },
                    { id: 'broadcastPrepWizardModal', close: () => global.StudioAssist && typeof global.StudioAssist.closePrepWizard === 'function' && global.StudioAssist.closePrepWizard() },
                    { id: 'audioManagerModal', close: () => typeof global.closeAudioManagerModal === 'function' && global.closeAudioManagerModal() },
                    { id: 'clipArchiveModal', close: () => global.StudioClipRecorder && typeof global.StudioClipRecorder.closeClipArchiveModal === 'function' && global.StudioClipRecorder.closeClipArchiveModal() },
                    { id: 'simulcastSelectorsModal', close: () => closeSimulcastSelectorsModal() },
                    { id: 'cloudMallConfigModal', close: () => closeCloudMallConfigModal() },
                    { id: 'broadcastHistoryModal', close: () => closeBroadcastHistoryModal() },
                    { id: 'newBroadcastModal', close: () => closeNewBroadcastModal() },
                    { id: 'lotteryModal', close: () => typeof global.closeLotteryModal === 'function' && global.closeLotteryModal() },
                    { id: 'broadcastYtMembersModal', close: () => typeof global.toggleBroadcastYtMembersModal === 'function' && global.toggleBroadcastYtMembersModal(false) },
                    { id: 'localAgentZeroTrafficModal', close: () => typeof global.closeLocalAgentZeroTrafficModal === 'function' && global.closeLocalAgentZeroTrafficModal() },
                    // 3순위 (z-index: 19000)
                    { id: 'studioControlModal', close: () => closeStudioControlModal() }
                ];
                for (const entry of modalClosePriority) {
                    const el = document.getElementById(entry.id);
                    if (isModalVisible(el)) {
                        ev.preventDefault();
                        entry.close();
                        return;
                    }
                }
            }
            if (ev.altKey && !ev.ctrlKey && !ev.metaKey) {
                if (ev.code === 'KeyS') {
                    ev.preventDefault();
                    toggleMainCameraSwitch();
                } else if (ev.code === 'Digit1') {
                    ev.preventDefault();
                    switchMainCamera(1);
                } else if (ev.code === 'Digit2') {
                    ev.preventDefault();
                    switchMainCamera(2);
                }
            }
        });
    }

    function toggleMirror() {
        isMirrored = !isMirrored;
        const vid = document.getElementById('monitorVideo');
        const img = document.getElementById('monitorStreamImg');
        const subVid = document.getElementById('subMonitorVideo');
        const subImg = document.getElementById('subMonitorStreamImg');
        const mv1Vid = document.getElementById('cam1MultiviewVideo');
        const mv2Vid = document.getElementById('cam2MultiviewVideo');
        const mv1Img = document.getElementById('cam1MultiviewImg');
        const mv2Img = document.getElementById('cam2MultiviewImg');
        const btn = document.getElementById('btnMirror');
        if (vid) vid.classList.toggle('mirrored', isMirrored);
        if (img) img.classList.toggle('mirrored', isMirrored);
        if (subVid) subVid.classList.toggle('mirrored', isMirrored);
        if (subImg) subImg.classList.toggle('mirrored', isMirrored);
        if (mv1Vid) mv1Vid.classList.toggle('mirrored', isMirrored);
        if (mv2Vid) mv2Vid.classList.toggle('mirrored', isMirrored);
        if (mv1Img) mv1Img.classList.toggle('mirrored', isMirrored);
        if (mv2Img) mv2Img.classList.toggle('mirrored', isMirrored);
        if (btn) btn.classList.toggle('active', isMirrored);
        syncChannel.postMessage({ type: 'MIRROR_TOGGLE', isMirrored: isMirrored });
        saveWidgetSettings();
    }

    function changeBgMode(mode) {
        currentBgMode = mode;
        const box = document.getElementById('viewportBox');
        const label = document.getElementById('currentBgModeLabel');
        const pattern = document.getElementById('checkerPattern');
        const sel = document.getElementById('bgModeSelect');
        if (sel) sel.value = mode;
        if (box) box.classList.remove('preview-bg-chromakey', 'preview-bg-dark');
        if (pattern) pattern.style.display = (mode === 'transparent') ? 'block' : 'none';

        if (mode === 'chromakey') {
            if (box) box.classList.add('preview-bg-chromakey');
            if (label) label.innerText = '배경: 크로마키 (#00FF00)';
        } else if (mode === 'dark') {
            if (box) box.classList.add('preview-bg-dark');
            if (label) label.innerText = '배경: 블랙 (#000000)';
        } else if (mode === 'screen') {
            if (label) label.innerText = '배경: 카메라/화면';
        } else {
            if (label) label.innerText = '배경: 투명';
        }
        syncChannel.postMessage({ type: 'BG_MODE_CHANGE', mode: mode });
        saveWidgetSettings();
    }

    // ------------------------------------------------------------------
    // 5. 상품 선택 · 화면 고정(applyPinProduct 단일화) · 재고 상세 카드 · 특가 타이머
    // ------------------------------------------------------------------
    let cachedProducts = [];

    async function loadProductList() {
        try {
            const { ok, data } = await safeFetchJson('/api/products');
            if (!ok) return;
            cachedProducts = data.products || data.items || [];
            const sel = document.getElementById('productSelect');
            if (sel) {
                const prevVal = sel.value;
                sel.innerHTML = '<option value="">-- 소개할 상품을 선택하세요 --</option>';
                cachedProducts.forEach((p) => {
                    const opt = document.createElement('option');
                    const pNum = p.num || p.db_id;
                    opt.value = pNum;
                    const stock = p.total_stock !== undefined ? p.total_stock : 0;
                    const priceFormatted = Number(p.price || 0).toLocaleString();
                    opt.text = `${pNum}번: ${p.name} (${priceFormatted}원 | 잔여: ${stock}개)`;
                    sel.appendChild(opt);
                });
                if (prevVal) sel.value = prevVal;
                renderVisualProductPicker(sel.value);
            }
            const updatedByServerPin = await checkCurrentlyPinnedProduct();
            if (!updatedByServerPin && sel && sel.value) {
                onProductSelectChange(sel.value, false);
            }
        } catch (e) {
            console.warn('상품 목록 로드 실패:', e);
        }
    }

    function renderVisualProductPicker(selectedNum) {
        const listEl = document.getElementById('visualProductPickerList');
        const countEl = document.getElementById('visualProductCountText');
        if (countEl) countEl.innerText = `${cachedProducts.length}개 상품`;
        if (!listEl) return;

        if (!cachedProducts || cachedProducts.length === 0) {
            listEl.innerHTML = `<div style="padding:14px; text-align:center; font-size:0.78rem; color:#64748b; background:#f8fafc; border:1px solid #e2e8f0; border-radius:8px;">등록된 판매 상품이 없습니다.</div>`;
            return;
        }

        listEl.innerHTML = cachedProducts.map((p) => {
            const pNum = p.num || p.db_id;
            const isSelected = selectedNum && String(pNum) === String(selectedNum);
            const stock = p.total_stock !== undefined ? Number(p.total_stock) : 0;
            const priceFormatted = Number(p.price || 0).toLocaleString();
            const imgUrl = (p.image_url || '').trim();
            const opts = Array.isArray(p.options) ? p.options : [];
            const optSummary = opts.length > 0
                ? opts.slice(0, 4).map((o) => `${o.color || ''}/${o.size || ''}(${o.stock ?? 0})`).join(', ') + (opts.length > 4 ? ' 외' : '')
                : '단일 옵션';
            return `
                <div data-product-num="${escapeStudioHtml(pNum)}" onclick="selectVisualProduct(this.dataset.productNum)" style="display:flex; align-items:center; gap:10px; padding:8px 10px; border-radius:10px; cursor:pointer; transition:all 0.15s; background:${isSelected ? '#eff6ff' : '#f8fafc'}; border:${isSelected ? '2px solid #2563eb' : '1px solid #e2e8f0'};">
                    <div style="width:68px; height:68px; border-radius:8px; overflow:hidden; background:#e2e8f0; border:1px solid #cbd5e1; flex-shrink:0; display:flex; align-items:center; justify-content:center;">
                        ${imgUrl
                            ? `<img src="${escapeStudioHtml(imgUrl)}" alt="" style="width:100%; height:100%; object-fit:cover; display:block;" onerror="this.style.display='none';" />`
                            : `<span style="font-size:1.5rem; opacity:0.6;">🛍️</span>`
                        }
                    </div>
                    <div style="flex:1; min-width:0; display:flex; flex-direction:column; gap:3px;">
                        <div style="display:flex; justify-content:space-between; align-items:center; gap:6px;">
                            <span style="font-size:0.82rem; font-weight:800; color:#0f172a; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">
                                <span style="background:${isSelected ? '#2563eb' : '#e0e7ff'}; color:${isSelected ? '#ffffff' : '#3730a3'}; font-size:0.7rem; padding:1px 6px; border-radius:5px; margin-right:5px;">${escapeStudioHtml(pNum)}번</span>${escapeStudioHtml(p.name || '')}
                            </span>
                            ${isSelected ? `<span style="font-size:0.68rem; font-weight:800; color:#1d4ed8; background:#dbeafe; border:1px solid #93c5fd; padding:1px 6px; border-radius:6px; white-space:nowrap;">📌 선택됨</span>` : ''}
                        </div>
                        <div style="display:flex; justify-content:space-between; align-items:center; font-size:0.78rem;">
                            <strong style="color:#dc2626; font-size:0.84rem;">${priceFormatted}원</strong>
                            <span style="font-size:0.72rem; font-weight:800; color:${stock <= 5 ? '#dc2626' : '#059669'};">
                                ${stock === 0 ? '품절' : `잔여 ${stock}개`}
                            </span>
                        </div>
                        <div style="font-size:0.7rem; color:#64748b; white-space:nowrap; overflow:hidden; text-overflow:ellipsis;">
                            ${escapeStudioHtml(optSummary)}
                        </div>
                    </div>
                </div>
            `;
        }).join('');
    }

    function updateQuickSelectedProductLabel(num) {
        const labelEl = document.getElementById('quickSelectedProductLabel');
        const btnEl = document.getElementById('btnQuickProductPicker');
        if (!labelEl) return;
        if (!num) {
            labelEl.innerText = '선택 없음';
            if (btnEl) btnEl.classList.remove('has-product');
            return;
        }
        const product = cachedProducts.find((p) => String(p.num) === String(num))
            || cachedProducts.find((p) => String(p.num || p.db_id) === String(num));
        if (product) {
            const actualNum = (product.num !== undefined && product.num !== null) ? product.num : num;
            labelEl.innerText = `#${actualNum} ${product.name || ''}`.trim();
        } else {
            labelEl.innerText = `${num}번`;
        }
        if (btnEl) btnEl.classList.add('has-product');
    }

    async function openQuickProductPicker() {
        const modal = document.getElementById('quickProductPickerModal');
        if (!modal) return;
        modal.style.display = 'flex';
        const inputEl = document.getElementById('quickProductSearchInput');
        if (inputEl) inputEl.value = '';
        if (!cachedProducts || cachedProducts.length === 0) {
            await loadProductList();
        }
        renderQuickProductPickerGrid('');
        if (inputEl) {
            setTimeout(() => {
                try { inputEl.focus(); } catch (e) {}
            }, 30);
        }
    }

    function closeQuickProductPicker() {
        const modal = document.getElementById('quickProductPickerModal');
        if (modal) modal.style.display = 'none';
    }

    function renderQuickProductPickerGrid(query = '') {
        const gridEl = document.getElementById('quickProductPickerGrid');
        if (!gridEl) return;
        const sel = document.getElementById('productSelect');
        const selectedNum = sel ? sel.value : '';
        const q = String(query || '').trim().toLowerCase();

        const filtered = (cachedProducts || []).filter((p) => {
            if (!q) return true;
            const pNum = String(p.num || p.db_id || '').toLowerCase();
            const pName = String(p.name || '').toLowerCase();
            return pName.includes(q) || pNum.includes(q) || `${pNum}번`.includes(q);
        });

        if (filtered.length === 0) {
            gridEl.innerHTML = `<div class="quick-product-empty">${q ? '검색 조건에 맞는 상품이 없습니다.' : '등록된 판매 상품이 없습니다.'}</div>`;
            return;
        }

        gridEl.innerHTML = filtered.map((p) => {
            const pNum = p.num || p.db_id;
            const isSelected = selectedNum && String(pNum) === String(selectedNum);
            const stock = p.total_stock !== undefined ? Number(p.total_stock) : 0;
            const priceFormatted = Number(p.live_price || p.price || 0).toLocaleString();
            const imgUrl = (p.image_url || '').trim();
            return `
                <button type="button" class="quick-product-card${isSelected ? ' is-selected' : ''}" data-product-num="${escapeStudioHtml(pNum)}" onclick="selectVisualProduct(this.dataset.productNum); closeQuickProductPicker();">
                    <div class="quick-product-thumb">
                        ${imgUrl
                            ? `<img src="${escapeStudioHtml(imgUrl)}" alt="" onerror="this.style.display='none';" />`
                            : `<span style="font-size:1.35rem; opacity:0.65;">🛍️</span>`
                        }
                    </div>
                    <div class="quick-product-meta">
                        <div class="quick-product-title-row">
                            <span class="quick-product-name">
                                <span class="quick-product-num">${escapeStudioHtml(pNum)}번</span>${escapeStudioHtml(p.name || '')}
                            </span>
                            ${isSelected ? `<span class="quick-product-pinned-badge">📌 고정 중</span>` : ''}
                        </div>
                        <div class="quick-product-price-row">
                            <span class="quick-product-price">${priceFormatted}원</span>
                            <span class="quick-product-stock${stock <= 5 ? ' is-low' : ''}">${stock === 0 ? '품절' : `잔여 ${stock}개`}</span>
                        </div>
                    </div>
                </button>
            `;
        }).join('');
    }

    function selectVisualProduct(num) {
        const sel = document.getElementById('productSelect');
        if (sel) sel.value = String(num);
        onProductSelectChange(num, true);
    }

    function onProductSelectChange(num, autoTrigger = true) {
        const card = document.getElementById('selectedProductStockCard');
        renderVisualProductPicker(num);
        updateQuickSelectedProductLabel(num);
        if (!num) {
            if (card) card.style.display = 'none';
            if (autoTrigger) clearPinProduct(true);
            return;
        }
        const product = cachedProducts.find((p) => String(p.num) === String(num))
            || cachedProducts.find((p) => String(p.num || p.db_id) === String(num));
        if (!product) {
            if (card) card.style.display = 'none';
            return;
        }
        const actualNum = (product.num !== undefined && product.num !== null) ? product.num : num;

        if (card) card.style.display = 'flex';
        const stockImg = document.getElementById('stockCardImg');
        const stockPh = document.getElementById('stockCardImgPlaceholder');
        if (stockImg && stockPh) {
            if (product.image_url && String(product.image_url).trim()) {
                stockImg.src = product.image_url;
                stockImg.style.display = 'block';
                stockPh.style.display = 'none';
            } else {
                stockImg.src = '';
                stockImg.style.display = 'none';
                stockPh.style.display = 'flex';
            }
        }
        const nameEl = document.getElementById('stockCardName');
        const priceEl = document.getElementById('stockCardPrice');
        const consEl = document.getElementById('stockCardConsumerPrice');
        if (nameEl) nameEl.innerText = `${actualNum}번. ${product.name}`;
        const liveOrSell = Number(product.live_price || product.price || 0);
        if (priceEl) priceEl.innerText = `${liveOrSell.toLocaleString()}원`;
        if (consEl) consEl.innerText = `정가 ${Number(product.consumer_price || product.price || liveOrSell).toLocaleString()}원`;

        const total = product.total_stock !== undefined ? product.total_stock : 0;
        const tag = document.getElementById('stockCardTotalTag');
        if (tag) {
            tag.innerText = `잔여 ${total}개`;
            if (total <= 5) {
                tag.style.background = '#fef2f2';
                tag.style.borderColor = '#ef4444';
                tag.style.color = '#b91c1c';
            } else {
                tag.style.background = '#ecfdf5';
                tag.style.borderColor = '#10b981';
                tag.style.color = '#047857';
            }
        }

        const optList = document.getElementById('stockCardOptionsList');
        if (optList) {
            optList.innerHTML = '';
            const options = product.options || [];
            if (options.length > 0) {
                options.forEach((opt) => {
                    const chip = document.createElement('span');
                    chip.style.cssText = 'background:#ffffff; border:1px solid #cbd5e1; border-radius:6px; padding:2px 7px; font-size:0.72rem; color:#334155; font-weight:700;';
                    const col = opt.color || opt.color_name || '';
                    const sz = opt.size || opt.size_name || '';
                    const stk = Number(opt.stock !== undefined ? opt.stock : 0);
                    chip.innerHTML = `${escapeStudioHtml(col)} ${escapeStudioHtml(sz)}: <strong style="color:${stk <= 2 ? '#dc2626' : '#0284c7'}">${stk}개</strong>`;
                    optList.appendChild(chip);
                });
            } else {
                optList.innerHTML = '<span style="font-size:0.72rem; color:#64748b;">(단일 기본 옵션)</span>';
            }
        }

        const autoPinChk = document.getElementById('toggleAutoPin');
        if (autoTrigger && (!autoPinChk || autoPinChk.checked)) {
            applyPinProduct(actualNum, true);
        }
    }

    async function checkCurrentlyPinnedProduct() {
        try {
            const { ok, data } = await safeFetchJson('/api/overlay/data');
            if (!ok) return false;
            const badge = document.getElementById('pinStatusBadge');
            const btn = document.getElementById('btnPinProduct');
            if (data.pinned_product) {
                const pNum = data.pinned_product.num || data.pinned_product.db_id;
                const sel = document.getElementById('productSelect');
                const autoPinChk = document.getElementById('toggleAutoPin');
                const userInspectingOther = Boolean(autoPinChk && !autoPinChk.checked && sel && sel.value && String(sel.value) !== String(pNum));
                if (badge) {
                    badge.innerHTML = `🔴 송출 중: ${escapeStudioHtml(pNum)}번`;
                    badge.style.color = '#b91c1c';
                    badge.style.background = '#fef2f2';
                    badge.style.border = '1px solid #fca5a5';
                }
                if (btn) {
                    btn.classList.add('active');
                    btn.innerHTML = `<span>📌 ${escapeStudioHtml(pNum)}번 송출 중</span>`;
                }
                if (userInspectingOther) {
                    return false;
                }
                if (sel && sel.value !== String(pNum)) sel.value = pNum;
                onProductSelectChange(pNum, false);
                return true;
            } else {
                if (badge) {
                    badge.innerText = '대기 중 (고정 없음)';
                    badge.style.color = '#475569';
                    badge.style.background = '#f1f5f9';
                    badge.style.border = '1px solid #cbd5e1';
                }
                if (btn) {
                    btn.classList.remove('active');
                    btn.innerHTML = '<span>📌 상품 화면에 고정</span>';
                }
                return false;
            }
        } catch (e) {
            return false;
        }
    }

    // SPEC §5.3 단일 시그니처: applyPinProduct(targetNum, isAuto = false)
    async function applyPinProduct(targetNum, isAuto = false) {
        if (!isAuto) userTouchedOverlayThisSession = true;
        const sel = document.getElementById('productSelect');
        const num = targetNum || (sel ? sel.value : null);
        if (!num) {
            toast('화면에 고정할 상품을 먼저 선택해 주세요.');
            return;
        }
        const pinnedToggle = document.getElementById('togglePinnedShow');
        if (!isAuto && pinnedToggle && !pinnedToggle.checked) {
            await syncPinnedToggles(true, false);
        }
        try {
            const res = await fetch('/api/overlay/pin-product', {
                method: 'POST',
                headers: getOverlaySyncHeaders({ 'Content-Type': 'application/json' }),
                body: JSON.stringify({ product_num: num })
            });
            if (res.ok) {
                try {
                    const pJson = await res.json();
                    updateStudioOverlayRevFromData(pJson);
                } catch (e) {}
                toast(isAuto ? `⚡ ${num}번 상품이 방송 화면에 즉시 표시되었습니다.` : `📌 ${num}번 상품이 방송 화면에 고정되었습니다.`);
                syncChannel.postMessage({ type: 'PIN_PRODUCT', product_num: num });
                const iframe = document.getElementById('overlayIframe');
                if (iframe && iframe.contentWindow) {
                    try {
                        iframe.contentWindow.postMessage({ type: 'PIN_PRODUCT', product_num: num }, '*');
                        if (typeof iframe.contentWindow.fetchOverlayData === 'function') iframe.contentWindow.fetchOverlayData();
                    } catch (err) {}
                }
                const badge = document.getElementById('pinStatusBadge');
                if (badge) {
                    badge.innerHTML = `🔴 송출 중: ${escapeStudioHtml(num)}번`;
                    badge.style.color = '#b91c1c';
                    badge.style.background = '#fef2f2';
                    badge.style.border = '1px solid #fca5a5';
                }
                const btn = document.getElementById('btnPinProduct');
                if (btn) {
                    btn.classList.add('active');
                    btn.innerHTML = `<span>📌 ${escapeStudioHtml(num)}번 송출 중</span>`;
                }
                if (isAnyDirectRtmpActive()) captureAndSendCompositeFrame(true);
            }
        } catch (e) {
            toast('상품 화면 고정 실패: ' + e.message);
        }
    }

    async function clearPinProduct(isAuto = false) {
        try {
            const res = await fetch('/api/overlay/pin-product', {
                method: 'POST',
                headers: getOverlaySyncHeaders({ 'Content-Type': 'application/json' }),
                body: JSON.stringify({ product_num: null })
            });
            if (res.ok) {
                try {
                    const pJson = await res.json();
                    updateStudioOverlayRevFromData(pJson);
                } catch (e) {}
                const sel = document.getElementById('productSelect');
                if (!isAuto && sel) sel.value = '';
                const card = document.getElementById('selectedProductStockCard');
                if (!isAuto && card) card.style.display = 'none';
                if (!isAuto) renderVisualProductPicker('');
                if (!isAuto) updateQuickSelectedProductLabel('');

                syncChannel.postMessage({ type: 'PIN_PRODUCT', product_num: null });
                const iframe = document.getElementById('overlayIframe');
                if (iframe && iframe.contentWindow) {
                    try {
                        iframe.contentWindow.postMessage({ type: 'PIN_PRODUCT', product_num: null }, '*');
                        if (typeof iframe.contentWindow.fetchOverlayData === 'function') iframe.contentWindow.fetchOverlayData();
                    } catch (err) {}
                }
                const badge = document.getElementById('pinStatusBadge');
                if (badge) {
                    badge.innerText = '대기 중 (고정 없음)';
                    badge.style.color = '#475569';
                    badge.style.background = '#f1f5f9';
                    badge.style.border = '1px solid #cbd5e1';
                }
                const btn = document.getElementById('btnPinProduct');
                if (btn) {
                    btn.classList.remove('active');
                    btn.innerHTML = '<span>📌 상품 화면에 고정</span>';
                }
                if (isAnyDirectRtmpActive()) captureAndSendCompositeFrame(true);
                if (!isAuto) toast('상품 화면 고정이 해제되었습니다.');
            }
        } catch (e) {}
    }

    async function startTimer(minutes) {
        const labelInput = document.getElementById('timerLabelInput');
        const label = (labelInput ? labelInput.value.trim() : '') || '⚡ 타임특가 마감까지';
        try {
            const timerToggle = document.getElementById('toggleTimerShow');
            if (timerToggle && !timerToggle.checked) {
                await syncTimerToggles(true);
            }
            const { ok, data } = await safeFetchJson('/api/overlay/timer', {
                method: 'POST',
                headers: getOverlaySyncHeaders({ 'Content-Type': 'application/json' }),
                body: JSON.stringify({ active: true, minutes: minutes, label: label })
            });
            if (ok) {
                updateStudioOverlayRevFromData(data);
                toast(`⚡ ${minutes}분 특가 타이머가 시작되었습니다.`);
                syncChannel.postMessage({ type: 'TIMER_CHANGE', active: true, minutes: minutes, label: label });
                const iframe = document.getElementById('overlayIframe');
                if (iframe && iframe.contentWindow) {
                    try {
                        iframe.contentWindow.postMessage({ type: 'TIMER_CHANGE', active: true, minutes: minutes, label: label }, '*');
                        if (typeof iframe.contentWindow.fetchOverlayData === 'function') await iframe.contentWindow.fetchOverlayData();
                    } catch (e) {}
                }
                if (isAnyDirectRtmpActive()) captureAndSendCompositeFrame(true);
            } else {
                toast(data.message || '특가 타이머 시작에 실패했습니다.');
            }
        } catch (err) {
            toast('특가 타이머 시작 오류: ' + (err && err.message ? err.message : ''));
        }
    }

    async function stopTimer() {
        try {
            const { ok, data } = await safeFetchJson('/api/overlay/timer', {
                method: 'POST',
                headers: getOverlaySyncHeaders({ 'Content-Type': 'application/json' }),
                body: JSON.stringify({ active: false })
            });
            if (ok) {
                updateStudioOverlayRevFromData(data);
                toast('⏹️ 방송 화면 특가 타이머가 종료되었습니다.');
                syncChannel.postMessage({ type: 'TIMER_CHANGE', active: false });
                const iframe = document.getElementById('overlayIframe');
                if (iframe && iframe.contentWindow) {
                    try {
                        iframe.contentWindow.postMessage({ type: 'TIMER_CHANGE', active: false }, '*');
                        if (typeof iframe.contentWindow.fetchOverlayData === 'function') await iframe.contentWindow.fetchOverlayData();
                    } catch (e) {}
                }
                if (isAnyDirectRtmpActive()) captureAndSendCompositeFrame(true);
            } else {
                toast(data.message || '특가 타이머 종료에 실패했습니다.');
            }
        } catch (err) {
            toast('특가 타이머 종료 오류: ' + (err && err.message ? err.message : ''));
        }
    }

    // ------------------------------------------------------------------
    // 6. 상단 자막 · 디자인 · 위젯 토글 · 로고 · 외부 이미지 (Null-Safe)
    // ------------------------------------------------------------------
    async function sendTickerMessage() {
        userTouchedOverlayThisSession = true;
        const inp = document.getElementById('tickerInput');
        const msg = inp ? inp.value.trim() : '';
        if (!msg) {
            toast('송출할 안내 자막 문구를 입력해 주세요.');
            if (inp) inp.focus();
            return;
        }
        try {
            const tickerToggle = document.getElementById('toggleTicker');
            if (tickerToggle && !tickerToggle.checked) {
                await syncTickerToggles(true);
            }
            const { ok, data } = await safeFetchJson('/api/overlay/ticker', {
                method: 'POST',
                headers: getOverlaySyncHeaders({ 'Content-Type': 'application/json' }),
                body: JSON.stringify({ message: msg })
            });
            if (ok) {
                updateStudioOverlayRevFromData(data);
                toast('📢 상단 안내 자막이 방송 화면에 적용되었습니다.');
                syncChannel.postMessage({ type: 'TICKER_CHANGE', message: msg });
                const iframe = document.getElementById('overlayIframe');
                if (iframe && iframe.contentWindow) {
                    try {
                        iframe.contentWindow.postMessage({ type: 'TICKER_CHANGE', message: msg }, '*');
                        if (typeof iframe.contentWindow.fetchOverlayData === 'function') await iframe.contentWindow.fetchOverlayData();
                    } catch (e) {}
                }
                if (isAnyDirectRtmpActive()) captureAndSendCompositeFrame(true);
            } else {
                toast(data.message || '상단 안내 자막 적용에 실패했습니다.');
            }
        } catch (err) {
            toast('상단 안내 자막 적용 오류: ' + (err && err.message ? err.message : ''));
        }
    }

    function setQuickTicker(text) {
        const inp = document.getElementById('tickerInput');
        if (inp) inp.value = text;
        sendTickerMessage();
    }

    let currentCustomImageUrl = '';
    function onCustomImageToggle() {
        const toggle = document.getElementById('toggleCustomImage');
        const isChecked = toggle ? toggle.checked : false;
        updateCustomImageBadge(isChecked);
        saveWidgetSettings();
    }

    function updateCustomImageBadge(active) {
        const badge = document.getElementById('customImageStatusBadge');
        if (!badge) return;
        badge.innerText = active ? '송출 활성' : '미사용';
        badge.style.color = active ? '#047857' : '#64748b';
        badge.style.background = active ? '#ecfdf5' : '#ffffff';
        badge.style.border = active ? '1px solid #6ee7b7' : '1px solid #cbd5e1';
    }

    async function uploadCustomImageFile(input) {
        if (!input || !input.files || !input.files[0]) return;
        const file = input.files[0];
        const formData = new FormData();
        formData.append('file', file);
        try {
            const { ok, data } = await safeFetchJson('/api/overlay/upload-image', { method: 'POST', body: formData });
            if (ok && data.status === 'ok') {
                currentCustomImageUrl = data.url;
                const urlInput = document.getElementById('customImageUrlInput');
                if (urlInput) urlInput.value = data.url;
                updateCustomImagePreview(data.url, file.name);
                const toggle = document.getElementById('toggleCustomImage');
                if (toggle) toggle.checked = true;
                updateCustomImageBadge(true);
                saveWidgetSettings();
                toast('🖼️ 외부 이미지가 적용되었습니다.');
            } else {
                toast('이미지 업로드 실패: ' + (data.message || '오류'));
            }
        } catch (err) {
            toast('이미지 업로드 오류: ' + err.message);
        }
    }

    function applyCustomImageUrl() {
        const urlInput = document.getElementById('customImageUrlInput');
        const url = urlInput ? urlInput.value.trim() : '';
        if (!url) {
            toast('이미지 주소(URL)를 입력해 주세요.');
            return;
        }
        currentCustomImageUrl = url;
        updateCustomImagePreview(url, '외부 웹 이미지');
        const toggle = document.getElementById('toggleCustomImage');
        if (toggle) toggle.checked = true;
        updateCustomImageBadge(true);
        saveWidgetSettings();
        toast('🖼️ 외부 이미지가 적용되었습니다.');
    }

    function updateCustomImagePreview(url, name) {
        const box = document.getElementById('customImagePreviewBox');
        const img = document.getElementById('customImagePreview');
        const nameEl = document.getElementById('customImageName');
        const btnRemove = document.getElementById('btnRemoveCustomImage');
        if (url) {
            if (img) img.src = url;
            if (nameEl) nameEl.innerText = name || url;
            if (box) box.style.display = 'block';
            if (btnRemove) btnRemove.style.display = 'inline-block';
        } else {
            if (box) box.style.display = 'none';
            if (btnRemove) btnRemove.style.display = 'none';
        }
    }

    function removeCustomImage() {
        currentCustomImageUrl = '';
        const urlInput = document.getElementById('customImageUrlInput');
        if (urlInput) urlInput.value = '';
        const fileInput = document.getElementById('customImageFileInput');
        if (fileInput) fileInput.value = '';
        updateCustomImagePreview('', '');
        const toggle = document.getElementById('toggleCustomImage');
        if (toggle) toggle.checked = false;
        updateCustomImageBadge(false);
        saveWidgetSettings();
    }

    function onCustomImageSizeChange(val) {
        const widthValEl = document.getElementById('customImageWidthVal');
        if (widthValEl) widthValEl.innerText = val + 'px';
        saveWidgetSettings();
    }

    function onCustomImageOpacityChange(val) {
        const opacityValEl = document.getElementById('customImageOpacityVal');
        if (opacityValEl) opacityValEl.innerText = val + '%';
        saveWidgetSettings();
    }

    let currentLogoUrl = '';
    function syncLogoToggles(checked) {
        const t1 = document.getElementById('toggleLogoShow');
        const t2 = document.getElementById('toggleLogoQuick');
        if (t1) t1.checked = checked;
        if (t2) t2.checked = checked;
        updateLogoStatusBadge(checked);
        saveWidgetSettings();
    }

    function updateLogoStatusBadge(active) {
        const badge = document.getElementById('logoStatusBadge');
        if (!badge) return;
        badge.innerText = active ? '송출 중' : '숨김';
        badge.style.color = active ? '#be185d' : '#64748b';
        badge.style.background = active ? '#fdf2f8' : '#ffffff';
        badge.style.border = active ? '1px solid #f9a8d4' : '1px solid #cbd5e1';
    }

    async function uploadLogoFile(input) {
        if (!input || !input.files || !input.files[0]) return;
        const file = input.files[0];
        const formData = new FormData();
        formData.append('file', file);
        try {
            const { ok, data } = await safeFetchJson('/api/overlay/upload-image', { method: 'POST', body: formData });
            if (ok && data.status === 'ok') {
                currentLogoUrl = data.url;
                const urlInput = document.getElementById('logoUrlInput');
                if (urlInput) urlInput.value = data.url;
                updateLogoPreview(data.url, file.name);
                syncLogoToggles(true);
                toast('🏷️ 브랜드 로고가 업로드되어 화면에 적용되었습니다.');
            } else {
                toast('로고 업로드 실패: ' + (data.message || '오류'));
            }
        } catch (err) {
            toast('로고 업로드 오류: ' + err.message);
        }
    }

    function applyLogoUrl() {
        const urlInput = document.getElementById('logoUrlInput');
        const url = urlInput ? urlInput.value.trim() : '';
        if (!url) {
            toast('로고 이미지 주소를 입력해 주세요.');
            return;
        }
        currentLogoUrl = url;
        updateLogoPreview(url, '웹 로고 이미지');
        syncLogoToggles(true);
        toast('🏷️ 로고 이미지가 화면에 적용되었습니다.');
    }

    function updateLogoPreview(url, name) {
        const box = document.getElementById('logoPreviewBox');
        const img = document.getElementById('logoPreviewImg');
        const nameEl = document.getElementById('logoPreviewName');
        const btnRemove = document.getElementById('btnRemoveLogo');
        if (url) {
            if (img) img.src = url;
            if (nameEl) nameEl.innerText = name || url;
            if (box) box.style.display = 'block';
            if (btnRemove) btnRemove.style.display = 'inline-block';
        } else {
            if (box) box.style.display = 'none';
            if (btnRemove) btnRemove.style.display = 'none';
        }
    }

    function removeLogoImage() {
        currentLogoUrl = '';
        const urlInput = document.getElementById('logoUrlInput');
        if (urlInput) urlInput.value = '';
        const fileInput = document.getElementById('logoFileInput');
        if (fileInput) fileInput.value = '';
        updateLogoPreview('', '');
        saveWidgetSettings();
        toast('로고 이미지가 제거되었습니다.');
    }

    function onLogoWidthChange(val) {
        const el = document.getElementById('logoWidthVal');
        if (el) el.innerText = val + 'px';
        saveWidgetSettings();
    }

    function onLogoOffsetChange() {
        const xSlider = document.getElementById('logoOffsetXSlider');
        const ySlider = document.getElementById('logoOffsetYSlider');
        const xVal = document.getElementById('logoOffsetXVal');
        const yVal = document.getElementById('logoOffsetYVal');
        if (xVal && xSlider) xVal.innerText = xSlider.value + 'px';
        if (yVal && ySlider) yVal.innerText = ySlider.value + 'px';
        saveWidgetSettings();
    }

    function onLogoOpacityChange(val) {
        const el = document.getElementById('logoOpacityVal');
        if (el) el.innerText = val + '%';
        saveWidgetSettings();
    }

    function setOverlayScaleUI(type, val) {
        const num = Math.max(80, Math.min(180, parseInt(val, 10) || (type === 'product' ? 125 : 120)));
        if (type === 'product') {
            const s1 = document.getElementById('productScaleSlider');
            const s2 = document.getElementById('productScaleSliderTab2');
            const v1 = document.getElementById('productScaleVal');
            const v2 = document.getElementById('productScaleValTab2');
            if (s1) s1.value = num;
            if (s2) s2.value = num;
            if (v1) v1.innerText = num + '%';
            if (v2) v2.innerText = num + '%';
        } else {
            const s1 = document.getElementById('tickerScaleSlider');
            const s2 = document.getElementById('tickerScaleSliderTab3');
            const v1 = document.getElementById('tickerScaleVal');
            const v2 = document.getElementById('tickerScaleValTab3');
            if (s1) s1.value = num;
            if (s2) s2.value = num;
            if (v1) v1.innerText = num + '%';
            if (v2) v2.innerText = num + '%';
        }
    }

    function onOverlayScaleChange(type, val) {
        setOverlayScaleUI(type, val);
        saveWidgetSettings();
    }

    function updatePinnedVisStatusUI(checked) {
        const badge = document.getElementById('pinnedVisStatusBadge');
        const quickBadge = document.getElementById('productQuickStatusBadge');
        const btnShow = document.getElementById('btnShowPinnedLive');
        const btnHide = document.getElementById('btnHidePinnedLive');
        if (badge) {
            badge.innerText = checked ? '🟢 화면 표시 중' : '⚪ 화면 숨김';
            badge.style.color = checked ? '#047857' : '#b91c1c';
            badge.style.background = checked ? '#ecfdf5' : '#fef2f2';
            badge.style.borderColor = checked ? '#6ee7b7' : '#fecaca';
        }
        if (quickBadge) {
            quickBadge.innerText = checked ? '표시 중' : '숨김';
            quickBadge.classList.toggle('is-on', !!checked);
            quickBadge.classList.toggle('is-off', !checked);
        }
        if (btnShow && btnHide) {
            btnShow.classList.toggle('active', !!checked);
            btnHide.classList.toggle('active', !checked);
        }
    }

    let cleanOverlaysOffApplied = false;
    let userTouchedOverlayThisSession = false;
    global.__markStudioOverlayTouched = () => { userTouchedOverlayThisSession = true; };

    function applyCleanOverlaysOffState(force = false) {
        if (!force && (cleanOverlaysOffApplied || userTouchedOverlayThisSession)) return;
        cleanOverlaysOffApplied = true;
        global.__studioCleanOverlaysApplied = true;
        [
            'togglePinnedShow', 'togglePinnedQuick', 'togglePinnedBottomQuick', 'toggleProductQuick', 'toggleProduct',
            'toggleTicker', 'toggleTickerQuick', 'toggleTickerStyle',
            'toggleTimerShow', 'toggleTimerQuick', 'toggleTimerBottomQuick',
            'toggleToast', 'toggleToastQuick',
            'toggleTelemetryShow', 'toggleSceneBadgeShow',
            'toggleLogoShow', 'toggleLogoQuick', 'toggleCustomImage'
        ].forEach((id) => {
            const el = document.getElementById(id);
            if (el) el.checked = false;
        });
        updatePinnedVisStatusUI(false);
        updateTickerStatusBadgeUI(false);
        if (typeof updateCustomImageBadge === 'function') updateCustomImageBadge(false);
        if (typeof updateLogoStatusBadge === 'function') updateLogoStatusBadge(false);
        if (global.StudioAssist && typeof global.StudioAssist.resetSceneSelectionUI === 'function') {
            global.StudioAssist.resetSceneSelectionUI();
        }
        saveWidgetSettings(true);
    }

    global.hideAllStudioOverlays = () => applyCleanOverlaysOffState(true);

    function hideAllOverlaysForCleanCameraStart() {
        applyCleanOverlaysOffState();
    }

    async function syncPinnedToggles(checked, showNotice = false) {
        userTouchedOverlayThisSession = true;
        ['togglePinnedShow', 'togglePinnedQuick', 'togglePinnedBottomQuick', 'toggleProductQuick', 'toggleProduct'].forEach((id) => {
            const el = document.getElementById(id);
            if (el) el.checked = !!checked;
        });
        updatePinnedVisStatusUI(!!checked);
        await saveWidgetSettings(true);
        if (checked) {
            const sel = document.getElementById('productSelect');
            let targetNum = sel && sel.value ? String(sel.value).trim() : '';
            if (!targetNum && Array.isArray(cachedProducts) && cachedProducts.length > 0) {
                const firstProd = cachedProducts[0];
                targetNum = String(firstProd.num !== undefined && firstProd.num !== null ? firstProd.num : (firstProd.db_id || '')).trim();
                if (targetNum && sel) {
                    sel.value = targetNum;
                    onProductSelectChange(targetNum, false);
                }
            }
            if (targetNum) {
                try {
                    const res = await fetch('/api/overlay/pin-product', {
                        method: 'POST',
                        headers: getOverlaySyncHeaders({ 'Content-Type': 'application/json' }),
                        body: JSON.stringify({ product_num: targetNum })
                    });
                    if (res.ok) {
                        try {
                            const pJson = await res.json();
                            updateStudioOverlayRevFromData(pJson);
                        } catch (e) {}
                        syncChannel.postMessage({ type: 'PIN_PRODUCT', product_num: targetNum });
                        const iframe = document.getElementById('overlayIframe');
                        if (iframe && iframe.contentWindow) {
                            try {
                                iframe.contentWindow.postMessage({ type: 'PIN_PRODUCT', product_num: targetNum }, '*');
                                if (typeof iframe.contentWindow.fetchOverlayData === 'function') {
                                    await iframe.contentWindow.fetchOverlayData();
                                }
                            } catch (err) {}
                        }
                        const badge = document.getElementById('pinStatusBadge');
                        if (badge) {
                            badge.innerHTML = `🔴 송출 중: ${escapeStudioHtml(targetNum)}번`;
                            badge.style.color = '#b91c1c';
                            badge.style.background = '#fef2f2';
                            badge.style.border = '1px solid #fca5a5';
                        }
                        const btn = document.getElementById('btnPinProduct');
                        if (btn) {
                            btn.classList.add('active');
                            btn.innerHTML = `<span>📌 ${escapeStudioHtml(targetNum)}번 송출 중</span>`;
                        }
                    }
                } catch (e) {}
            }
        }
        if (isAnyDirectRtmpActive()) captureAndSendCompositeFrame(true);
        if (showNotice) toast(checked ? '👁️ 방송 화면에 상품 카드를 표시합니다.' : '🙈 방송 화면에서 상품 카드를 숨겼습니다.');
    }

    async function syncProductToggles(checked, showNotice = false) {
        return syncPinnedToggles(checked, showNotice);
    }

    async function syncTimerToggles(checked) {
        userTouchedOverlayThisSession = true;
        ['toggleTimerShow', 'toggleTimerQuick', 'toggleTimerBottomQuick'].forEach((id) => {
            const el = document.getElementById(id);
            if (el) el.checked = !!checked;
        });
        await saveWidgetSettings(true);
        if (isAnyDirectRtmpActive()) captureAndSendCompositeFrame(true);
    }

    function updateTickerStatusBadgeUI(checked) {
        const badge = document.getElementById('tickerStatusBadge');
        const quickBadge = document.getElementById('tickerQuickStatusBadge');
        if (badge) {
            badge.innerText = checked ? '송출 중' : '숨김';
            badge.style.color = checked ? '#047857' : '#b91c1c';
            badge.style.background = checked ? '#ecfdf5' : '#fef2f2';
            badge.style.borderColor = checked ? '#6ee7b7' : '#fecaca';
        }
        if (quickBadge) {
            quickBadge.innerText = checked ? '송출 중' : '숨김';
            quickBadge.classList.toggle('is-on', !!checked);
            quickBadge.classList.toggle('is-off', !checked);
        }
    }

    async function syncTickerToggles(checked) {
        userTouchedOverlayThisSession = true;
        ['toggleTicker', 'toggleTickerQuick', 'toggleTickerStyle'].forEach((id) => {
            const el = document.getElementById(id);
            if (el) el.checked = !!checked;
        });
        updateTickerStatusBadgeUI(!!checked);
        await saveWidgetSettings(true);
        if (isAnyDirectRtmpActive()) captureAndSendCompositeFrame(true);
    }

    async function hideTickerBanner() {
        await syncTickerToggles(false);
        toast('📢 상단 안내 자막 배너를 숨겼습니다.');
    }

    function syncToastToggles(checked) {
        userTouchedOverlayThisSession = true;
        ['toggleToast', 'toggleToastQuick'].forEach((id) => {
            const el = document.getElementById(id);
            if (el) el.checked = !!checked;
        });
        saveWidgetSettings(true);
    }

    async function saveWidgetSettings(isInternalCall = false) {
        if (!isInternalCall) userTouchedOverlayThisSession = true;
        const toastEl = document.getElementById('toggleToast');
        const toastQuickEl = document.getElementById('toggleToastQuick');
        const tickerEl = document.getElementById('toggleTicker');
        const tickerQuickEl = document.getElementById('toggleTickerQuick');
        const tickerStyleEl = document.getElementById('toggleTickerStyle');
        const timerEl = document.getElementById('toggleTimerShow');
        const timerQuickEl = document.getElementById('toggleTimerQuick');
        const timerBottomQuickEl = document.getElementById('toggleTimerBottomQuick');
        const pinnedEl = document.getElementById('togglePinnedShow');
        const pinnedQuickEl = document.getElementById('togglePinnedQuick');
        const pinnedBottomQuickEl = document.getElementById('togglePinnedBottomQuick');
        const telemetryEl = document.getElementById('toggleTelemetryShow');
        const sceneBadgeEl = document.getElementById('toggleSceneBadgeShow');
        const hostMirrorEl = document.getElementById('toggleHostMonitorMirror');
        const hostOverlayEl = document.getElementById('toggleHostMonitorOverlay');
        const posEl = document.getElementById('productPosSelect');
        const themeEl = document.getElementById('themeSelect');
        const prodScaleEl = document.getElementById('productScaleSlider') || document.getElementById('productScaleSliderTab2');
        const tickScaleEl = document.getElementById('tickerScaleSlider') || document.getElementById('tickerScaleSliderTab3');

        if (toastEl && toastQuickEl) toastQuickEl.checked = toastEl.checked;
        if (tickerEl) {
            if (tickerQuickEl) tickerQuickEl.checked = tickerEl.checked;
            if (tickerStyleEl) tickerStyleEl.checked = tickerEl.checked;
            updateTickerStatusBadgeUI(tickerEl.checked);
        }
        if (timerEl) {
            if (timerQuickEl) timerQuickEl.checked = timerEl.checked;
            if (timerBottomQuickEl) timerBottomQuickEl.checked = timerEl.checked;
        }
        if (pinnedEl) {
            if (pinnedQuickEl) pinnedQuickEl.checked = pinnedEl.checked;
            if (pinnedBottomQuickEl) pinnedBottomQuickEl.checked = pinnedEl.checked;
            const productQuickEl = document.getElementById('toggleProductQuick');
            const productEl = document.getElementById('toggleProduct');
            if (productQuickEl) productQuickEl.checked = pinnedEl.checked;
            if (productEl) productEl.checked = pinnedEl.checked;
            updatePinnedVisStatusUI(pinnedEl.checked);
        }

        const customToggleEl = document.getElementById('toggleCustomImage');
        const customPosEl = document.getElementById('customImagePosSelect');
        const customWidthEl = document.getElementById('customImageWidthSlider');
        const customOpacityEl = document.getElementById('customImageOpacitySlider');
        const customUrlEl = document.getElementById('customImageUrlInput');

        const logoToggleEl = document.getElementById('toggleLogoShow');
        const logoQuickEl = document.getElementById('toggleLogoQuick');
        const logoUrlEl = document.getElementById('logoUrlInput');
        const logoTextEl = document.getElementById('logoTextInput');
        const logoPosEl = document.getElementById('logoPosSelect');
        const logoWidthEl = document.getElementById('logoWidthSlider');
        const logoOffsetXEl = document.getElementById('logoOffsetXSlider');
        const logoOffsetYEl = document.getElementById('logoOffsetYSlider');
        const logoOpacityEl = document.getElementById('logoOpacitySlider');

        if (logoToggleEl && logoQuickEl) logoQuickEl.checked = logoToggleEl.checked;

        const settings = {
            bg_mode: currentBgMode,
            is_mirrored: isMirrored,
            host_monitor_mirrored: hostMirrorEl ? !!hostMirrorEl.checked : false,
            host_monitor_show_overlay: hostOverlayEl ? !!hostOverlayEl.checked : true,
            aspect_ratio: currentAspectRatio,
            resolution_w: currentResW,
            resolution_h: currentResH,
            product_position: posEl ? posEl.value : 'top-left',
            theme: themeEl ? themeEl.value : 'neon-dark',
            product_scale: prodScaleEl ? parseInt(prodScaleEl.value, 10) : 125,
            ticker_scale: tickScaleEl ? parseInt(tickScaleEl.value, 10) : 120,
            show_toast: toastEl ? toastEl.checked : false,
            show_ticker: tickerEl ? tickerEl.checked : false,
            show_timer: timerEl ? timerEl.checked : false,
            show_pinned: pinnedEl ? pinnedEl.checked : false,
            show_telemetry: telemetryEl ? telemetryEl.checked : false,
            show_scene_badge: sceneBadgeEl ? sceneBadgeEl.checked : false,
            show_custom_image: customToggleEl ? customToggleEl.checked : false,
            custom_image_url: customUrlEl ? customUrlEl.value.trim() : (currentCustomImageUrl || ''),
            custom_image_pos: customPosEl ? customPosEl.value : 'top-right',
            custom_image_width: customWidthEl ? parseInt(customWidthEl.value, 10) : 250,
            custom_image_opacity: customOpacityEl ? parseInt(customOpacityEl.value, 10) : 100,
            show_logo: logoToggleEl ? logoToggleEl.checked : false,
            logo_url: logoUrlEl ? logoUrlEl.value.trim() : (currentLogoUrl || ''),
            logo_text: logoTextEl ? logoTextEl.value.trim() : '라이브 커머스',
            logo_pos: logoPosEl ? logoPosEl.value : 'top-right',
            logo_width: logoWidthEl ? parseInt(logoWidthEl.value, 10) : 200,
            logo_offset_x: logoOffsetXEl ? parseInt(logoOffsetXEl.value, 10) : 35,
            logo_offset_y: logoOffsetYEl ? parseInt(logoOffsetYEl.value, 10) : 30,
            logo_opacity: logoOpacityEl ? parseInt(logoOpacityEl.value, 10) : 100
        };

        syncChannel.postMessage({ type: 'SETTINGS_UPDATE', settings: settings });
        const iframe = document.getElementById('overlayIframe');
        if (iframe && iframe.contentWindow) {
            try { iframe.contentWindow.postMessage({ type: 'SETTINGS_UPDATE', settings: settings }, '*'); } catch (e) {}
        }
        try {
            const sRes = await fetch('/api/overlay/settings', {
                method: 'POST',
                headers: getOverlaySyncHeaders({ 'Content-Type': 'application/json' }),
                body: JSON.stringify(settings)
            });
            if (sRes && sRes.ok) {
                try {
                    const sJson = await sRes.json();
                    updateStudioOverlayRevFromData(sJson);
                } catch (e) {}
            }
        } catch (e) {}
        if (isAnyDirectRtmpActive()) captureAndSendCompositeFrame(true);
    }

    async function loadInitialSettings() {
        try {
            const { ok, data } = await safeFetchJson('/api/overlay/settings');
            if (!ok) return;
            const s = data.settings || {};
            const selForQuick = document.getElementById('productSelect');
            if (selForQuick) updateQuickSelectedProductLabel(selForQuick.value);

            const hasActiveCamNow = !!(isMobileActive || webcamStream || screenStream || (vdoNinjaConfig && vdoNinjaConfig.receiver && vdoNinjaConfig.receiver.connected));
            if (hasActiveCamNow) changeBgMode('screen');
            else if (s.bg_mode) changeBgMode(s.bg_mode);

            const posEl = document.getElementById('productPosSelect');
            if (posEl && s.product_position) posEl.value = s.product_position;
            const themeEl = document.getElementById('themeSelect');
            if (themeEl && s.theme) themeEl.value = s.theme;
            if (s.product_scale !== undefined) setOverlayScaleUI('product', s.product_scale);
            if (s.ticker_scale !== undefined) setOverlayScaleUI('ticker', s.ticker_scale);

            const tickerInputEl = document.getElementById('tickerInput');
            if (tickerInputEl && s.ticker_message) tickerInputEl.value = s.ticker_message;

            const hostMirrorEl = document.getElementById('toggleHostMonitorMirror');
            const hostOverlayEl = document.getElementById('toggleHostMonitorOverlay');
            if (hostMirrorEl && s.host_monitor_mirrored !== undefined) hostMirrorEl.checked = !!s.host_monitor_mirrored;
            if (hostOverlayEl && s.host_monitor_show_overlay !== undefined) hostOverlayEl.checked = (s.host_monitor_show_overlay !== false);

            const customPosEl = document.getElementById('customImagePosSelect');
            const customWidthEl = document.getElementById('customImageWidthSlider');
            const customOpacityEl = document.getElementById('customImageOpacitySlider');
            const customUrlEl = document.getElementById('customImageUrlInput');
            if (customPosEl && s.custom_image_pos) customPosEl.value = s.custom_image_pos;
            if (customWidthEl && s.custom_image_width) {
                customWidthEl.value = s.custom_image_width;
                const wVal = document.getElementById('customImageWidthVal');
                if (wVal) wVal.innerText = s.custom_image_width + 'px';
            }
            if (customOpacityEl && s.custom_image_opacity !== undefined) {
                customOpacityEl.value = s.custom_image_opacity;
                const oVal = document.getElementById('customImageOpacityVal');
                if (oVal) oVal.innerText = s.custom_image_opacity + '%';
            }
            if (customUrlEl && s.custom_image_url) {
                customUrlEl.value = s.custom_image_url;
                currentCustomImageUrl = s.custom_image_url;
                updateCustomImagePreview(s.custom_image_url, '저장된 이미지');
            }

            const logoUrlEl = document.getElementById('logoUrlInput');
            const logoTextEl = document.getElementById('logoTextInput');
            const logoPosEl = document.getElementById('logoPosSelect');
            const logoWidthEl = document.getElementById('logoWidthSlider');
            const logoOffsetXEl = document.getElementById('logoOffsetXSlider');
            const logoOffsetYEl = document.getElementById('logoOffsetYSlider');
            const logoOpacityEl = document.getElementById('logoOpacitySlider');

            if (logoUrlEl && s.logo_url !== undefined) {
                logoUrlEl.value = s.logo_url;
                currentLogoUrl = s.logo_url;
                if (s.logo_url) updateLogoPreview(s.logo_url, '저장된 로고');
            }
            if (logoTextEl && s.logo_text !== undefined) logoTextEl.value = s.logo_text;
            if (logoPosEl && s.logo_pos) logoPosEl.value = s.logo_pos;
            if (logoWidthEl && s.logo_width) {
                logoWidthEl.value = s.logo_width;
                const lwVal = document.getElementById('logoWidthVal');
                if (lwVal) lwVal.innerText = s.logo_width + 'px';
            }
            if (logoOffsetXEl && s.logo_offset_x !== undefined) {
                logoOffsetXEl.value = s.logo_offset_x;
                const lxVal = document.getElementById('logoOffsetXVal');
                if (lxVal) lxVal.innerText = s.logo_offset_x + 'px';
            }
            if (logoOffsetYEl && s.logo_offset_y !== undefined) {
                logoOffsetYEl.value = s.logo_offset_y;
                const lyVal = document.getElementById('logoOffsetYVal');
                if (lyVal) lyVal.innerText = s.logo_offset_y + 'px';
            }
            if (logoOpacityEl && s.logo_opacity !== undefined) {
                logoOpacityEl.value = s.logo_opacity;
                const loVal = document.getElementById('logoOpacityVal');
                if (loVal) loVal.innerText = s.logo_opacity + '%';
            }

            if (s.aspect_ratio) {
                currentAspectRatio = s.aspect_ratio;
                const aspectSelect = document.getElementById('aspectRatioSelect');
                if (aspectSelect) aspectSelect.value = s.aspect_ratio;
            }
            if (s.resolution_w && s.resolution_h) {
                currentResW = parseInt(s.resolution_w, 10);
                currentResH = parseInt(s.resolution_h, 10);
                const presetSelect = document.getElementById('resolutionPresetSelect');
                const presetVal = `${currentResW}x${currentResH}`;
                const customRow = document.getElementById('customResRow');
                if (presetSelect) {
                    const matchingOption = Array.from(presetSelect.options).find((o) => o.value === presetVal);
                    if (matchingOption) {
                        presetSelect.value = presetVal;
                        if (customRow) customRow.style.display = 'none';
                    } else {
                        presetSelect.value = 'custom';
                        if (customRow) customRow.style.display = 'flex';
                    }
                }
                const inputW = document.getElementById('inputResW');
                const inputH = document.getElementById('inputResH');
                if (inputW) inputW.value = currentResW;
                if (inputH) inputH.value = currentResH;
            }
            updateMonitorViewportRatio();

            // 화면 최초 오픈 시 DB에 남아 있던 자막/오버레이 표시 플래그를 모두 OFF로 초기화하여 즉시 동기화
            applyCleanOverlaysOffState();

            try {
                const { ok: ovOk, data: ovData } = await safeFetchJson('/api/overlay/data');
                if (ovOk) {
                    const tickerInp = document.getElementById('tickerInput');
                    if (tickerInp && !tickerInp.value.trim() && ovData.latest_reply) tickerInp.value = ovData.latest_reply;
                    const timerLblInp = document.getElementById('timerLabelInput');
                    if (timerLblInp && ovData.timer && ovData.timer.label) timerLblInp.value = ovData.timer.label;
                }
            } catch (e) {}
        } catch (e) {
            console.warn('초기 설정 로드 실패:', e);
        }
    }

    // ------------------------------------------------------------------
    // 7. 스마트폰 무선 카메라 QR 모달 & 미리보기 새로고침
    // ------------------------------------------------------------------
    let qrStatusInterval = null;
    let lastHostInfoData = null;
    let currentQrMode = null;
    let currentQrCamId = 1;
    let lastRenderedQrUrl = '';

    function buildCleanCamUrl(rawUrl, camId) {
        if (!rawUrl) return '';
        try {
            const u = new URL(rawUrl, global.location.origin);
            if (u.pathname.includes('&')) {
                const segs = u.pathname.split('&');
                u.pathname = segs[0];
                const extraParams = new URLSearchParams(segs.slice(1).join('&'));
                extraParams.forEach((v, k) => {
                    if (!u.searchParams.has(k)) u.searchParams.set(k, v);
                });
            }
            u.searchParams.set('cam', String(camId));
            return u.toString();
        } catch (e) {
            const parts = String(rawUrl).split('?');
            const pathParts = parts[0].split('&');
            const cleanPath = pathParts[0];
            const queryParts = pathParts.slice(1).concat(parts.slice(1));
            const params = new URLSearchParams(queryParts.join('&'));
            params.set('cam', String(camId));
            return `${cleanPath}?${params.toString()}`;
        }
    }

    function selectQrModalCam(camId) {
        currentQrCamId = Number(camId) === 2 ? 2 : 1;
        const btn1 = document.getElementById('btnQrTabCam1');
        const btn2 = document.getElementById('btnQrTabCam2');
        const tag = document.getElementById('qrCamChannelTag');
        if (btn1) btn1.classList.toggle('active', currentQrCamId === 1);
        if (btn2) btn2.classList.toggle('active', currentQrCamId === 2);
        if (tag) {
            tag.innerText = currentQrCamId === 1 ? '🎥 카메라 1 (메인) 연결용' : '🔎 카메라 2 (보조) 연결용';
            tag.style.background = currentQrCamId === 1 ? '#fef08a' : '#bae6fd';
        }
        applyQrModalUrl();
    }

    function applyQrModalUrl(forceRender) {
        if (!lastHostInfoData) return;
        let baseUrl = '';
        if (currentQrMode === 'remote_network' || currentQrMode === 'public') {
            baseUrl = (currentQrCamId === 2 ? lastHostInfoData.remote_cam2_url : lastHostInfoData.remote_cam1_url)
                || lastHostInfoData.remote_cam_url
                || lastHostInfoData.public_cam_url
                || '';
        } else if (currentQrMode === 'pc_direct' && lastHostInfoData.pc_direct_https_url) {
            baseUrl = lastHostInfoData.pc_direct_https_url;
        } else {
            baseUrl = (currentQrCamId === 2 ? lastHostInfoData.cam2_url : lastHostInfoData.cam1_url)
                || lastHostInfoData.local_https_url
                || lastHostInfoData.cam_url
                || '';
        }
        const targetUrl = buildCleanCamUrl(baseUrl, currentQrCamId);

        if (targetUrl && (forceRender || targetUrl !== lastRenderedQrUrl)) {
            lastRenderedQrUrl = targetUrl;
            const urlEl = document.getElementById('qrUrl');
            const imgEl = document.getElementById('qrImg');
            if (urlEl) urlEl.innerText = targetUrl;
            if (imgEl) imgEl.src = `https://api.qrserver.com/v1/create-qr-code/?size=250x250&data=${encodeURIComponent(targetUrl)}`;
        }

        const btnRem = document.getElementById('btnQrModeRemoteNet');
        const btnLoc = document.getElementById('btnQrModeLocal');
        const btnPc = document.getElementById('btnQrModePcDirect');
        const guideEl = document.getElementById('qrGuideText');
        if (btnRem) btnRem.classList.toggle('active', currentQrMode === 'remote_network' || currentQrMode === 'public');
        if (btnLoc) btnLoc.classList.toggle('active', currentQrMode === 'local');
        if (btnPc) btnPc.classList.toggle('active', currentQrMode === 'pc_direct');

        if (guideEl) {
            if (currentQrMode === 'remote_network' || currentQrMode === 'public') {
                guideEl.innerHTML = `<strong>[다른 네트워크(모바일)]</strong> LTE/5G 또는 외부 와이파이에서 QR을 스캔하면 원격 카메라 페이지가 열리고 스튜디오로 즉시 연결됩니다.`;
            } else if (currentQrMode === 'pc_direct') {
                guideEl.innerHTML = `PC와 동일한 내부망(${escapeStudioHtml(lastHostInfoData.pc_ip || '192.168.x.x')}) 환경에서 스캔하세요.`;
            } else {
                guideEl.innerHTML = `<strong>[같은 와이파이 (${escapeStudioHtml(lastHostInfoData.local_ip || '192.168.0.x')})]</strong> 공유기 와이파이에서 <strong>카메라 ${currentQrCamId}</strong> QR을 스캔하세요.`;
            }
        }
    }

    function switchQrUrlMode(mode) {
        currentQrMode = mode;
        if (typeof global.applyCameraNetworkModeRouting === 'function') {
            global.applyCameraNetworkModeRouting(mode);
        }
        applyQrModalUrl(true);
    }

    function copyCurrentQrCameraUrl() {
        const urlText = (document.getElementById('qrUrl') && document.getElementById('qrUrl').innerText) || '';
        if (!urlText) return;
        if (navigator.clipboard) {
            navigator.clipboard.writeText(urlText).then(() => {
                toast('📋 스마트폰 카메라 접속 주소가 복사되었습니다.');
            }).catch(() => {});
        }
    }

    async function renewCameraUrl() {
        const btn = document.getElementById('btnRenewQrUrl');
        const urlEl = document.getElementById('qrUrl');
        try {
            if (btn) {
                btn.innerText = '⏳ 발급 중...';
                btn.disabled = true;
            }
            if (urlEl) urlEl.innerText = '새로운 카메라 접속 주소를 발급받는 중입니다...';
            const { ok, data } = await safeFetchJson('/api/camera/renew-url', { method: 'POST' });
            if (ok && data.status === 'ok') {
                lastHostInfoData = Object.assign({}, lastHostInfoData || {}, data);
                if (!currentQrMode) currentQrMode = 'remote_network';
                lastRenderedQrUrl = '';
                applyQrModalUrl(true);
                toast('✅ 새로운 스마트폰 카메라 접속 주소가 발급되었습니다.');
            }
        } catch (e) {
            toast('새 주소 발급 실패: ' + e.message);
        } finally {
            if (btn) {
                btn.innerText = '🔄 새 주소 발급';
                btn.disabled = false;
            }
        }
    }

    async function openQrModal(camId) {
        if (camId === 1 || camId === 2) currentQrCamId = camId;
        try {
            const { ok, data } = await safeFetchJson(`/api/camera/host-info?cam=${currentQrCamId}`);
            if (!ok) {
                toast(data.message || 'QR 코드 로드 실패');
                return;
            }
            lastHostInfoData = data;
            if (!currentQrMode) {
                const isRemoteHost = global.__ZERO_TRAFFIC_AGENT_BRIDGE__ && global.__ZERO_TRAFFIC_AGENT_BRIDGE__.isRemoteCloudHost;
                currentQrMode = isRemoteHost ? 'remote_network' : 'local';
                if (typeof global.applyCameraNetworkModeRouting === 'function') {
                    global.applyCameraNetworkModeRouting(currentQrMode);
                }
            }
            selectQrModalCam(currentQrCamId);
            const modal = document.getElementById('qrModal');
            if (modal) modal.style.display = 'flex';

            if (qrStatusInterval) clearInterval(qrStatusInterval);
            qrStatusInterval = setInterval(async () => {
                try {
                    const { ok: rOk, data: d } = await safeFetchJson(`/api/camera/host-info?cam=${currentQrCamId}`);
                    if (!rOk) return;
                    lastHostInfoData = d;
                    applyQrModalUrl();
                    const badge = document.getElementById('qrCamStatusBadge');
                    const c1On = !!d.cam1_active;
                    const c2On = !!d.cam2_active;
                    const curCamInfo = (d.cameras && d.cameras[String(currentQrCamId)]) || {};
                    if (c1On || c2On) {
                        if (badge) {
                            badge.style.background = '#ecfdf5';
                            badge.style.color = '#047857';
                            badge.innerText = `✅ 연결 상태 — 카메라 1: ${c1On ? '송출 중' : '대기'} | 카메라 2: ${c2On ? '송출 중' : '대기'}`;
                        }
                        if (!isMobileActive) toggleMobileCam();
                    } else if (badge) {
                        if (curCamInfo.client_state === 'page_loaded' || curCamInfo.client_state === 'requesting_camera') {
                            badge.style.background = '#fffbeb';
                            badge.style.color = '#b45309';
                            badge.innerText = `🟡 카메라 ${currentQrCamId} 폰 접속됨 — 폰 화면에서 시작 버튼을 눌러 주세요.`;
                        } else {
                            badge.style.background = '#f1f5f9';
                            badge.style.color = '#475569';
                            badge.innerText = `⏳ 카메라 ${currentQrCamId} 스마트폰 연결 대기 중...`;
                        }
                    }
                } catch (err) {}
            }, 1500);
        } catch (e) {
            toast('QR 코드 로드 실패: ' + e.message);
        }
    }

    function closeQrModal() {
        if (qrStatusInterval) {
            clearInterval(qrStatusInterval);
            qrStatusInterval = null;
        }
        const modal = document.getElementById('qrModal');
        if (modal) modal.style.display = 'none';
    }

    function copyOverlayObsUrl() {
        const base = getObsBase();
        const url = global.location.origin + (base ? `${base}/overlay` : '/overlay/obs');
        if (navigator.clipboard) {
            navigator.clipboard.writeText(url).then(() => {
                toast(`🔗 방송 화면 주소가 복사되었습니다. (권장 크기: ${currentResW} × ${currentResH})`);
            }).catch(() => {});
        }
    }

    function reloadMonitor() {
        const iframe = document.getElementById('overlayIframe');
        if (!iframe) return;
        const base = getObsBase();
        iframe.src = (base ? `${base}/overlay` : '/overlay/obs') + '?mode=monitor&t=' + Date.now();
        toast('🔄 송출 미리보기 화면을 새로고침했습니다.');
    }

    // ------------------------------------------------------------------
    // 8. 새 방송 시작 & 이전 방송 기록 모달 (좌측 관제탑 교차 초기화 포함)
    // ------------------------------------------------------------------
    let currentSelectedHistorySession = null;
    let currentHistorySubTab = 'orders';

    async function refreshHistoryBadgeCount() {
        try {
            const { ok, data } = await safeFetchJson('/api/broadcast/current-summary');
            if (!ok) return;
            const badge = document.getElementById('historyCountBadge');
            if (badge && data.history_count !== undefined) badge.innerText = data.history_count;
        } catch (e) {}
    }

    async function openNewBroadcastModal() {
        const modal = document.getElementById('newBroadcastModal');
        if (!modal) return;
        modal.style.display = 'flex';

        const titleInput = document.getElementById('newBroadcastTitleInput');
        const titleRow = document.getElementById('newBroadcastTitleRow');
        const noticeBox = document.getElementById('nbRestoredSessionNotice');
        const confirmBtn = document.getElementById('btnConfirmNewBroadcast');
        const now = new Date();
        const pad = (n) => String(n).padStart(2, '0');
        const defaultName = `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())} ${pad(now.getHours())}:${pad(now.getMinutes())} 라이브 방송`;
        if (titleInput) titleInput.value = defaultName;

        try {
            const { ok, data } = await safeFetchJson('/api/broadcast/current-summary');
            if (ok) {
                const cur = data.current || {};
                const totalChats = cur.total_chats || 0;
                const totalOrders = cur.total_orders || 0;
                const totalCs = cur.total_cs || 0;
                const hasAnyData = (totalChats > 0 || totalOrders > 0 || totalCs > 0);

                const setTxt = (id, v) => { const el = document.getElementById(id); if (el) el.innerText = v; };
                setTxt('nbSummaryChats', `${totalChats}건`);
                setTxt('nbSummaryOrders', `${totalOrders}건`);
                setTxt('nbSummaryRevenue', `${Number(cur.total_revenue || 0).toLocaleString()}원`);
                setTxt('nbSummaryCs', `${totalCs}건`);
                if (data.default_title && titleInput) titleInput.value = data.default_title;
                const badge = document.getElementById('historyCountBadge');
                if (badge && data.history_count !== undefined) badge.innerText = data.history_count;

                if (data.is_restored_session) {
                    if (noticeBox) {
                        noticeBox.style.display = 'block';
                        noticeBox.innerHTML = `🔒 <strong>불러온 [${escapeStudioHtml(data.restored_session_title || '이전 방송')}] 기록입니다.</strong><br><span style="font-size:0.77rem; color:#92400e;">중복 저장 없이 화면만 깨끗하게 초기화해 새 방송을 시작합니다.</span>`;
                    }
                    if (titleRow) titleRow.style.display = 'none';
                    if (confirmBtn) confirmBtn.innerHTML = '<span>🚀 중복 저장 없이 새 방송 시작</span>';
                } else if (!hasAnyData) {
                    if (noticeBox) {
                        noticeBox.style.display = 'block';
                        noticeBox.innerHTML = `ℹ️ <strong>현재 누적된 채팅·주문 데이터가 없습니다.</strong><br><span style="font-size:0.77rem; color:#475569;">빈 방송은 중복 저장하지 않고 화면만 초기 상태로 리셋합니다.</span>`;
                    }
                    if (titleRow) titleRow.style.display = 'none';
                    if (confirmBtn) confirmBtn.innerHTML = '<span>🚀 화면 초기화 후 새 방송 시작</span>';
                } else {
                    if (noticeBox) noticeBox.style.display = 'none';
                    if (titleRow) titleRow.style.display = 'flex';
                    if (confirmBtn) confirmBtn.innerHTML = '<span>🚀 보관 후 새 방송 시작</span>';
                }
            }
        } catch (e) {}
    }

    function closeNewBroadcastModal() {
        const modal = document.getElementById('newBroadcastModal');
        if (modal) modal.style.display = 'none';
    }

    function onHeaderBroadcastControlClick() {
        if (isYouTubeRtmpActive || isTikTokRtmpActive || isInstagramRtmpActive) {
            stopSimulcastDirectRtmp();
            return;
        }
        openNewBroadcastModal();
    }

    function applyBroadcastEndStudioReset(data = {}) {
        const sel = document.getElementById('productSelect');
        if (sel) sel.value = '';
        const stockCard = document.getElementById('selectedProductStockCard');
        if (stockCard) stockCard.style.display = 'none';
        renderVisualProductPicker('');

        const pinBadge = document.getElementById('pinStatusBadge');
        if (pinBadge) {
            pinBadge.innerText = '대기 중 (고정 없음)';
            pinBadge.style.color = '#475569';
            pinBadge.style.background = '#f1f5f9';
            pinBadge.style.border = '1px solid #cbd5e1';
        }
        const btnPin = document.getElementById('btnPinProduct');
        if (btnPin) {
            btnPin.classList.remove('active');
            btnPin.innerHTML = '<span>📌 상품 화면에 고정</span>';
        }

        const welcomeTicker = data.welcome_ticker || '잠시 후 라이브 커머스 방송이 시작됩니다! 채팅창에 번호와 수량을 입력하여 간편하게 주문해 보세요.';
        const tickerInput = document.getElementById('tickerInput');
        if (tickerInput) tickerInput.value = welcomeTicker;

        const histBadge = document.getElementById('historyCountBadge');
        if (histBadge && data.history_count !== undefined) histBadge.innerText = data.history_count;
        else refreshHistoryBadgeCount();

        if (global.UnifiedStudio && typeof global.UnifiedStudio.onBroadcastReset === 'function') {
            global.UnifiedStudio.onBroadcastReset({ welcome_ticker: welcomeTicker });
        } else {
            syncChannel.postMessage({ type: 'NEW_BROADCAST_RESET', welcome_ticker: welcomeTicker });
        }

        const iframe = document.getElementById('overlayIframe');
        if (iframe && iframe.contentWindow) {
            try {
                iframe.contentWindow.postMessage({ type: 'NEW_BROADCAST_RESET', welcome_ticker: welcomeTicker }, '*');
            } catch (e) {}
        }
        loadProductList();
    }

    async function confirmStartNewBroadcast() {
        const titleInput = document.getElementById('newBroadcastTitleInput');
        const btn = document.getElementById('btnConfirmNewBroadcast');
        const title = titleInput ? titleInput.value.trim() : '';
        if (btn) {
            btn.disabled = true;
            btn.innerHTML = '<span>⏳ 초기화 진행 중...</span>';
        }
        try {
            const { ok, data } = await safeFetchJson('/api/broadcast/new', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ title: title, save_empty: false })
            });
            if (ok && data.status === 'ok') {
                closeNewBroadcastModal();
                applyBroadcastEndStudioReset(data);
                toast('🆕 ' + (data.message || '새로운 방송 화면으로 초기화되었습니다.'));
            } else {
                toast('방송 초기화 실패: ' + (data.message || '오류'));
            }
        } catch (err) {
            toast('서버 통신 오류: ' + err.message);
        } finally {
            if (btn) {
                btn.disabled = false;
                btn.innerHTML = '<span>🚀 보관 후 새 방송 시작</span>';
            }
        }
    }

    async function openBroadcastHistoryModal() {
        const modal = document.getElementById('broadcastHistoryModal');
        if (!modal) return;
        modal.style.display = 'flex';
        await loadBroadcastHistoryList();
    }

    function closeBroadcastHistoryModal() {
        const modal = document.getElementById('broadcastHistoryModal');
        if (modal) modal.style.display = 'none';
    }

    async function loadBroadcastHistoryList(selectId = null) {
        const listEl = document.getElementById('historySessionList');
        const badge = document.getElementById('historyCountBadge');
        if (!listEl) return;
        try {
            const { ok, data } = await safeFetchJson('/api/broadcast/history');
            if (!ok) return;
            const sessions = data.sessions || [];
            if (badge) badge.innerText = sessions.length;

            if (sessions.length === 0) {
                listEl.innerHTML = `
                    <div style="text-align:center; color:#64748b; padding:36px 12px; font-size:0.82rem; line-height:1.6;">
                        <div style="font-size:1.8rem; margin-bottom:8px;">📭</div>
                        아직 보관된 이전 방송 기록이 없습니다.<br>
                        상단의 <strong>[🆕 새 방송 시작]</strong>을 누르면 이전 방송 데이터가 이곳에 보관됩니다.
                    </div>
                `;
                const emptyEl = document.getElementById('historyEmptyState');
                const detailEl = document.getElementById('historyDetailContent');
                if (emptyEl) emptyEl.style.display = 'flex';
                if (detailEl) detailEl.style.display = 'none';
                currentSelectedHistorySession = null;
                return;
            }

            listEl.innerHTML = sessions.map((s) => `
                <div class="history-session-item" id="histSessionItem_${Number(s.id)}" onclick="selectBroadcastSession(${Number(s.id)})">
                    <div style="display:flex; justify-content:space-between; align-items:center; gap:6px;">
                        <span style="font-size:0.85rem; font-weight:800; color:#0f172a; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">
                            🎬 ${escapeStudioHtml(s.title)}
                        </span>
                        <span style="font-size:0.7rem; color:#5b21b6; background:#ede9fe; padding:2px 6px; border-radius:6px; flex-shrink:0; font-weight:700;">
                            #${Number(s.id)}
                        </span>
                    </div>
                    <div style="font-size:0.72rem; color:#64748b;">⏱️ ${escapeStudioHtml(s.ended_at)} 보관</div>
                    <div style="display:flex; gap:8px; font-size:0.74rem; font-weight:700; margin-top:2px;">
                        <span style="color:#d97706;">🛒 ${Number(s.total_orders || 0)}건</span>
                        <span style="color:#059669;">💰 ${Number(s.total_revenue || 0).toLocaleString()}원</span>
                        <span style="color:#2563eb;">💬 ${Number(s.total_chats || 0)}</span>
                    </div>
                </div>
            `).join('');

            await selectBroadcastSession(selectId || sessions[0].id);
        } catch (e) {}
    }

    async function selectBroadcastSession(sessionId) {
        document.querySelectorAll('.history-session-item').forEach((el) => el.classList.remove('active'));
        const activeItem = document.getElementById(`histSessionItem_${sessionId}`);
        if (activeItem) activeItem.classList.add('active');
        try {
            const { ok, data } = await safeFetchJson(`/api/broadcast/history/${sessionId}`);
            if (!ok) return;
            const sess = data.session;
            if (!sess) return;
            currentSelectedHistorySession = sess;
            const emptyEl = document.getElementById('historyEmptyState');
            const detailBox = document.getElementById('historyDetailContent');
            if (emptyEl) emptyEl.style.display = 'none';
            if (detailBox) detailBox.style.display = 'flex';

            const setTxt = (id, v) => { const el = document.getElementById(id); if (el) el.innerText = v; };
            setTxt('histDetailTitle', `🎬 ${sess.title}`);
            setTxt('histDetailPeriod', `방송 시간: ${sess.started_at} ~ ${sess.ended_at} (기록 #${sess.id})`);
            const dlBtn = document.getElementById('btnHistExcelDownload');
            if (dlBtn) dlBtn.href = obsUrl(`/api/broadcast/history/${sess.id}/excel`);

            const orders = sess.orders || [];
            const chats = sess.chats || [];
            const csList = sess.cs_inquiries || [];
            setTxt('histKpiOrders', `${sess.total_orders || orders.length}건`);
            setTxt('histKpiRevenue', `${Number(sess.total_revenue || 0).toLocaleString()}원`);
            setTxt('histKpiChats', `${sess.total_chats || chats.length}건`);
            setTxt('histKpiCs', `${sess.total_cs || csList.length}건`);
            setTxt('histTabCountOrders', orders.length);
            setTxt('histTabCountChats', chats.length);
            setTxt('histTabCountCs', csList.length);
            renderHistorySubTabTable();
        } catch (e) {}
    }

    function switchHistorySubTab(tab) {
        currentHistorySubTab = tab;
        const b1 = document.getElementById('histTabBtnOrders');
        const b2 = document.getElementById('histTabBtnChats');
        const b3 = document.getElementById('histTabBtnCs');
        if (b1) b1.classList.toggle('active', tab === 'orders');
        if (b2) b2.classList.toggle('active', tab === 'chats');
        if (b3) b3.classList.toggle('active', tab === 'cs');
        renderHistorySubTabTable();
    }

    function renderHistorySubTabTable() {
        const container = document.getElementById('histTableContainer');
        if (!container || !currentSelectedHistorySession) return;
        const sess = currentSelectedHistorySession;
        if (currentHistorySubTab === 'orders') {
            const orders = sess.orders || [];
            if (orders.length === 0) {
                container.innerHTML = '<div style="text-align:center; padding:36px; color:#64748b; font-size:0.85rem;">기록된 주문 내역이 없습니다.</div>';
                return;
            }
            const statusBadge = (st) => {
                if (st === 'CONFIRMED') return '<span style="color:#047857; font-weight:800;">확인완료</span>';
                if (st === 'REJECTED') return '<span style="color:#dc2626; font-weight:800;">반려됨</span>';
                return '<span style="color:#d97706; font-weight:800;">대기중</span>';
            };
            container.innerHTML = `
                <table class="history-table">
                    <thead><tr><th>주문시간</th><th>플랫폼</th><th>구매자</th><th>상품 / 옵션</th><th>수량</th><th>결제금액</th><th>상태</th></tr></thead>
                    <tbody>
                        ${orders.map((o) => `
                            <tr>
                                <td style="color:#64748b; white-space:nowrap;">${escapeStudioHtml(o.order_time)}</td>
                                <td><strong style="color:#4338ca;">${escapeStudioHtml(o.platform)}</strong></td>
                                <td style="font-weight:700;">@${escapeStudioHtml(o.buyer_name)}</td>
                                <td>${escapeStudioHtml(o.item_name)} <span style="color:#64748b;">(${escapeStudioHtml(o.color)}/${escapeStudioHtml(o.size)})</span></td>
                                <td>${Number(o.quantity || 0)}개</td>
                                <td style="color:#b45309; font-weight:800;">${Number(o.total_price || 0).toLocaleString()}원</td>
                                <td>${statusBadge(o.status)}</td>
                            </tr>
                        `).join('')}
                    </tbody>
                </table>
            `;
        } else if (currentHistorySubTab === 'chats') {
            const chats = sess.chats || [];
            if (chats.length === 0) {
                container.innerHTML = '<div style="text-align:center; padding:36px; color:#64748b; font-size:0.85rem;">기록된 채팅 내역이 없습니다.</div>';
                return;
            }
            container.innerHTML = `
                <table class="history-table">
                    <thead><tr><th>시간</th><th>플랫폼</th><th>작성자</th><th>분류</th><th>채팅 메시지</th><th>답변</th></tr></thead>
                    <tbody>
                        ${chats.map((c) => `
                            <tr>
                                <td style="color:#64748b; white-space:nowrap;">${escapeStudioHtml(c.chat_time)}</td>
                                <td><strong style="color:#4338ca;">${escapeStudioHtml(c.platform)}</strong></td>
                                <td style="font-weight:700;">@${escapeStudioHtml(c.sender)}</td>
                                <td><span style="font-size:0.72rem; padding:2px 6px; border-radius:4px; background:#f1f5f9;">${escapeStudioHtml(c.category)}</span></td>
                                <td>${escapeStudioHtml(c.message)}</td>
                                <td style="color:#0284c7;">${escapeStudioHtml(c.ai_reply || '-')}</td>
                            </tr>
                        `).join('')}
                    </tbody>
                </table>
            `;
        } else {
            const csList = sess.cs_inquiries || [];
            if (csList.length === 0) {
                container.innerHTML = '<div style="text-align:center; padding:36px; color:#64748b; font-size:0.85rem;">기록된 문의 내역이 없습니다.</div>';
                return;
            }
            container.innerHTML = `
                <table class="history-table">
                    <thead><tr><th>문의시간</th><th>플랫폼</th><th>작성자</th><th>유형</th><th>질문 내용</th><th>답변 내용</th></tr></thead>
                    <tbody>
                        ${csList.map((cs) => `
                            <tr>
                                <td style="color:#64748b; white-space:nowrap;">${escapeStudioHtml(cs.inquiry_time)}</td>
                                <td><strong style="color:#4338ca;">${escapeStudioHtml(cs.platform)}</strong></td>
                                <td style="font-weight:700;">@${escapeStudioHtml(cs.sender)}</td>
                                <td><span style="color:#0284c7; font-weight:700;">${escapeStudioHtml(cs.category_type)}</span></td>
                                <td>${escapeStudioHtml(cs.question)}</td>
                                <td style="color:#047857;">${escapeStudioHtml(cs.answer || '-')}</td>
                            </tr>
                        `).join('')}
                    </tbody>
                </table>
            `;
        }
    }

    async function restoreSelectedBroadcastSession() {
        if (!currentSelectedHistorySession) return;
        const sess = currentSelectedHistorySession;
        if (!confirm(`'${sess.title}' 방송 데이터(주문 ${sess.total_orders}건, 채팅 ${sess.total_chats}건)를 현재 화면으로 불러오시겠습니까?`)) return;
        try {
            const { ok, data } = await safeFetchJson(`/api/broadcast/restore/${sess.id}`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ auto_backup_current: false })
            });
            if (ok && data.status === 'ok') {
                closeBroadcastHistoryModal();
                if (global.UnifiedStudio && typeof global.UnifiedStudio.onBroadcastReset === 'function') {
                    global.UnifiedStudio.onBroadcastReset({ type: 'RESTORE_BROADCAST' });
                } else {
                    syncChannel.postMessage({ type: 'RESTORE_BROADCAST' });
                }
                toast(`♻️ '${sess.title}' 방송 데이터를 현재 화면으로 불러왔습니다.`);
                reloadMonitor();
            } else {
                toast('불러오기 실패: ' + (data.message || '오류'));
            }
        } catch (e) {
            toast('통신 오류: ' + e.message);
        }
    }

    async function deleteSelectedBroadcastSession() {
        if (!currentSelectedHistorySession) return;
        const sess = currentSelectedHistorySession;
        if (!confirm(`정말로 '${sess.title}' 방송 보관 기록을 삭제하시겠습니까?`)) return;
        try {
            const { ok, data } = await safeFetchJson(`/api/broadcast/history/${sess.id}`, { method: 'DELETE' });
            if (ok && data.status === 'ok') {
                toast('🗑️ 선택한 방송 기록이 삭제되었습니다.');
                await loadBroadcastHistoryList();
            } else {
                toast('삭제 실패: ' + (data.message || '오류'));
            }
        } catch (e) {
            toast('삭제 통신 오류: ' + e.message);
        }
    }

    // ------------------------------------------------------------------
    // 9. 유튜브 · 틱톡 · 인스타 동시 송출 & 오디오 감도(AGC)
    // ------------------------------------------------------------------
    let isYouTubeRtmpActive = false;
    let isTikTokRtmpActive = false;
    let isInstagramRtmpActive = false;
    let ytCompositeLoopRunning = false;
    let ytCompositeCanvas = null;
    let ytOverlayOnlyCanvas = null;
    let ytLogoImgCache = null;
    let ytLogoImgSrc = '';
    let ytCustomImgCache = null;
    let ytCustomImgSrc = '';

    function scrollToYouTubeDirectCard() {
        switchTab('tab-screen');
        const card = document.getElementById('youtubeDirectCard');
        if (card) card.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }

    function togglePasswordField(inpId, btnId) {
        const inp = document.getElementById(inpId);
        const btn = document.getElementById(btnId);
        if (!inp) return;
        if (inp.type === 'password') {
            inp.type = 'text';
            if (btn) btn.innerText = '🙈 숨김';
        } else {
            inp.type = 'password';
            if (btn) btn.innerText = '👁️ 보기';
        }
    }
    function toggleStreamKeyVisibility() { togglePasswordField('ytStreamKeyInput', 'btnToggleStreamKey'); }
    function toggleTtStreamKeyVisibility() { togglePasswordField('ttStreamKeyInput', 'btnToggleTtStreamKey'); }
    function toggleIgStreamKeyVisibility() { togglePasswordField('igStreamKeyInput', 'btnToggleIgStreamKey'); }

    let currentAudioAgcEnabled = true;
    let currentAudioGainPct = 240;
    let ytAudioGainLiveTimer = null;

    function computeClientAgcTargetDb(gainPct) {
        const gVal = Math.max(50, Math.min(1200, Number(gainPct) || 240));
        const userGain = gVal / 100.0;
        return Math.max(-34.0, Math.min(-8.0, -27.0 + 5.3 * Math.log2(userGain))).toFixed(1);
    }

    function updateAgcButtonsUi(agcEnabled, effGainX) {
        currentAudioAgcEnabled = (agcEnabled !== false);
        const effLabel = effGainX ? ` (${Number(effGainX).toFixed(1)}x)` : '';
        ['btnYtAgcToggleSubtab', 'btnMonAgcToggle'].forEach((id) => {
            const btn = document.getElementById(id);
            if (!btn) return;
            if (currentAudioAgcEnabled) {
                btn.innerText = `🤖 자동 보정: 켜짐${effLabel}`;
                btn.style.background = '#ecfdf5';
                btn.style.borderColor = '#10b981';
                btn.style.color = '#047857';
            } else {
                btn.innerText = '🤖 자동 보정: 꺼짐 (수동)';
                btn.style.background = '#f1f5f9';
                btn.style.borderColor = '#cbd5e1';
                btn.style.color = '#475569';
            }
        });
        onYouTubeAudioGainInput(currentAudioGainPct, false);
    }

    function onYouTubeAudioGainInput(val, liveApply = false) {
        const gVal = Math.max(50, Math.min(1200, parseInt(val || '240', 10) || 240));
        currentAudioGainPct = gVal;
        const targetDbStr = computeClientAgcTargetDb(gVal);
        const labelEl = document.getElementById('ytAudioGainVal');
        const monLabelEl = document.getElementById('monAudioGainVal');
        const sliderEl = document.getElementById('ytAudioGainSlider');
        const monSliderEl = document.getElementById('monAudioGainSlider'); // 제거된 중복 ID Null-Safe 가드

        if (labelEl) {
            labelEl.innerText = currentAudioAgcEnabled ? `${gVal}% (목표 ${targetDbStr}dB)` : `${gVal}% (수동)`;
        }
        if (monLabelEl) {
            monLabelEl.innerText = currentAudioAgcEnabled ? `레벨 ${gVal}% (목표 ${targetDbStr}dB)` : `수동 ${gVal}%`;
        }
        if (sliderEl && Number(sliderEl.value) !== gVal) sliderEl.value = gVal;
        if (monSliderEl && Number(monSliderEl.value) !== gVal) monSliderEl.value = gVal;

        if (liveApply) {
            if (ytAudioGainLiveTimer) clearTimeout(ytAudioGainLiveTimer);
            ytAudioGainLiveTimer = setTimeout(() => applyYouTubeAudioGain(gVal, null, true), 90);
        }
    }

    function stepYouTubeAudioGain(deltaPct) {
        applyYouTubeAudioGain(Math.max(50, Math.min(1200, (currentAudioGainPct || 240) + deltaPct)));
    }

    async function applyYouTubeAudioGain(val, forceAgcOn = null, silentToast = false) {
        if (ytAudioGainLiveTimer) {
            clearTimeout(ytAudioGainLiveTimer);
            ytAudioGainLiveTimer = null;
        }
        const gVal = Math.max(50, Math.min(1200, parseInt(val || '240', 10) || 240));
        if (forceAgcOn !== null) currentAudioAgcEnabled = !!forceAgcOn;
        onYouTubeAudioGainInput(gVal, false);
        const payload = { audio_gain_pct: gVal };
        if (forceAgcOn !== null) {
            payload.audio_agc_enabled = !!forceAgcOn;
            updateAgcButtonsUi(!!forceAgcOn);
        }
        try {
            const { ok, data } = await safeFetchJson('/api/youtube/audio-gain', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload)
            });
            if (ok) {
                updateAgcButtonsUi(data.audio_agc_enabled, data.rtmp && data.rtmp.audio_effective_gain_x);
                if (data.audio_diagnostics) renderAudioDiagnosticsUI(data.audio_diagnostics);
                if (!silentToast) toast(data.message || `🎚️ 마이크 음량 레벨이 ${gVal}%로 적용되었습니다.`);
            }
        } catch (e) {}
    }

    async function toggleYouTubeAudioAgc() {
        const nextAgc = !currentAudioAgcEnabled;
        updateAgcButtonsUi(nextAgc);
        try {
            const { ok, data } = await safeFetchJson('/api/youtube/audio-gain', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ audio_agc_enabled: nextAgc })
            });
            if (ok) {
                updateAgcButtonsUi(data.audio_agc_enabled, data.rtmp && data.rtmp.audio_effective_gain_x);
                toast(nextAgc ? '🤖 마이크 자동 음량 보정이 켜졌습니다.' : '🔊 수동 음량 조절 모드로 전환되었습니다.');
            }
        } catch (e) {}
    }

    async function saveYouTubeDirectConfig() {
        try {
            await fetch('/api/youtube/config', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    channel_input: document.getElementById('ytChannelInput')?.value.trim() || '',
                    rtmp_url: document.getElementById('ytRtmpUrlInput')?.value.trim() || 'rtmp://a.rtmp.youtube.com/live2',
                    stream_key: document.getElementById('ytStreamKeyInput')?.value.trim() || '',
                    video_bitrate_kbps: parseInt(document.getElementById('ytVideoBitrateInput')?.value || '4500', 10) || 4500,
                    audio_bitrate_kbps: parseInt(document.getElementById('ytAudioBitrateInput')?.value || '128', 10) || 128,
                    keyframe_interval_sec: parseInt(document.getElementById('ytKeyframeIntervalInput')?.value || '1', 10) || 1,
                    audio_gain_pct: parseInt(document.getElementById('ytAudioGainSlider')?.value || '240', 10) || 240
                })
            });
        } catch (e) {}
    }

    async function connectYouTubeDirectChat() {
        const chInput = document.getElementById('ytChannelInput')?.value.trim() || '';
        if (!chInput) {
            toast('유튜브 채널 주소(@핸들) 또는 방송 URL을 입력해 주세요.');
            return;
        }
        const btn = document.getElementById('btnYtChatConnect');
        try {
            if (btn) { btn.innerText = '⏳ 연결 중...'; btn.disabled = true; }
            const { ok, data } = await safeFetchJson('/api/youtube/chat/connect', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ channel_input: chInput })
            });
            if (ok && data.status === 'ok') {
                toast('💬 유튜브 실시간 채팅 연결이 시작되었습니다.');
                await syncYouTubeDirectStatus();
            } else {
                toast(data.message || '유튜브 채팅 연결 실패');
            }
        } catch (e) {
            toast('유튜브 채팅 연결 오류: ' + e.message);
        } finally {
            if (btn) { btn.innerText = '💬 채팅 연결'; btn.disabled = false; }
        }
    }

    async function disconnectYouTubeDirectChat() {
        try {
            await fetch('/api/youtube/chat/disconnect', { method: 'POST' });
            toast('유튜브 채팅 연결이 해제되었습니다.');
            await syncYouTubeDirectStatus();
        } catch (e) {}
    }

    // SaaS 적응형 인코딩 · WebCodecs CBR · WebGL 샤프닝 · 브라우저 H.264 패스스루 상태
    let studioHwProfile = null;
    let studioWebCodecsProbe = { supported: false, codec: '', hardwareAcceleration: '' };
    let studioWebCodecsProbePromise = null;
    let studioQualityProfile = 'auto'; // 'auto' | '1440p' | '1080p' | '720p'
    let studioSharpenEnabled = true;
    let studioAutoPilotEnabled = true;
    try {
        if (localStorage.getItem(tKey('studio_autopilot_mode')) === 'manual') {
            studioAutoPilotEnabled = false;
        }
    } catch (e) {}
    let studioAutoPilotPlan = null;
    let studioAutoPilotRuntime = null;
    let studioAutoPilotMobileAppliedKey = '';

    function syncStudioAutoPilotUI() {
        const pill = document.getElementById('rxStripAutoPilotPill');
        if (pill) {
            pill.innerText = studioAutoPilotEnabled ? '⚡ 자동' : '🔧 수동';
            pill.style.background = studioAutoPilotEnabled ? '#eef2ff' : '#f1f5f9';
            pill.style.color = studioAutoPilotEnabled ? '#3730a3' : '#475569';
            pill.style.borderColor = studioAutoPilotEnabled ? '#c7d2fe' : '#cbd5e1';
        }
        const badge = document.getElementById('autoPilotModeBadge');
        if (badge) {
            badge.innerText = studioAutoPilotEnabled ? '⚡ 완전 자동 ON' : '🔧 고급 수동 모드';
            badge.style.background = studioAutoPilotEnabled ? '#4f46e5' : '#64748b';
            badge.style.color = '#ffffff';
        }
        const toggleBtn = document.getElementById('btnAutoPilotToggleMode');
        if (toggleBtn) {
            toggleBtn.innerText = studioAutoPilotEnabled ? '🔧 고급 수동 전환' : '⚡ 자동 모드 복귀';
        }
        const sumEl = document.getElementById('autoPilotSummaryText');
        if (sumEl) {
            if (studioAutoPilotEnabled && studioAutoPilotPlan && studioAutoPilotPlan.humanSummary) {
                sumEl.innerText = studioAutoPilotPlan.humanSummary;
            } else if (!studioAutoPilotEnabled) {
                sumEl.innerText = '고급 수동 모드가 활성화되어 있습니다. 코덱·해상도·비트레이트를 직접 조절할 수 있습니다.';
            }
        }
        const logEl = document.getElementById('autoPilotLogList');
        if (logEl) {
            const hist = (studioAutoPilotRuntime && Array.isArray(studioAutoPilotRuntime.history)) ? studioAutoPilotRuntime.history : [];
            if (hist.length === 0) {
                logEl.innerHTML = '';
            } else {
                logEl.innerHTML = hist.map((item) =>
                    `<div style="white-space:nowrap; overflow:hidden; text-overflow:ellipsis;">• ${escapeHtml(item.summary || item.detail || '')}</div>`
                ).join('');
            }
        }
        // Protect beginner users from accidental misconfiguration while Auto-Pilot is ON
        ['studioWebRtcCodecSelect', 'studioWebRtcProfileSelect', 'studioQualityProfileSelect', 'ytVideoBitrateInput', 'chkStudioSharpenEnable'].forEach((id) => {
            const el = document.getElementById(id);
            if (!el) return;
            el.disabled = Boolean(studioAutoPilotEnabled);
            el.title = studioAutoPilotEnabled
                ? '⚡ 자동 최적화 관리 중 (고급 수동 전환 시 직접 변경 가능)'
                : '';
        });
    }

    function applyStudioAutoPilotInitialPlan(mobileTel = null, forceApply = false) {
        if (!global.StudioAutoPilot || typeof global.StudioAutoPilot.buildInitialAutoPlan !== 'function') {
            syncStudioAutoPilotUI();
            return null;
        }
        if (!studioAutoPilotEnabled && !forceApply) {
            syncStudioAutoPilotUI();
            return studioAutoPilotPlan;
        }
        const netInfo = (typeof navigator !== 'undefined' && navigator.connection) ? navigator.connection : null;
        const plan = global.StudioAutoPilot.buildInitialAutoPlan(studioHwProfile, mobileTel, netInfo);
        studioAutoPilotPlan = plan;
        if (!studioAutoPilotRuntime || forceApply || (mobileTel && mobileTel.device_tier)) {
            studioAutoPilotRuntime = global.StudioAutoPilot.createRuntimeState(plan);
        }
        // Apply PC RTMP defaults
        studioQualityProfile = plan.rtmpQuality === '1080p' ? '1080p' : '720p';
        const qSel = document.getElementById('studioQualityProfileSelect');
        if (qSel) qSel.value = studioQualityProfile;
        const vBitInp = document.getElementById('ytVideoBitrateInput');
        if (vBitInp) vBitInp.value = String(plan.rtmpBitrateKbps);
        studioSharpenEnabled = Boolean(plan.sharpenEnabled);
        const shpChk = document.getElementById('chkStudioSharpenEnable');
        if (shpChk) shpChk.checked = studioSharpenEnabled;

        // Apply mobile WebRTC codec/profile only when mobile telemetry is known or explicitly forced
        if (mobileTel || forceApply) {
            if (plan.webrtcCodec && plan.webrtcCodec !== studioWebRtcCodecPref) {
                setStudioWebRtcCodecPref(plan.webrtcCodec, { fromAutoPilot: true });
            }
            const curSlot = Number((camSwitcherState && camSwitcherState.active_main_cam) || 1) === 2 ? 2 : 1;
            const curProf = studioVideoProfileByCam[curSlot] || 'hd720';
            if (plan.cameraProfile && plan.cameraProfile !== curProf) {
                setStudioWebRtcVideoProfile(plan.cameraProfile, { fromAutoPilot: true });
            }
        }
        syncStudioAutoPilotUI();
        return plan;
    }

    function runStudioAutoPilotTick(slot, rxStats, txFresh) {
        if (!studioAutoPilotEnabled || !global.StudioAutoPilot) return;
        if (txFresh && (txFresh.device_tier || txFresh.device_os || txFresh.encoder_impl)) {
            const devKey = `${slot}:${txFresh.device_tier || ''}:${txFresh.device_os || ''}:${(txFresh.encoder_impl || '').toLowerCase().includes('mtk') ? 'mtk' : 'std'}`;
            if (studioAutoPilotMobileAppliedKey !== devKey) {
                studioAutoPilotMobileAppliedKey = devKey;
                applyStudioAutoPilotInitialPlan(txFresh, false);
                syncStudioAutoPilotUI();
                return;
            }
        }
        if (!studioAutoPilotRuntime) {
            studioAutoPilotRuntime = global.StudioAutoPilot.createRuntimeState(studioAutoPilotPlan || undefined);
        }
        const apRxStats = _isRenderedFpsModalOccluded(rxStats)
            ? Object.assign({}, rxStats, { renderedFps: null })
            : rxStats;
        const action = global.StudioAutoPilot.evaluateRuntimeStep(
            studioAutoPilotRuntime,
            { rx: apRxStats, tx: txFresh || {}, sharpenEnabled: studioSharpenEnabled },
            Date.now()
        );
        if (!action) return;
        if (action.type === 'switch_codec' && action.codec) {
            setStudioWebRtcCodecPref(action.codec, { fromAutoPilot: true });
        } else if (action.type === 'switch_profile' && action.profile) {
            setStudioWebRtcVideoProfile(action.profile, { fromAutoPilot: true });
        } else if (action.type === 'disable_sharpen') {
            studioSharpenEnabled = false;
            const shpChk = document.getElementById('chkStudioSharpenEnable');
            if (shpChk) shpChk.checked = false;
        }
        showStudioSwitchCompleteOsd(action.title || '자동 최적화 보정', action.detail || '', '⚡', 1000);
        syncStudioAutoPilotUI();
    }

    function toggleStudioAutoPilotMode() {
        studioAutoPilotEnabled = !studioAutoPilotEnabled;
        try { localStorage.setItem(tKey('studio_autopilot_mode'), studioAutoPilotEnabled ? 'auto' : 'manual'); } catch (e) {}
        if (studioAutoPilotEnabled) {
            const activeSlot = Number((camSwitcherState && camSwitcherState.active_main_cam) || 1) === 2 ? 2 : 1;
            const tx = studioSenderTelemetryByCam[activeSlot];
            applyStudioAutoPilotInitialPlan(tx && tx.fresh ? tx : null, true);
            showStudioSwitchCompleteOsd('⚡ 완전 자동 ON', '하드웨어 최적 세팅 적용', '⚡', 1000);
            toast('⚡ 완전 자동 최적화 모드가 켜졌습니다.');
        } else {
            syncStudioAutoPilotUI();
            toast('🔧 고급 수동 모드로 전환되었습니다. 모든 옵션을 직접 조절할 수 있습니다.');
        }
    }

    function reoptimizeStudioAutoPilot() {
        studioAutoPilotEnabled = true;
        studioAutoPilotMobileAppliedKey = '';
        try { localStorage.setItem(tKey('studio_autopilot_mode'), 'auto'); } catch (e) {}
        const activeSlot = Number((camSwitcherState && camSwitcherState.active_main_cam) || 1) === 2 ? 2 : 1;
        const tx = studioSenderTelemetryByCam[activeSlot];
        applyStudioAutoPilotInitialPlan(tx && tx.fresh ? tx : null, true);
        showStudioSwitchCompleteOsd('🔄 자동 최적화 완료', (studioAutoPilotPlan && studioAutoPilotPlan.humanSummary) || '최적값 적용됨', '⚡', 1000);
        toast('🔄 PC·모바일 하드웨어 기준 자동 최적화를 다시 적용했습니다.');
    }
    let studioSharpener = null;
    let browserH264Publisher = null;
    let activeH264StreamId = '';
    let activeH264Mode = '';
    let studioEncoderFallbackActive = false;

    function isPassthroughModeName(mode) {
        return mode === 'h264_passthrough' || mode === 'h264_annexb_passthrough';
    }

    function getEffectiveStudioQualityMode() {
        if (studioQualityProfile === '1440p' || studioQualityProfile === '1080p' || studioQualityProfile === '720p') {
            return studioQualityProfile;
        }
        if (studioHwProfile && studioHwProfile.recommendedResolution) return studioHwProfile.recommendedResolution;
        return '720p';
    }

    function getDefaultBitrateForMode(effMode) {
        if (effMode === '1440p') return 11000;
        if (effMode === '1080p') return 6500;
        return 5000;
    }

    async function refreshWebCodecsProbe() {
        if (!global.StudioAdaptiveEncoder || typeof global.StudioAdaptiveEncoder.probeWebCodecsSupport !== 'function') {
            studioWebCodecsProbe = { supported: false, codec: '', hardwareAcceleration: '' };
            studioWebCodecsProbePromise = null;
            return studioWebCodecsProbe;
        }
        const dim = getRtmpOutputDimensions();
        const effMode = getEffectiveStudioQualityMode();
        const bitrate = getDefaultBitrateForMode(effMode) * 1000;
        const p = (async () => {
            try {
                studioWebCodecsProbe = await global.StudioAdaptiveEncoder.probeWebCodecsSupport({
                    width: dim.w,
                    height: dim.h,
                    fps: 30,
                    bitrate: bitrate
                });
            } catch (e) {
                studioWebCodecsProbe = { supported: false, codec: '', hardwareAcceleration: '' };
            }
            updateStudioEncoderBadge();
            return studioWebCodecsProbe;
        })();
        studioWebCodecsProbePromise = p;
        return p;
    }

    async function ensureWebCodecsProbeReady(timeoutMs) {
        const limit = Math.max(50, Number(timeoutMs || 400));
        if (!studioWebCodecsProbePromise) {
            return studioWebCodecsProbe;
        }
        try {
            await Promise.race([
                studioWebCodecsProbePromise,
                new Promise((resolve) => setTimeout(resolve, limit))
            ]);
        } catch (e) {}
        return studioWebCodecsProbe;
    }

    function updateStudioEncoderBadge(overrideText) {
        const badge = document.getElementById('studioEncoderModeBadge');
        if (!badge) return;
        if (overrideText) {
            badge.innerText = overrideText;
            return;
        }
        const effRes = getEffectiveStudioQualityMode();
        const runningMode = (browserH264Publisher && browserH264Publisher.isRunning() && typeof browserH264Publisher.getMode === 'function')
            ? browserH264Publisher.getMode()
            : '';
        if (studioEncoderFallbackActive) {
            badge.innerText = `☁️ 서버 고화질 인코딩 · ${effRes}`;
        } else if (runningMode === 'webcodecs_cbr' || (studioWebCodecsProbe && studioWebCodecsProbe.supported)) {
            badge.innerText = `🚀 WebCodecs CBR · ${effRes}`;
        } else if (studioHwProfile && studioHwProfile.h264Supported) {
            badge.innerText = `⚡ 브라우저 H.264 직송 · ${effRes}`;
        } else {
            badge.innerText = `☁️ 서버 고화질 인코딩 · ${effRes}`;
        }
    }

    function initStudioAdaptiveEncoder() {
        if (!global.StudioAdaptiveEncoder || typeof global.StudioAdaptiveEncoder.detectHardwareProfile !== 'function') {
            updateStudioEncoderBadge('☁️ 서버 고화질 인코딩 · 720p');
            return;
        }
        studioHwProfile = global.StudioAdaptiveEncoder.detectHardwareProfile();
        try {
            const savedProfile = localStorage.getItem(tKey('studio_quality_profile'));
            if (savedProfile === 'auto' || savedProfile === '1440p' || savedProfile === '1080p' || savedProfile === '720p') {
                studioQualityProfile = savedProfile;
            }
            const savedSharpen = localStorage.getItem(tKey('studio_sharpen_enabled'));
            if (savedSharpen === '0') studioSharpenEnabled = false;
            else if (savedSharpen === '1') studioSharpenEnabled = true;
            else studioSharpenEnabled = Boolean(studioHwProfile.recommendedSharpen);
        } catch (e) {
            studioSharpenEnabled = Boolean(studioHwProfile.recommendedSharpen);
        }

        const qSel = document.getElementById('studioQualityProfileSelect');
        if (qSel) qSel.value = studioQualityProfile;
        const shpChk = document.getElementById('chkStudioSharpenEnable');
        if (shpChk) {
            shpChk.checked = studioSharpenEnabled;
            if (!studioHwProfile.webglHardware) {
                shpChk.title = '이 PC에서는 WebGL 가속이 감지되지 않아 서버 폴백 시에만 선명화가 적용됩니다.';
            }
        }
        const vBitInp = document.getElementById('ytVideoBitrateInput');
        if (vBitInp && (!vBitInp.dataset.userEdited)) {
            const effMode = getEffectiveStudioQualityMode();
            vBitInp.value = String(getDefaultBitrateForMode(effMode));
        }
        if (studioHwProfile.webglHardware && typeof global.StudioAdaptiveEncoder.createSharpener === 'function') {
            studioSharpener = global.StudioAdaptiveEncoder.createSharpener(0.35);
        }
        if (studioAutoPilotEnabled) {
            applyStudioAutoPilotInitialPlan(null, false);
        } else {
            syncStudioAutoPilotUI();
        }
        updateStudioEncoderBadge();
        refreshWebCodecsProbe().catch(() => {});
    }

    function onStudioQualityProfileChange() {
        const qSel = document.getElementById('studioQualityProfileSelect');
        const next = qSel ? String(qSel.value || 'auto') : 'auto';
        studioQualityProfile = (next === '1440p' || next === '1080p' || next === '720p') ? next : 'auto';
        try { localStorage.setItem(tKey('studio_quality_profile'), studioQualityProfile); } catch (e) {}
        const effMode = getEffectiveStudioQualityMode();
        const vBitInp = document.getElementById('ytVideoBitrateInput');
        if (vBitInp) {
            vBitInp.value = String(getDefaultBitrateForMode(effMode));
        }
        updateStudioEncoderBadge();
        refreshWebCodecsProbe().catch(() => {});
        const label = effMode === '1440p'
            ? '1440p 초고화질 (유튜브 VP9 유도 · 11Mbps)'
            : (effMode === '1080p' ? 'Full HD 1080p' : '표준 고선명 720p');
        showStudioSwitchCompleteOsd('송출 화질 전환 완료', label, '🎥', 1000);
        toast(`송출 화질 모드가 [${label}]로 설정되었습니다.`);
    }

    function onStudioSharpenToggle(enabled) {
        studioSharpenEnabled = Boolean(enabled);
        try { localStorage.setItem(tKey('studio_sharpen_enabled'), studioSharpenEnabled ? '1' : '0'); } catch (e) {}
        showStudioSwitchCompleteOsd(
            studioSharpenEnabled ? '실시간 선명도 보정 켜짐' : '실시간 선명도 보정 꺼짐',
            studioSharpenEnabled ? '강도 0.35 적용' : '원본 선명도 복귀',
            '✨',
            1000
        );
        toast(studioSharpenEnabled ? '✨ 실시간 선명도 보정(0.35) 켜짐' : '실시간 선명도 보정 꺼짐');
    }

    function hasActiveLocalOrWebRtcVideo() {
        const videoEl = document.getElementById('monitorVideo');
        return Boolean(
            (webcamStream && webcamStream.active)
            || (screenStream && screenStream.active)
            || (videoEl && videoEl.style.display !== 'none' && videoEl.readyState >= 2 && videoEl.videoWidth > 0)
        );
    }

    function canUseBrowserH264Passthrough() {
        if (studioEncoderFallbackActive) return false;
        const hasWc = Boolean(studioWebCodecsProbe && studioWebCodecsProbe.supported && global.StudioAdaptiveEncoder && typeof global.StudioAdaptiveEncoder.createWebCodecsH264Publisher === 'function');
        const hasMr = Boolean(studioHwProfile && studioHwProfile.h264Supported && studioHwProfile.h264MimeType && global.StudioAdaptiveEncoder && typeof global.StudioAdaptiveEncoder.createBrowserH264Publisher === 'function');
        if (!hasWc && !hasMr) return false;
        return hasActiveLocalOrWebRtcVideo();
    }

    function stopBrowserH264Publisher() {
        if (browserH264Publisher) {
            try { browserH264Publisher.stop(); } catch (e) {}
            browserH264Publisher = null;
        }
        activeH264StreamId = '';
        activeH264Mode = '';
        updateStudioEncoderBadge();
    }

    async function fallbackActiveStreamsToServer(reason) {
        if (studioEncoderFallbackActive) return;
        studioEncoderFallbackActive = true;
        stopBrowserH264Publisher();
        updateStudioEncoderBadge('☁️ 서버 인코딩 폴백');
        try {
            const dim = getRtmpOutputDimensions();
            await safeFetchJson('/api/rtmp/fallback-to-server', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ width: dim.w, height: dim.h, reason: String(reason || 'client_fallback') })
            });
            toast('🔄 브라우저 인코딩 지연/오류로 서버 인코딩 모드로 자동 전환했습니다.');
        } catch (e) {}
    }

    async function downgradePassthroughTo720p(reason) {
        const curMode = getEffectiveStudioQualityMode();
        if (curMode === '1440p') {
            studioQualityProfile = '1080p';
            try { localStorage.setItem(tKey('studio_quality_profile'), '1080p'); } catch (e) {}
            const qSel = document.getElementById('studioQualityProfileSelect');
            if (qSel) qSel.value = '1080p';
            const vBitInp = document.getElementById('ytVideoBitrateInput');
            if (vBitInp) vBitInp.value = '6500';
            stopBrowserH264Publisher();
            toast('⚠️ PC 부하가 감지되어 1440p → 1080p 모드로 자동 하향했습니다.');
            await fallbackActiveStreamsToServer('downgrade_1080p_' + String(reason || ''));
            return;
        }
        if (curMode === '720p') {
            await fallbackActiveStreamsToServer('sustained_lag_720p_' + String(reason || ''));
            return;
        }
        studioQualityProfile = '720p';
        try { localStorage.setItem(tKey('studio_quality_profile'), '720p'); } catch (e) {}
        const qSel = document.getElementById('studioQualityProfileSelect');
        if (qSel) qSel.value = '720p';
        const vBitInp = document.getElementById('ytVideoBitrateInput');
        if (vBitInp) vBitInp.value = '4500';
        stopBrowserH264Publisher();
        toast('⚠️ PC 부하가 감지되어 720p 고선명 모드로 자동 전환했습니다.');
        await fallbackActiveStreamsToServer('downgrade_720p_' + String(reason || ''));
    }

    function ensureBrowserH264PublisherStarted(streamId, bitrateKbps, requestedMode) {
        if (!streamId || !ytCompositeCanvas || !global.StudioAdaptiveEncoder) return false;
        const mode = requestedMode || activeH264Mode || 'h264_passthrough';
        if (browserH264Publisher && browserH264Publisher.isRunning() && activeH264StreamId === streamId) {
            return true;
        }
        stopBrowserH264Publisher();
        activeH264StreamId = streamId;
        activeH264Mode = mode;

        const getCsrfHeaders = () => {
            const h = {};
            const tok = (global.StudioCommon && typeof global.StudioCommon.getCsrfToken === 'function')
                ? global.StudioCommon.getCsrfToken()
                : (global.__CSRF_TOKEN__ || '');
            if (tok) h['X-CSRF-Token'] = tok;
            return h;
        };

        // Tier 1: WebCodecs VideoEncoder Precision H.264 CBR (Annex-B)
        if (mode === 'h264_annexb_passthrough') {
            if (studioWebCodecsProbe && studioWebCodecsProbe.supported && typeof global.StudioAdaptiveEncoder.createWebCodecsH264Publisher === 'function') {
                const dim = getRtmpOutputDimensions();
                const wcPub = global.StudioAdaptiveEncoder.createWebCodecsH264Publisher({
                    canvas: ytCompositeCanvas,
                    codec: studioWebCodecsProbe.codec || 'avc1.64002a',
                    hardwareAcceleration: studioWebCodecsProbe.hardwareAcceleration || 'prefer-hardware',
                    width: dim.w,
                    height: dim.h,
                    videoBitsPerSecond: Math.max(1500000, Number(bitrateKbps || 6500) * 1000),
                    fps: 30,
                    streamId: streamId,
                    chunkEndpoint: obsUrl('/api/rtmp/h264-chunk'),
                    getHeaders: getCsrfHeaders,
                    onDegradeNeeded: (reason) => { downgradePassthroughTo720p(reason); },
                    onFallbackNeeded: (reason) => { fallbackActiveStreamsToServer(reason); }
                });
                if (wcPub && wcPub.start()) {
                    browserH264Publisher = wcPub;
                    updateStudioEncoderBadge();
                    return true;
                }
            }
            // Server FFmpeg expects Annex-B H.264 for h264_annexb_passthrough; do NOT send Matroska chunks into -f h264
            browserH264Publisher = null;
            activeH264StreamId = '';
            activeH264Mode = '';
            return false;
        }

        // Tier 2: MediaRecorder Matroska H.264 passthrough
        if (studioHwProfile && studioHwProfile.h264Supported && typeof global.StudioAdaptiveEncoder.createBrowserH264Publisher === 'function') {
            const pub = global.StudioAdaptiveEncoder.createBrowserH264Publisher({
                canvas: ytCompositeCanvas,
                mimeType: studioHwProfile.h264MimeType,
                videoBitsPerSecond: Math.max(1500000, Number(bitrateKbps || 5000) * 1000),
                fps: 30,
                streamId: streamId,
                chunkEndpoint: obsUrl('/api/rtmp/h264-chunk'),
                getHeaders: getCsrfHeaders,
                onDegradeNeeded: (reason) => { downgradePassthroughTo720p(reason); },
                onFallbackNeeded: (reason) => { fallbackActiveStreamsToServer(reason); }
            });
            if (pub && pub.start()) {
                browserH264Publisher = pub;
                updateStudioEncoderBadge();
                return true;
            }
        }

        browserH264Publisher = null;
        activeH264StreamId = '';
        activeH264Mode = '';
        return false;
    }

    function preparePassthroughLaunchParams() {
        studioEncoderFallbackActive = false;
        const usePt = canUseBrowserH264Passthrough();
        if (usePt) {
            const preferWc = Boolean(studioWebCodecsProbe && studioWebCodecsProbe.supported && global.StudioAdaptiveEncoder && typeof global.StudioAdaptiveEncoder.createWebCodecsH264Publisher === 'function');
            const mode = preferWc ? 'h264_annexb_passthrough' : 'h264_passthrough';
            activeH264Mode = mode;
            if (!activeH264StreamId) {
                activeH264StreamId = (preferWc ? 'wc_' : 'h264_') + Date.now() + '_' + Math.random().toString(36).slice(2, 8);
            }
            return {
                input_mode: mode,
                h264_stream_id: activeH264StreamId,
                sharpen: studioSharpenEnabled
            };
        }
        activeH264Mode = '';
        return {
            input_mode: 'server_mjpeg',
            h264_stream_id: '',
            sharpen: studioSharpenEnabled
        };
    }

    function getRtmpOutputDimensions() {
        const isVertical = (currentResW || 720) < (currentResH || 1280);
        const effMode = getEffectiveStudioQualityMode();
        if (effMode === '1440p') {
            return {
                w: isVertical ? 1440 : 2560,
                h: isVertical ? 2560 : 1440
            };
        }
        const presetVal = document.getElementById('resolutionPresetSelect')?.value || '';
        const useFhd = (effMode === '1080p') || (studioQualityProfile === 'auto' && (presetVal === '1080x1920' || presetVal === '1920x1080'));
        return {
            w: useFhd ? (isVertical ? 1080 : 1920) : (isVertical ? 720 : 1280),
            h: useFhd ? (isVertical ? 1920 : 1080) : (isVertical ? 1280 : 720)
        };
    }

    async function startYouTubeDirectRtmp() {
        const streamKey = document.getElementById('ytStreamKeyInput')?.value.trim() || '';
        const rtmpUrl = document.getElementById('ytRtmpUrlInput')?.value.trim() || 'rtmp://a.rtmp.youtube.com/live2';
        const chInput = document.getElementById('ytChannelInput')?.value.trim() || '';
        if (!streamKey) {
            switchYtSubTab('yt-subtab-youtube');
            toast('유튜브 스트림 키를 입력해 주세요.');
            document.getElementById('ytStreamKeyInput')?.focus();
            return;
        }
        const btn = document.getElementById('btnStartYtRtmp');
        try {
            if (btn) { btn.innerText = '⏳ 연결 중...'; btn.disabled = true; }
            await captureAndSendCompositeFrame();
            await ensureWebCodecsProbeReady(400);
            const dim = getRtmpOutputDimensions();
            const ptParams = preparePassthroughLaunchParams();
            const ytBitrate = parseInt(document.getElementById('ytVideoBitrateInput')?.value || (Math.max(dim.w, dim.h) >= 2200 ? '11000' : (Math.max(dim.w, dim.h) >= 1600 ? '6500' : '5000')), 10) || 5000;
            const { ok, data } = await safeFetchJson('/api/youtube/rtmp/start', {
                method: 'POST',
                headers: getOverlaySyncHeaders({ 'Content-Type': 'application/json' }),
                body: JSON.stringify({
                    title: document.getElementById('simulcastUnifiedTitleInput')?.value.trim() || '',
                    rtmp_url: rtmpUrl,
                    stream_key: streamKey,
                    channel_input: chInput,
                    width: dim.w,
                    height: dim.h,
                    fps: 30,
                    video_bitrate_kbps: ytBitrate,
                    audio_bitrate_kbps: parseInt(document.getElementById('ytAudioBitrateInput')?.value || '128', 10) || 128,
                    keyframe_interval_sec: parseInt(document.getElementById('ytKeyframeIntervalInput')?.value || '2', 10) || 2,
                    input_mode: ptParams.input_mode,
                    h264_stream_id: ptParams.h264_stream_id,
                    sharpen: ptParams.sharpen
                })
            });
            if (ok && data.status === 'ok') {
                isYouTubeRtmpActive = true;
                if (isPassthroughModeName(ptParams.input_mode) && data.rtmp && data.rtmp.passthrough_active) {
                    const startedPub = ensureBrowserH264PublisherStarted(ptParams.h264_stream_id, ytBitrate, ptParams.input_mode);
                    if (!startedPub) await fallbackActiveStreamsToServer('publisher_start_failed');
                }
                runYouTubeCompositeCanvasLoop(true);
                toast(browserH264Publisher && browserH264Publisher.isRunning()
                    ? '⚡ 로컬 PC H.264 패스스루로 유튜브 송출을 시작했습니다.'
                    : '🟡 유튜브 송출 신호를 전송하고 있습니다.');
                await syncYouTubeDirectStatus();
            } else {
                toast(data.message || '유튜브 송출 시작 실패');
            }
        } catch (e) {
            toast('유튜브 송출 통신 오류: ' + e.message);
        } finally {
            if (btn) { btn.innerText = '▶️ 유튜브 단독'; btn.disabled = false; }
        }
    }

    async function stopYouTubeDirectRtmp() {
        try {
            isYouTubeRtmpActive = false;
            if (!isTikTokRtmpActive && !isInstagramRtmpActive) stopBrowserH264Publisher();
            const { ok, data } = await safeFetchJson('/api/youtube/rtmp/stop', { method: 'POST' });
            if (data && data.broadcast_ended) {
                applyBroadcastEndStudioReset(data);
                toast('⏹️ 방송이 종료되어 기록에 저장되었습니다.');
            } else if (ok) {
                toast('⏹️ 유튜브 송출이 종료되었습니다.');
            } else {
                toast(data.message || '유튜브 송출 종료 중 오류가 발생했습니다.');
            }
            await syncYouTubeDirectStatus();
        } catch (e) {
            toast('유튜브 송출 종료 오류: ' + (e && e.message ? e.message : ''));
        }
    }

    async function saveTikTokDirectConfig() {
        try {
            await fetch('/api/tiktok/config', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    channel_input: document.getElementById('ttChannelInput')?.value.trim() || '',
                    rtmp_url: document.getElementById('ttRtmpUrlInput')?.value.trim() || '',
                    stream_key: document.getElementById('ttStreamKeyInput')?.value.trim() || '',
                    video_bitrate_kbps: parseInt(document.getElementById('ttVideoBitrateInput')?.value || '4000', 10) || 4000,
                    audio_bitrate_kbps: parseInt(document.getElementById('ytAudioBitrateInput')?.value || '128', 10) || 128,
                    keyframe_interval_sec: parseInt(document.getElementById('ttKeyframeIntervalInput')?.value || '1', 10) || 1,
                    audio_gain_pct: parseInt(document.getElementById('ytAudioGainSlider')?.value || '240', 10) || 240
                })
            });
        } catch (e) {}
    }

    async function connectTikTokDirectChat() {
        const chInput = document.getElementById('ttChannelInput')?.value.trim() || '';
        if (!chInput) {
            toast('틱톡 아이디(@핸들) 또는 라이브 URL을 입력해 주세요.');
            return;
        }
        const btn = document.getElementById('btnTtChatConnect');
        try {
            if (btn) { btn.innerText = '⏳ 연결 중...'; btn.disabled = true; }
            const { ok, data } = await safeFetchJson('/api/tiktok/chat/connect', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ channel_input: chInput })
            });
            if (ok && data.status === 'ok') {
                toast('🎵 틱톡 실시간 채팅 연결이 시작되었습니다.');
                await syncYouTubeDirectStatus();
            } else {
                toast(data.message || '틱톡 채팅 연결 실패');
            }
        } catch (e) {
            toast('틱톡 채팅 연결 오류: ' + e.message);
        } finally {
            if (btn) { btn.innerText = '💬 채팅 연결'; btn.disabled = false; }
        }
    }

    async function disconnectTikTokDirectChat() {
        try {
            await fetch('/api/tiktok/chat/disconnect', { method: 'POST' });
            toast('틱톡 채팅 연결이 해제되었습니다.');
            await syncYouTubeDirectStatus();
        } catch (e) {}
    }

    async function startTikTokDirectRtmp() {
        const streamKey = document.getElementById('ttStreamKeyInput')?.value.trim() || '';
        const rtmpUrl = document.getElementById('ttRtmpUrlInput')?.value.trim() || '';
        const chInput = document.getElementById('ttChannelInput')?.value.trim() || '';
        if (!rtmpUrl || !streamKey) {
            switchYtSubTab('yt-subtab-tiktok');
            toast('틱톡 서버 주소와 스트림 키를 입력해 주세요.');
            return;
        }
        const btn = document.getElementById('btnStartTtRtmp');
        try {
            if (btn) { btn.innerText = '⏳ 연결 중...'; btn.disabled = true; }
            await captureAndSendCompositeFrame();
            await ensureWebCodecsProbeReady(400);
            const dim = getRtmpOutputDimensions();
            const ptParams = preparePassthroughLaunchParams();
            const ttBitrate = parseInt(document.getElementById('ttVideoBitrateInput')?.value || '4000', 10) || 4000;
            const { ok, data } = await safeFetchJson('/api/tiktok/rtmp/start', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    title: document.getElementById('simulcastUnifiedTitleInput')?.value.trim() || '',
                    rtmp_url: rtmpUrl,
                    stream_key: streamKey,
                    channel_input: chInput,
                    width: dim.w,
                    height: dim.h,
                    fps: 30,
                    video_bitrate_kbps: ttBitrate,
                    audio_bitrate_kbps: parseInt(document.getElementById('ytAudioBitrateInput')?.value || '128', 10) || 128,
                    keyframe_interval_sec: parseInt(document.getElementById('ttKeyframeIntervalInput')?.value || '2', 10) || 2,
                    input_mode: ptParams.input_mode,
                    h264_stream_id: ptParams.h264_stream_id,
                    sharpen: ptParams.sharpen
                })
            });
            if (ok && data.status === 'ok') {
                isTikTokRtmpActive = true;
                if (isPassthroughModeName(ptParams.input_mode) && data.rtmp && data.rtmp.passthrough_active) {
                    const startedPub = ensureBrowserH264PublisherStarted(ptParams.h264_stream_id, ttBitrate, ptParams.input_mode);
                    if (!startedPub) await fallbackActiveStreamsToServer('publisher_start_failed');
                }
                runYouTubeCompositeCanvasLoop(true);
                toast('🟡 틱톡 송출 신호를 전송하고 있습니다.');
                await syncYouTubeDirectStatus();
            } else {
                toast(data.message || '틱톡 송출 시작 실패');
            }
        } catch (e) {
            toast('틱톡 송출 통신 오류: ' + e.message);
        } finally {
            if (btn) { btn.innerText = '🎵 틱톡 단독'; btn.disabled = false; }
        }
    }

    async function stopTikTokDirectRtmp() {
        try {
            isTikTokRtmpActive = false;
            if (!isYouTubeRtmpActive && !isInstagramRtmpActive) stopBrowserH264Publisher();
            const { ok, data } = await safeFetchJson('/api/tiktok/rtmp/stop', { method: 'POST' });
            if (data && data.broadcast_ended) {
                applyBroadcastEndStudioReset(data);
                toast('⏹️ 방송이 종료되어 기록에 저장되었습니다.');
            } else if (ok) {
                toast('⏹️ 틱톡 송출이 종료되었습니다.');
            } else {
                toast(data.message || '틱톡 송출 종료 중 오류가 발생했습니다.');
            }
            await syncYouTubeDirectStatus();
        } catch (e) {
            toast('틱톡 송출 종료 오류: ' + (e && e.message ? e.message : ''));
        }
    }

    async function saveInstagramDirectConfig() {
        try {
            await fetch('/api/instagram/config', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    channel_input: document.getElementById('igChannelInput')?.value.trim() || '',
                    rtmp_url: document.getElementById('igRtmpUrlInput')?.value.trim() || 'rtmps://live-upload.instagram.com:443/rtmp/',
                    stream_key: document.getElementById('igStreamKeyInput')?.value.trim() || '',
                    video_bitrate_kbps: parseInt(document.getElementById('igVideoBitrateInput')?.value || '2500', 10) || 2500,
                    audio_bitrate_kbps: parseInt(document.getElementById('ytAudioBitrateInput')?.value || '128', 10) || 128,
                    keyframe_interval_sec: parseInt(document.getElementById('igKeyframeIntervalInput')?.value || '2', 10) || 2,
                    audio_gain_pct: parseInt(document.getElementById('ytAudioGainSlider')?.value || '240', 10) || 240
                })
            });
        } catch (e) {}
    }

    async function connectInstagramDirectChat() {
        const chInput = document.getElementById('igChannelInput')?.value.trim() || '';
        if (!chInput) {
            toast('인스타그램 아이디(@핸들) 또는 라이브 URL을 입력해 주세요.');
            return;
        }
        const btn = document.getElementById('btnIgChatConnect');
        try {
            if (btn) { btn.innerText = '⏳ 연결 중...'; btn.disabled = true; }
            const { ok, data } = await safeFetchJson('/api/instagram/chat/connect', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ channel_input: chInput })
            });
            if (ok && data.status === 'ok') {
                toast('📸 인스타그램 실시간 채팅 연결이 시작되었습니다.');
                await syncYouTubeDirectStatus();
            } else {
                toast(data.message || '인스타그램 채팅 연결 실패');
            }
        } catch (e) {
            toast('인스타그램 채팅 연결 오류: ' + e.message);
        } finally {
            if (btn) { btn.innerText = '💬 채팅 연결'; btn.disabled = false; }
        }
    }

    async function disconnectInstagramDirectChat() {
        try {
            await fetch('/api/instagram/chat/disconnect', { method: 'POST' });
            toast('인스타그램 채팅 연결이 해제되었습니다.');
            await syncYouTubeDirectStatus();
        } catch (e) {}
    }

    async function startInstagramDirectRtmp() {
        const streamKey = document.getElementById('igStreamKeyInput')?.value.trim() || '';
        const rtmpUrl = document.getElementById('igRtmpUrlInput')?.value.trim() || 'rtmps://live-upload.instagram.com:443/rtmp/';
        const chInput = document.getElementById('igChannelInput')?.value.trim() || '';
        if (!streamKey) {
            switchYtSubTab('yt-subtab-instagram');
            toast('인스타그램 스트림 키를 입력해 주세요.');
            document.getElementById('igStreamKeyInput')?.focus();
            return;
        }
        const btn = document.getElementById('btnStartIgRtmp');
        try {
            if (btn) { btn.innerText = '⏳ 연결 중...'; btn.disabled = true; }
            await captureAndSendCompositeFrame();
            await ensureWebCodecsProbeReady(400);
            const dim = getRtmpOutputDimensions();
            const ptParams = preparePassthroughLaunchParams();
            const igBitrate = parseInt(document.getElementById('igVideoBitrateInput')?.value || '2500', 10) || 2500;
            const { ok, data } = await safeFetchJson('/api/instagram/rtmp/start', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    title: document.getElementById('simulcastUnifiedTitleInput')?.value.trim() || '',
                    rtmp_url: rtmpUrl,
                    stream_key: streamKey,
                    channel_input: chInput,
                    width: dim.w,
                    height: dim.h,
                    fps: 30,
                    video_bitrate_kbps: igBitrate,
                    audio_bitrate_kbps: parseInt(document.getElementById('ytAudioBitrateInput')?.value || '128', 10) || 128,
                    keyframe_interval_sec: parseInt(document.getElementById('igKeyframeIntervalInput')?.value || '2', 10) || 2,
                    input_mode: ptParams.input_mode,
                    h264_stream_id: ptParams.h264_stream_id,
                    sharpen: ptParams.sharpen
                })
            });
            if (ok && data.status === 'ok') {
                isInstagramRtmpActive = true;
                if (isPassthroughModeName(ptParams.input_mode) && data.rtmp && data.rtmp.passthrough_active) {
                    const startedPub = ensureBrowserH264PublisherStarted(ptParams.h264_stream_id, igBitrate, ptParams.input_mode);
                    if (!startedPub) await fallbackActiveStreamsToServer('publisher_start_failed');
                }
                runYouTubeCompositeCanvasLoop(true);
                toast('🟡 인스타그램 송출 신호를 전송하고 있습니다.');
                await syncYouTubeDirectStatus();
            } else {
                toast(data.message || '인스타그램 송출 시작 실패');
            }
        } catch (e) {
            toast('인스타그램 송출 통신 오류: ' + e.message);
        } finally {
            if (btn) { btn.innerText = '📸 인스타 단독'; btn.disabled = false; }
        }
    }

    async function stopInstagramDirectRtmp() {
        try {
            isInstagramRtmpActive = false;
            if (!isYouTubeRtmpActive && !isTikTokRtmpActive) stopBrowserH264Publisher();
            const { ok, data } = await safeFetchJson('/api/instagram/rtmp/stop', { method: 'POST' });
            if (data && data.broadcast_ended) {
                applyBroadcastEndStudioReset(data);
                toast('⏹️ 방송이 종료되어 기록에 저장되었습니다.');
            } else if (ok) {
                toast('⏹️ 인스타그램 송출이 종료되었습니다.');
            } else {
                toast(data.message || '인스타그램 송출 종료 중 오류가 발생했습니다.');
            }
            await syncYouTubeDirectStatus();
        } catch (e) {
            toast('인스타그램 송출 종료 오류: ' + (e && e.message ? e.message : ''));
        }
    }

    async function startSimulcastDirectRtmp() {
        const ytStreamKey = document.getElementById('ytStreamKeyInput')?.value.trim() || '';
        const ttStreamKey = document.getElementById('ttStreamKeyInput')?.value.trim() || '';
        const igStreamKey = document.getElementById('igStreamKeyInput')?.value.trim() || '';
        if (!ytStreamKey && !ttStreamKey && !igStreamKey) {
            toast('유튜브, 틱톡 또는 인스타그램 스트림 키를 최소 1개 이상 입력해 주세요.');
            return;
        }
        const btn = document.getElementById('btnStartSimulcastRtmp');
        try {
            if (btn) { btn.innerText = '⏳ 동시 송출 연결 중...'; btn.disabled = true; }
            await captureAndSendCompositeFrame();
            await ensureWebCodecsProbeReady(400);
            const dim = getRtmpOutputDimensions();
            const ptParams = preparePassthroughLaunchParams();
            const audioBitrate = parseInt(document.getElementById('ytAudioBitrateInput')?.value || '128', 10) || 128;
            const ytSimBitrate = parseInt(document.getElementById('ytVideoBitrateInput')?.value || (dim.h >= 1600 || dim.w >= 1600 ? '6500' : '5000'), 10) || 5000;
            const ttSimBitrate = parseInt(document.getElementById('ttVideoBitrateInput')?.value || '4000', 10) || 4000;
            const igSimBitrate = parseInt(document.getElementById('igVideoBitrateInput')?.value || '2500', 10) || 2500;
            const { ok, data } = await safeFetchJson('/api/simulcast/rtmp/start', {
                method: 'POST',
                headers: getOverlaySyncHeaders({ 'Content-Type': 'application/json' }),
                body: JSON.stringify({
                    title: document.getElementById('simulcastUnifiedTitleInput')?.value.trim() || '',
                    width: dim.w,
                    height: dim.h,
                    fps: 30,
                    input_mode: ptParams.input_mode,
                    h264_stream_id: ptParams.h264_stream_id,
                    sharpen: ptParams.sharpen,
                    yt_rtmp_url: document.getElementById('ytRtmpUrlInput')?.value.trim() || 'rtmp://a.rtmp.youtube.com/live2',
                    yt_stream_key: ytStreamKey,
                    yt_channel_input: document.getElementById('ytChannelInput')?.value.trim() || '',
                    yt_video_bitrate_kbps: ytSimBitrate,
                    yt_audio_bitrate_kbps: audioBitrate,
                    yt_keyframe_interval_sec: parseInt(document.getElementById('ytKeyframeIntervalInput')?.value || '2', 10) || 2,
                    tt_rtmp_url: document.getElementById('ttRtmpUrlInput')?.value.trim() || 'rtmp://push.tiktok.com/live',
                    tt_stream_key: ttStreamKey,
                    tt_channel_input: document.getElementById('ttChannelInput')?.value.trim() || '',
                    tt_video_bitrate_kbps: ttSimBitrate,
                    tt_audio_bitrate_kbps: audioBitrate,
                    tt_keyframe_interval_sec: parseInt(document.getElementById('ttKeyframeIntervalInput')?.value || '2', 10) || 2,
                    ig_rtmp_url: document.getElementById('igRtmpUrlInput')?.value.trim() || 'rtmps://live-upload.instagram.com:443/rtmp/',
                    ig_stream_key: igStreamKey,
                    ig_channel_input: document.getElementById('igChannelInput')?.value.trim() || '',
                    ig_video_bitrate_kbps: igSimBitrate,
                    ig_audio_bitrate_kbps: audioBitrate,
                    ig_keyframe_interval_sec: parseInt(document.getElementById('igKeyframeIntervalInput')?.value || '2', 10) || 2
                })
            });
            if (ok && data.status === 'ok') {
                if (data.rtmp && data.rtmp.active) isYouTubeRtmpActive = true;
                if (data.tiktok_rtmp && data.tiktok_rtmp.active) isTikTokRtmpActive = true;
                if (data.instagram_rtmp && data.instagram_rtmp.active) isInstagramRtmpActive = true;
                const anyPt = Boolean(
                    (data.rtmp && data.rtmp.passthrough_active)
                    || (data.tiktok_rtmp && data.tiktok_rtmp.passthrough_active)
                    || (data.instagram_rtmp && data.instagram_rtmp.passthrough_active)
                );
                if (isPassthroughModeName(ptParams.input_mode) && anyPt) {
                    const maxBps = Math.max(ytStreamKey ? ytSimBitrate : 0, ttStreamKey ? ttSimBitrate : 0, igStreamKey ? igSimBitrate : 0) || 5000;
                    const startedPub = ensureBrowserH264PublisherStarted(ptParams.h264_stream_id, maxBps, ptParams.input_mode);
                    if (!startedPub) await fallbackActiveStreamsToServer('publisher_start_failed');
                }
                runYouTubeCompositeCanvasLoop(true);
                toast(`🟡 ${data.message || '동시 송출 신호를 전송하기 시작했습니다.'}`);
                await syncYouTubeDirectStatus();
            } else {
                toast(data.message || '동시 송출 시작 실패');
            }
        } catch (e) {
            toast('동시 송출 통신 오류: ' + e.message);
        } finally {
            if (btn) { btn.innerText = '🔴 유튜브 + 틱톡 + 인스타 동시 송출 시작'; btn.disabled = false; }
        }
    }

    async function stopSimulcastDirectRtmp() {
        const btnStop = document.getElementById('btnStopSimulcastRtmp');
        const unifiedTitle = document.getElementById('simulcastUnifiedTitleInput')?.value.trim() || '';
        try {
            if (btnStop) { btnStop.disabled = true; btnStop.innerText = '⏳ 방송 종료 및 저장 중...'; }
            isYouTubeRtmpActive = false;
            isTikTokRtmpActive = false;
            isInstagramRtmpActive = false;
            stopBrowserH264Publisher();
            const { ok, data } = await safeFetchJson('/api/simulcast/rtmp/stop', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ title: unifiedTitle })
            });
            if (ok) {
                applyBroadcastEndStudioReset(data || {});
                toast('⏹️ 방송이 종료되어 이전 기록에 저장되고 화면이 초기화되었습니다.');
            } else {
                toast(data.message || '동시 송출 종료 중 오류가 발생했습니다.');
            }
            await syncYouTubeDirectStatus();
        } catch (e) {
            toast('동시 송출 종료 오류: ' + (e && e.message ? e.message : ''));
        } finally {
            if (btnStop) {
                btnStop.disabled = false;
                btnStop.innerHTML = '<span>⏹️ 방송 종료 (기록 저장 후 초기화)</span>';
            }
        }
    }

    // ------------------------------------------------------------------
    // 10. 실시간 캔버스 합성 루프 & 상태 텔레메트리
    // ------------------------------------------------------------------
    const STUDIO_OVERLAY_CLIENT_ID = 'st_' + Math.random().toString(36).slice(2, 10) + '_' + Date.now().toString(36);
    let currentStudioOverlayRev = 0;
    let ytLastUploadedOverlayDigest = '';
    let ytLastOverlayOwnerClientId = '';
    let ytUploadingFrame = false;
    let ytRtmpFrameSeq = 0;
    let ytRtmpInFlight = 0;
    const MAX_RTMP_IN_FLIGHT = 2;
    let ytLastOverlaySyncTs = 0;
    let ytUploadingOverlay = false;
    let ytPendingOverlayResync = false;
    let ytPinnedImgCache = null;
    let ytPinnedImgSrc = '';
    let ytLoopWorker = null;
    const ytWorkerCbs = new Map();
    let ytWorkerSeq = 0;

    function getOverlaySyncHeaders(extra = {}, isForce = false) {
        return Object.assign(
            {
                'X-Studio-Client-Id': STUDIO_OVERLAY_CLIENT_ID,
                'X-Overlay-Rev': String(currentStudioOverlayRev || 0),
            },
            isForce ? { 'X-Overlay-Force': '1' } : {},
            extra
        );
    }

    function updateStudioOverlayRevFromData(data) {
        if (data && data.overlay_rev !== undefined) {
            const nextRev = Number(data.overlay_rev) || 0;
            if (nextRev >= currentStudioOverlayRev) {
                currentStudioOverlayRev = nextRev;
                ytLastUploadedOverlayDigest = '';
            }
        }
    }

    function isAnyDirectRtmpActive() {
        return Boolean(isYouTubeRtmpActive || isTikTokRtmpActive || isInstagramRtmpActive);
    }

    function ytWorkerSleep(ms) {
        try {
            if (!ytLoopWorker) {
                const blob = new Blob([
                    'self.onmessage = function(e) { setTimeout(function() { self.postMessage(e.data.id); }, e.data.ms); };'
                ], { type: 'application/javascript' });
                ytLoopWorker = new Worker(URL.createObjectURL(blob));
                ytLoopWorker.onmessage = function (e) {
                    const cb = ytWorkerCbs.get(e.data);
                    if (cb) {
                        ytWorkerCbs.delete(e.data);
                        cb();
                    }
                };
            }
            return new Promise((resolve) => {
                const id = ++ytWorkerSeq;
                ytWorkerCbs.set(id, resolve);
                ytLoopWorker.postMessage({ id, ms });
            });
        } catch (e) {
            return new Promise((r) => setTimeout(r, ms));
        }
    }

    function drawRoundRectPath(ctx, x, y, w, h, r) {
        const radius = Math.max(0, Math.min(r, w / 2, h / 2));
        ctx.beginPath();
        ctx.moveTo(x + radius, y);
        ctx.lineTo(x + w - radius, y);
        ctx.quadraticCurveTo(x + w, y, x + w, y + radius);
        ctx.lineTo(x + w, y + h - radius);
        ctx.quadraticCurveTo(x + w, y + h, x + w - radius, y + h);
        ctx.lineTo(x + radius, y + h);
        ctx.quadraticCurveTo(x, y + h, x, y + h - radius);
        ctx.lineTo(x, y + radius);
        ctx.quadraticCurveTo(x, y, x + radius, y);
        ctx.closePath();
    }

    function fillAndStrokeRoundRect(ctx, x, y, w, h, r, fillStyle, strokeStyle, lineWidth = 2) {
        drawRoundRectPath(ctx, x, y, w, h, r);
        if (fillStyle) { ctx.fillStyle = fillStyle; ctx.fill(); }
        if (strokeStyle) { ctx.strokeStyle = strokeStyle; ctx.lineWidth = lineWidth; ctx.stroke(); }
    }

    function wrapCanvasLines(ctx, text, maxWidth, maxLines = 2) {
        const raw = String(text || '').trim();
        if (!raw) return [];
        const lines = [];
        const paragraphs = raw.split(/\r?\n/);
        const fitWithEllipsis = (lineStr) => {
            const words = lineStr.trim().split(/\s+/).filter(Boolean);
            while (words.length > 1 && ctx.measureText(words.join(' ') + '…').width > maxWidth) words.pop();
            let candidate = words.join(' ');
            while (candidate.length > 1 && ctx.measureText(candidate + '…').width > maxWidth) candidate = candidate.slice(0, -1).trim();
            return candidate + '…';
        };
        for (let pIdx = 0; pIdx < paragraphs.length; pIdx++) {
            const words = paragraphs[pIdx].trim().split(/\s+/).filter(Boolean);
            let current = '';
            for (let wIdx = 0; wIdx < words.length; wIdx++) {
                const word = words[wIdx];
                const testLine = current ? (current + ' ' + word) : word;
                if (ctx.measureText(testLine).width <= maxWidth) {
                    current = testLine;
                    continue;
                }
                if (current) {
                    if (lines.length + 1 >= maxLines) {
                        lines.push(fitWithEllipsis(current + ' ' + words.slice(wIdx).join(' ')));
                        return lines;
                    }
                    lines.push(current);
                    current = word;
                } else {
                    current = word;
                }
            }
            if (current) {
                lines.push(current);
                if (lines.length >= maxLines) return lines;
            }
        }
        return lines;
    }

    async function captureAndSendCompositeFrame(forceOverlayUpload = false) {
        if (ytUploadingFrame) {
            if (forceOverlayUpload) ytPendingOverlayResync = true;
            return;
        }
        ytUploadingFrame = true;
        try {
            const isVert = currentResW < currentResH;
            const targetW = currentResW || (isVert ? 720 : 1280);
            const targetH = currentResH || (isVert ? 1280 : 720);
            const resScale = isVert ? (targetW / 720) : (targetW / 1280);
            if (!ytCompositeCanvas) ytCompositeCanvas = document.createElement('canvas');
            if (ytCompositeCanvas.width !== targetW || ytCompositeCanvas.height !== targetH) {
                ytCompositeCanvas.width = targetW;
                ytCompositeCanvas.height = targetH;
            }
            if (!ytOverlayOnlyCanvas) ytOverlayOnlyCanvas = document.createElement('canvas');
            if (ytOverlayOnlyCanvas.width !== targetW || ytOverlayOnlyCanvas.height !== targetH) {
                ytOverlayOnlyCanvas.width = targetW;
                ytOverlayOnlyCanvas.height = targetH;
            }
            const mainCtx = ytCompositeCanvas.getContext('2d');
            if (mainCtx) {
                mainCtx.imageSmoothingEnabled = true;
                mainCtx.imageSmoothingQuality = 'high';
            }
            const ctx = ytOverlayOnlyCanvas.getContext('2d');
            ctx.clearRect(0, 0, targetW, targetH);

            const iframeEl = document.getElementById('overlayIframe');
            const iframeWin = iframeEl ? iframeEl.contentWindow : null;
            let iframeDoc = null;
            try { iframeDoc = iframeEl ? iframeEl.contentDocument : null; } catch (e) {}
            const ovData = (iframeWin && (iframeWin.lastOverlayData || iframeWin.__lastOverlayData)) ? (iframeWin.lastOverlayData || iframeWin.__lastOverlayData) : null;
            const theme = document.getElementById('themeSelect')?.value || 'neon-dark';
            const isWhiteTheme = (theme === 'modern-white');
            const isPinkTheme = (theme === 'vivid-pink');

            mainCtx.fillStyle = currentBgMode === 'chromakey' ? '#00ff00' : '#0f172a';
            mainCtx.fillRect(0, 0, targetW, targetH);

            const videoEl = document.getElementById('monitorVideo');
            const imgEl = document.getElementById('monitorStreamImg');
            const subVideoEl = document.getElementById('subMonitorVideo');
            const subImgEl = document.getElementById('subMonitorStreamImg');
            const layoutMode = camSwitcherState.layout_mode || 'single';

            const drawSourceCover = (ctx2d, srcEl, dx, dy, dw, dh, mirror) => {
                if (!srcEl) return false;
                const sw = srcEl.videoWidth || srcEl.naturalWidth || 0;
                const sh = srcEl.videoHeight || srcEl.naturalHeight || 0;
                if (sw <= 0 || sh <= 0) return false;
                ctx2d.save();
                ctx2d.beginPath();
                ctx2d.rect(dx, dy, dw, dh);
                ctx2d.clip();
                if (mirror) {
                    ctx2d.translate(dx + dw, dy);
                    ctx2d.scale(-1, 1);
                    dx = 0; dy = 0;
                }
                const scale = Math.max(dw / sw, dh / sh);
                const rw = sw * scale;
                const rh = sh * scale;
                ctx2d.drawImage(srcEl, dx + (dw - rw) / 2, dy + (dh - rh) / 2, rw, rh);
                ctx2d.restore();
                return true;
            };

            const getActiveMainSource = () => {
                if (videoEl && videoEl.style.display !== 'none' && videoEl.readyState >= 2 && videoEl.videoWidth > 0) return videoEl;
                if (imgEl && imgEl.complete && imgEl.naturalWidth > 0) return imgEl;
                const activeCam = Number(camSwitcherState.active_main_cam || 1);
                const topCamId = (layoutMode === 'split_v' || layoutMode === 'split_h') ? 1 : activeCam;
                const mvImg = document.getElementById(topCamId === 1 ? 'cam1MultiviewImg' : 'cam2MultiviewImg');
                if (mvImg && mvImg.complete && mvImg.naturalWidth > 0) return mvImg;
                return null;
            };
            const getActiveSubSource = () => {
                if (subVideoEl && subVideoEl.style.display !== 'none' && subVideoEl.readyState >= 2 && subVideoEl.videoWidth > 0) return subVideoEl;
                if (subImgEl && subImgEl.complete && subImgEl.naturalWidth > 0) return subImgEl;
                const mv2 = document.getElementById(Number(camSwitcherState.active_main_cam || 1) === 1 ? 'cam2MultiviewImg' : 'cam1MultiviewImg');
                if (mv2 && mv2.complete && mv2.naturalWidth > 0) return mv2;
                return null;
            };

            const mainSrc = getActiveMainSource();
            const subSrc = getActiveSubSource();
            let beautyAppliedToMain = false;
            if (layoutMode === 'split_v' && mainSrc && subSrc) {
                const halfH = Math.floor(targetH / 2);
                drawSourceCover(mainCtx, mainSrc, 0, 0, targetW, halfH, isMirrored);
                drawSourceCover(mainCtx, subSrc, 0, halfH, targetW, targetH - halfH, false);
                mainCtx.fillStyle = '#38bdf8';
                mainCtx.fillRect(0, halfH - 2, targetW, 4);
            } else if (layoutMode === 'split_h' && mainSrc && subSrc) {
                const halfW = Math.floor(targetW / 2);
                drawSourceCover(mainCtx, mainSrc, 0, 0, halfW, targetH, isMirrored);
                drawSourceCover(mainCtx, subSrc, halfW, 0, targetW - halfW, targetH, false);
                mainCtx.fillStyle = '#38bdf8';
                mainCtx.fillRect(halfW - 2, 0, 4, targetH);
            } else {
                const beautyActive = (global.StudioBeautyFilter && typeof global.StudioBeautyFilter.isEffectActive === 'function')
                    ? global.StudioBeautyFilter.isEffectActive(studioBeautyProfile)
                    : Boolean(studioBeautyProfile && studioBeautyProfile.enabled);
                const canUseBeauty = Boolean(
                    mainSrc
                    && beautyActive
                    && !studioBeautyPreviewOriginalHold
                    && studioBeautyPipeline
                    && studioBeautyPipeline.isAvailable()
                );
                if (canUseBeauty) {
                    const filtered = studioBeautyPipeline.processSource(mainSrc, targetW, targetH, studioBeautyProfile, {
                        mirror: isMirrored,
                        sharpenStrength: studioSharpenEnabled ? 0.35 : 0
                    });
                    if (filtered) {
                        mainCtx.drawImage(filtered, 0, 0, targetW, targetH);
                        lastCompositeBeautyRenderTs = Date.now();
                        beautyAppliedToMain = true;
                    }
                }
                if (!beautyAppliedToMain) {
                    mainCtx.save();
                    if (isMirrored) {
                        mainCtx.translate(targetW, 0);
                        mainCtx.scale(-1, 1);
                    }
                    if (mainSrc) mainCtx.drawImage(mainSrc, 0, 0, targetW, targetH);
                    mainCtx.restore();
                    // 이중 보정 방지: 뷰티 필터 OFF인 PC 웹캠 소스일 때만 기존 프리즘 화이트 보정 적용
                    const isPcWebcamSource = Boolean(webcamStream && webcamStream.active && mainSrc === videoEl);
                    if (studioColorProcessor) {
                        if (isPcWebcamSource) {
                            studioColorProcessor.applyToCanvas(mainCtx, targetW, targetH, videoEl);
                            studioColorProcessor.applyPreviewFilter(videoEl);
                        } else if (videoEl && videoEl.style && videoEl.style.filter) {
                            videoEl.style.filter = '';
                        }
                    }
                } else if (videoEl && videoEl.style && videoEl.style.filter) {
                    videoEl.style.filter = '';
                }
                if (layoutMode === 'pip' && subSrc) {
                    const pipW = Math.floor(targetW * 0.30);
                    const pipH = Math.floor(targetH * 0.30);
                    const padX = Math.floor(targetW * 0.035);
                    const padY = Math.floor(targetH * 0.035);
                    const pos = camSwitcherState.pip_position || 'bottom-right';
                    let px = targetW - pipW - padX;
                    let py = targetH - pipH - Math.floor(targetH * 0.14);
                    if (pos === 'top-right') { px = targetW - pipW - padX; py = padY; }
                    else if (pos === 'top-left') { px = padX; py = padY; }
                    else if (pos === 'bottom-left') { px = padX; py = targetH - pipH - Math.floor(targetH * 0.14); }
                    drawSourceCover(mainCtx, subSrc, px, py, pipW, pipH, false);
                    mainCtx.save();
                    mainCtx.strokeStyle = '#38bdf8';
                    mainCtx.lineWidth = 3;
                    mainCtx.strokeRect(px, py, pipW, pipH);
                    mainCtx.restore();
                }
            }

            // 외부 이미지 오버레이
            const showCustomImg = document.getElementById('toggleCustomImage')?.checked;
            const customImgUrl = (document.getElementById('customImageUrlInput')?.value || currentCustomImageUrl || '').trim();
            if (showCustomImg && customImgUrl) {
                if (ytCustomImgSrc !== customImgUrl) {
                    ytCustomImgSrc = customImgUrl;
                    ytCustomImgCache = new Image();
                    ytCustomImgCache.crossOrigin = 'anonymous';
                    ytCustomImgCache.src = customImgUrl;
                }
                if (ytCustomImgCache && ytCustomImgCache.complete && ytCustomImgCache.naturalWidth > 0) {
                    const cPos = document.getElementById('customImagePosSelect')?.value || 'top-right';
                    const cWidth = parseInt(document.getElementById('customImageWidthSlider')?.value || '250', 10) || 250;
                    const cOpacity = (parseInt(document.getElementById('customImageOpacitySlider')?.value || '100', 10) || 100) / 100;
                    ctx.save();
                    ctx.globalAlpha = cOpacity;
                    if (cPos === 'fullscreen') {
                        ctx.drawImage(ytCustomImgCache, 0, 0, targetW, targetH);
                    } else {
                        const cw = cWidth * (targetW / (currentResW || 1080));
                        const ch = (ytCustomImgCache.naturalHeight / ytCustomImgCache.naturalWidth) * cw;
                        let cx = targetW - cw - 28, cy = 28;
                        if (cPos === 'top-left') { cx = 28; cy = 28; }
                        else if (cPos === 'bottom-right') { cx = targetW - cw - 28; cy = targetH - ch - 130; }
                        else if (cPos === 'bottom-left') { cx = 28; cy = targetH - ch - 130; }
                        else if (cPos === 'center') { cx = (targetW - cw) / 2; cy = (targetH - ch) / 2; }
                        ctx.drawImage(ytCustomImgCache, cx, cy, cw, ch);
                    }
                    ctx.restore();
                }
            }

            const drawEllipsisText = (c2d, txt, maxW) => {
                const raw = String(txt || '').trim();
                if (!raw || maxW <= 8) return '';
                if (c2d.measureText(raw).width <= maxW) return raw;
                let lo = 0, hi = raw.length;
                while (lo < hi) {
                    const mid = Math.ceil((lo + hi) / 2);
                    if (c2d.measureText(raw.slice(0, mid) + '…').width <= maxW) lo = mid;
                    else hi = mid - 1;
                }
                return lo > 0 ? (raw.slice(0, lo) + '…') : '…';
            };

            // 상단 자막 배너 (토글 ON일 때만 엄격하게 표시 · 방송급 그라데이션 + LIVE 안내 배지)
            let topUsedY = Math.round((isVert ? 52 : 20) * resScale);
            let activeTickerText = '';
            const showTicker = Boolean(document.getElementById('toggleTicker')?.checked);
            if (showTicker) {
                const tScaleRaw = parseInt(document.getElementById('tickerScaleSlider')?.value || '120', 10) || 120;
                const tScale = Math.max(0.8, Math.min(1.6, tScaleRaw / 100)) * resScale;
                const iframeTickerMsg = iframeDoc ? (iframeDoc.getElementById('tickerMessage')?.innerText || '').trim() : '';
                const studioTickerMsg = (document.getElementById('tickerInput')?.value || '').trim();
                activeTickerText = studioTickerMsg || iframeTickerMsg || '';
                if (activeTickerText) {
                    const tkMarginX = Math.round(8 * resScale);
                    const tkPadX = Math.round(14 * resScale);
                    const tkW = Math.max(200, targetW - tkMarginX * 2);
                    const tkH = Math.round((isVert ? 68 : 60) * tScale);
                    const tkX = tkMarginX;
                    const tkY = Math.round((isVert ? 52 : 20) * resScale);
                    const tkR = Math.round(16 * resScale);

                    ctx.save();
                    ctx.shadowColor = 'rgba(0, 0, 0, 0.48)';
                    ctx.shadowBlur = Math.round(14 * resScale);
                    ctx.shadowOffsetY = Math.round(4 * resScale);
                    const tkGrad = ctx.createLinearGradient(tkX, tkY, tkX + tkW, tkY + tkH);
                    if (isWhiteTheme) {
                        tkGrad.addColorStop(0, 'rgba(255, 255, 255, 0.98)');
                        tkGrad.addColorStop(1, 'rgba(241, 245, 249, 0.96)');
                    } else if (isPinkTheme) {
                        tkGrad.addColorStop(0, 'rgba(45, 10, 32, 0.96)');
                        tkGrad.addColorStop(1, 'rgba(88, 16, 56, 0.94)');
                    } else {
                        tkGrad.addColorStop(0, 'rgba(8, 15, 32, 0.96)');
                        tkGrad.addColorStop(0.55, 'rgba(15, 23, 42, 0.95)');
                        tkGrad.addColorStop(1, 'rgba(8, 47, 73, 0.94)');
                    }
                    const tkBorder = isPinkTheme ? 'rgba(236, 72, 153, 0.78)' : (isWhiteTheme ? 'rgba(14, 165, 233, 0.65)' : 'rgba(56, 189, 248, 0.88)');
                    fillAndStrokeRoundRect(ctx, tkX, tkY, tkW, tkH, tkR, tkGrad, tkBorder, Math.max(2, Math.round(2 * resScale)));
                    ctx.restore();

                    // 좌측 시안-블루 그라데이션 배지 (📢 LIVE 안내)
                    const tkBadgeTxt = '📢 LIVE 안내';
                    const tkBadgeFont = `900 ${Math.round((isVert ? 14 : 13.5) * tScale)}px Pretendard, sans-serif`;
                    ctx.save();
                    ctx.font = tkBadgeFont;
                    const tkBadgeW = Math.round(ctx.measureText(tkBadgeTxt).width + 22 * tScale);
                    const tkBadgeH = Math.round(32 * tScale);
                    const tkBadgeX = tkX + tkPadX;
                    const tkBadgeY = tkY + Math.round((tkH - tkBadgeH) / 2);
                    const tkBadgeGrad = ctx.createLinearGradient(tkBadgeX, tkBadgeY, tkBadgeX + tkBadgeW, tkBadgeY + tkBadgeH);
                    if (isPinkTheme) {
                        tkBadgeGrad.addColorStop(0, '#ec4899');
                        tkBadgeGrad.addColorStop(1, '#db2777');
                    } else {
                        tkBadgeGrad.addColorStop(0, '#06b6d4');
                        tkBadgeGrad.addColorStop(1, '#0284c7');
                    }
                    fillAndStrokeRoundRect(ctx, tkBadgeX, tkBadgeY, tkBadgeW, tkBadgeH, Math.round(10 * tScale), tkBadgeGrad, 'rgba(255,255,255,0.32)', 1);
                    ctx.fillStyle = '#ffffff';
                    ctx.textAlign = 'center';
                    ctx.textBaseline = 'middle';
                    ctx.fillText(tkBadgeTxt, tkBadgeX + tkBadgeW / 2, tkBadgeY + tkBadgeH / 2 + 1);

                    // 우측 안내 문구 (최대 2줄)
                    const msgX = tkBadgeX + tkBadgeW + Math.round(14 * tScale);
                    const msgMaxW = Math.max(80, tkX + tkW - tkPadX - msgX);
                    ctx.textAlign = 'left';
                    ctx.fillStyle = isWhiteTheme ? '#0f172a' : '#f8fafc';
                    ctx.font = `800 ${Math.round((isVert ? 18 : 17) * tScale)}px Pretendard, sans-serif`;
                    const lines = wrapCanvasLines(ctx, activeTickerText, msgMaxW, 2);
                    if (lines.length === 1) {
                        ctx.fillText(lines[0], msgX, tkY + tkH / 2 + 1);
                    } else if (lines.length >= 2) {
                        ctx.fillText(lines[0], msgX, tkY + tkH / 2 - Math.round(11 * tScale));
                        ctx.fillText(lines[1], msgX, tkY + tkH / 2 + Math.round(11 * tScale));
                    }
                    ctx.restore();
                    topUsedY = tkY + tkH + Math.round(10 * resScale);
                }
            }

            // 특가 타이머 배너 (토글 ON && 활성 타이머일 때만 표시 · 방송급 그라데이션 + 타임특가 배지 + 디지털 박스)
            let timerDigestSec = '';
            const showTimer = Boolean(document.getElementById('toggleTimerShow')?.checked);
            const timerObj = ovData && ovData.timer;
            if (showTimer && timerObj && timerObj.active) {
                const endMs = timerObj.end_time ? new Date(timerObj.end_time).getTime() : NaN;
                const isExpiredLong = Number.isFinite(endMs) && (Date.now() - endMs) > 10000;
                if (!isExpiredLong) {
                    const remainingSec = Number.isFinite(endMs) ? Math.max(0, Math.floor((endMs - Date.now()) / 1000)) : 0;
                    timerDigestSec = String(remainingSec);
                    const mm = String(Math.floor(remainingSec / 60)).padStart(2, '0');
                    const ss = String(remainingSec % 60).padStart(2, '0');
                    const tmLabel = String(timerObj.label || '특가 마감까지').trim();
                    const tmDigits = `${mm}:${ss}`;
                    const isUrgent = (remainingSec > 0 && remainingSec <= 60);
                    const tmBorder = isUrgent ? '#fde047' : (remainingSec === 0 ? '#94a3b8' : '#ff4d4f');
                    const tmH = Math.round((isVert ? 56 : 50) * resScale);
                    const tmPadX = Math.round(12 * resScale);
                    const tmMarginX = Math.round(8 * resScale);
                    const tmW = Math.max(200, targetW - tmMarginX * 2);
                    const tmX = tmMarginX;
                    const tmY = topUsedY;

                    ctx.save();
                    ctx.shadowColor = isUrgent ? 'rgba(239, 68, 68, 0.55)' : 'rgba(0, 0, 0, 0.45)';
                    ctx.shadowBlur = Math.round(14 * resScale);
                    ctx.shadowOffsetY = Math.round(4 * resScale);
                    const tmGrad = ctx.createLinearGradient(tmX, tmY, tmX + tmW, tmY + tmH);
                    if (isUrgent) {
                        tmGrad.addColorStop(0, 'rgba(127, 29, 29, 0.96)');
                        tmGrad.addColorStop(1, 'rgba(185, 28, 28, 0.94)');
                    } else {
                        tmGrad.addColorStop(0, 'rgba(15, 23, 42, 0.96)');
                        tmGrad.addColorStop(1, 'rgba(69, 10, 10, 0.94)');
                    }
                    fillAndStrokeRoundRect(ctx, tmX, tmY, tmW, tmH, Math.round(tmH / 2), tmGrad, tmBorder, Math.max(2, Math.round(2.5 * resScale)));
                    ctx.restore();

                    ctx.save();
                    ctx.textBaseline = 'middle';
                    // 좌측 배지 (⚡ 타임특가)
                    const tmBadgeTxt = '⚡ 타임특가';
                    const tmBadgeFont = `900 ${Math.round((isVert ? 15 : 14) * resScale)}px Pretendard, sans-serif`;
                    ctx.font = tmBadgeFont;
                    const tmBadgeW = Math.round(ctx.measureText(tmBadgeTxt).width + 22 * resScale);
                    const tmBadgeH = Math.round(tmH - 14 * resScale);
                    const tmBadgeX = tmX + tmPadX;
                    const tmBadgeY = tmY + Math.round((tmH - tmBadgeH) / 2);
                    const tmBadgeGrad = ctx.createLinearGradient(tmBadgeX, tmBadgeY, tmBadgeX + tmBadgeW, tmBadgeY);
                    tmBadgeGrad.addColorStop(0, '#ff2e2e');
                    tmBadgeGrad.addColorStop(1, '#f97316');
                    fillAndStrokeRoundRect(ctx, tmBadgeX, tmBadgeY, tmBadgeW, tmBadgeH, Math.round(tmBadgeH / 2), tmBadgeGrad, 'rgba(255,255,255,0.28)', 1);
                    ctx.fillStyle = '#ffffff';
                    ctx.textAlign = 'center';
                    ctx.fillText(tmBadgeTxt, tmBadgeX + tmBadgeW / 2, tmBadgeY + tmBadgeH / 2 + 1);

                    // 우측 디지털 카운트다운 박스
                    const tmDigitFont = `900 ${Math.round((isVert ? 24 : 21) * resScale)}px monospace`;
                    ctx.font = tmDigitFont;
                    const digW = Math.round(ctx.measureText(tmDigits).width + 24 * resScale);
                    const digH = Math.round(tmH - 12 * resScale);
                    const digX = tmX + tmW - tmPadX - digW;
                    const digY = tmY + Math.round((tmH - digH) / 2);
                    fillAndStrokeRoundRect(ctx, digX, digY, digW, digH, Math.round(digH / 2), isUrgent ? 'rgba(127, 29, 29, 0.85)' : 'rgba(0, 0, 0, 0.62)', tmBorder, 1.5);
                    ctx.fillStyle = isUrgent ? '#fde047' : '#ff8a80';
                    ctx.fillText(tmDigits, digX + digW / 2, digY + digH / 2 + 1);

                    // 중앙 라벨
                    const lblAreaX = tmBadgeX + tmBadgeW + Math.round(10 * resScale);
                    const lblAreaW = Math.max(40, digX - Math.round(10 * resScale) - lblAreaX);
                    const tmLabelFont = `800 ${Math.round((isVert ? 19 : 17) * resScale)}px Pretendard, sans-serif`;
                    ctx.font = tmLabelFont;
                    ctx.fillStyle = '#f8fafc';
                    ctx.fillText(drawEllipsisText(ctx, tmLabel, lblAreaW), lblAreaX + lblAreaW / 2, tmY + tmH / 2 + 1);
                    ctx.restore();
                    topUsedY = tmY + tmH + Math.round(10 * resScale);
                }
            }

            // 고정 상품 카드 (토글 ON일 때만 엄격하게 표시 · 방송급 와이드 3단 홈쇼핑 디자인)
            const showPinned = Boolean(document.getElementById('togglePinnedShow')?.checked);
            let activePinnedProduct = (ovData && ovData.pinned_product && ovData.pinned_product.name) ? ovData.pinned_product : null;
            if (!activePinnedProduct && showPinned) {
                const selVal = document.getElementById('productSelect')?.value || '';
                if (selVal) {
                    activePinnedProduct = cachedProducts.find((p) => String(p.num) === String(selVal) || String(p.num || p.db_id) === String(selVal)) || null;
                }
            }
            if (showPinned && activePinnedProduct) {
                const pPos = document.getElementById('productPosSelect')?.value || 'top-left';
                const pScaleRaw = parseInt(document.getElementById('productScaleSlider')?.value || '125', 10) || 125;
                const pScale = Math.max(0.8, Math.min(1.5, pScaleRaw / 100)) * resScale;
                const opts = Array.isArray(activePinnedProduct.options) ? activePinnedProduct.options : [];
                const sizeEntries = [];
                const sizeSeen = new Map();
                opts.forEach((o) => {
                    const sz = String(o.size || '').trim();
                    if (!sz || sz === '-') return;
                    const stk = Number(o.stock || 0);
                    sizeSeen.set(sz, (sizeSeen.get(sz) || 0) + stk);
                });
                sizeSeen.forEach((stk, sz) => { if (sizeEntries.length < 6) sizeEntries.push({ sz, stk }); });

                const pad = Math.round(12 * pScale);
                const headerH = Math.round(28 * pScale);
                const headerGap = Math.round(10 * pScale);
                const thumbSize = Math.round((isVert ? 86 : 96) * pScale);
                const bodyH = Math.max(thumbSize, Math.round(86 * pScale));
                const marginX = Math.round(8 * resScale);
                const cardW = Math.max(200, targetW - marginX * 2);
                const cardH = pad + headerH + headerGap + bodyH + pad;
                const cardX = marginX;
                let cardY = pPos.includes('bottom')
                    ? (targetH - cardH - Math.round(28 * resScale))
                    : Math.max(Math.round((isVert ? 52 : 24) * resScale), topUsedY);
                cardY = Math.max(8, Math.min(targetH - cardH - 8, cardY));
                const cardR = Math.round(18 * resScale);

                const pNum = activePinnedProduct.num || activePinnedProduct.db_id || 1;
                const totalStock = Number(activePinnedProduct.total_stock || 0);
                const sellPrice = Number(activePinnedProduct.live_price || activePinnedProduct.price || 0);
                const consPrice = Number(activePinnedProduct.consumer_price || activePinnedProduct.price || 0);

                // 카드 배경 쉘 (대각선 그라데이션 + 드롭 섀도우 + 상단 미세 하이라이트)
                ctx.save();
                ctx.shadowColor = 'rgba(0, 0, 0, 0.52)';
                ctx.shadowBlur = Math.round(16 * resScale);
                ctx.shadowOffsetY = Math.round(6 * resScale);
                const cardGrad = ctx.createLinearGradient(cardX, cardY, cardX + cardW, cardY + cardH);
                if (isWhiteTheme) {
                    cardGrad.addColorStop(0, 'rgba(255, 255, 255, 0.98)');
                    cardGrad.addColorStop(1, 'rgba(241, 245, 249, 0.96)');
                } else if (isPinkTheme) {
                    cardGrad.addColorStop(0, 'rgba(45, 10, 32, 0.96)');
                    cardGrad.addColorStop(0.55, 'rgba(88, 16, 56, 0.94)');
                    cardGrad.addColorStop(1, 'rgba(45, 10, 32, 0.96)');
                } else {
                    cardGrad.addColorStop(0, 'rgba(15, 23, 42, 0.96)');
                    cardGrad.addColorStop(0.5, 'rgba(23, 37, 84, 0.94)');
                    cardGrad.addColorStop(1, 'rgba(15, 23, 42, 0.96)');
                }
                const cardBorder = isPinkTheme ? 'rgba(236, 72, 153, 0.88)' : (isWhiteTheme ? 'rgba(99, 102, 241, 0.65)' : 'rgba(129, 140, 248, 0.85)');
                fillAndStrokeRoundRect(ctx, cardX, cardY, cardW, cardH, cardR, cardGrad, cardBorder, Math.max(2, Math.round(2 * resScale)));
                ctx.restore();

                ctx.save();
                // 상단 1px 유리 하이라이트 라인
                ctx.strokeStyle = isWhiteTheme ? 'rgba(255, 255, 255, 0.9)' : 'rgba(255, 255, 255, 0.22)';
                ctx.lineWidth = 1;
                ctx.beginPath();
                ctx.moveTo(cardX + cardR, cardY + 2);
                ctx.lineTo(cardX + cardW - cardR, cardY + 2);
                ctx.stroke();

                // ── 상단 헤더 바 (좌: 📌 N번 · 현재 방송 상품 / 우: ● 잔여 N개) ──
                const headerY = cardY + pad;
                const badgeTxt = `📌 ${pNum}번 · 현재 방송 상품`;
                const badgeFont = `900 ${Math.round(12.5 * pScale)}px Pretendard, sans-serif`;
                ctx.font = badgeFont;
                const badgeW = Math.round(ctx.measureText(badgeTxt).width + 20 * pScale);
                const badgeGrad = ctx.createLinearGradient(cardX + pad, headerY, cardX + pad + badgeW, headerY + headerH);
                if (isPinkTheme) {
                    badgeGrad.addColorStop(0, '#ec4899');
                    badgeGrad.addColorStop(1, '#db2777');
                } else {
                    badgeGrad.addColorStop(0, '#6366f1');
                    badgeGrad.addColorStop(1, '#4f46e5');
                }
                fillAndStrokeRoundRect(ctx, cardX + pad, headerY, badgeW, headerH, Math.round(8 * pScale), badgeGrad, 'rgba(255,255,255,0.28)', 1);
                ctx.fillStyle = '#ffffff';
                ctx.textAlign = 'left';
                ctx.textBaseline = 'middle';
                ctx.fillText(badgeTxt, cardX + pad + Math.round(10 * pScale), headerY + headerH / 2 + 1);

                // 우측 끝 재고 배지
                const stockLabel = totalStock === 0 ? '⚠️ 전량 품절' : (totalStock <= 5 ? `🔥 품절임박 (${totalStock}개)` : `● 잔여 ${totalStock}개`);
                const stockFont = `900 ${Math.round(12.5 * pScale)}px Pretendard, sans-serif`;
                ctx.font = stockFont;
                const stW = Math.round(ctx.measureText(stockLabel).width + 20 * pScale);
                const stX = cardX + cardW - pad - stW;
                const stBg = totalStock <= 5 ? 'rgba(239, 68, 68, 0.28)' : 'rgba(16, 185, 129, 0.24)';
                const stBorder = totalStock <= 5 ? '#ef4444' : '#10b981';
                const stColor = totalStock <= 5 ? (isWhiteTheme ? '#b91c1c' : '#fecaca') : (isWhiteTheme ? '#047857' : '#6ee7b7');
                fillAndStrokeRoundRect(ctx, stX, headerY, stW, headerH, Math.round(headerH / 2), stBg, stBorder, 1.5);
                ctx.fillStyle = stColor;
                ctx.textAlign = 'center';
                ctx.fillText(stockLabel, stX + stW / 2, headerY + headerH / 2 + 1);
                ctx.textAlign = 'left';

                // 헤더 구분선
                const divY = headerY + headerH + Math.round(headerGap / 2);
                ctx.strokeStyle = isWhiteTheme ? 'rgba(15, 23, 42, 0.12)' : 'rgba(255, 255, 255, 0.14)';
                ctx.lineWidth = 1;
                ctx.beginPath();
                ctx.moveTo(cardX + pad, divY);
                ctx.lineTo(cardX + cardW - pad, divY);
                ctx.stroke();

                // ── 3단 본문 영역 (좌: 썸네일 / 우상: 대형 상품명 / 우하좌: 할인·옵션 / 우하우: 특가 박스) ──
                const bodyTop = headerY + headerH + headerGap;
                const imgX = cardX + pad;
                const imgY = bodyTop + Math.round((bodyH - thumbSize) / 2);
                const imgR = Math.round(12 * pScale);
                const imgUrl = String(activePinnedProduct.image_url || '').trim();
                let drewThumb = false;
                if (imgUrl) {
                    if (ytPinnedImgSrc !== imgUrl) {
                        ytPinnedImgSrc = imgUrl;
                        ytPinnedImgCache = new Image();
                        ytPinnedImgCache.crossOrigin = 'anonymous';
                        ytPinnedImgCache.onload = () => {
                            if (isAnyDirectRtmpActive()) captureAndSendCompositeFrame(true);
                        };
                        ytPinnedImgCache.src = imgUrl;
                    }
                    if (ytPinnedImgCache && ytPinnedImgCache.complete && ytPinnedImgCache.naturalWidth > 0) {
                        ctx.save();
                        drawRoundRectPath(ctx, imgX, imgY, thumbSize, thumbSize, imgR);
                        ctx.clip();
                        const iw = ytPinnedImgCache.naturalWidth;
                        const ih = ytPinnedImgCache.naturalHeight;
                        const isc = Math.max(thumbSize / iw, thumbSize / ih);
                        const rw = iw * isc;
                        const rh = ih * isc;
                        ctx.drawImage(ytPinnedImgCache, imgX + (thumbSize - rw) / 2, imgY + (thumbSize - rh) / 2, rw, rh);
                        ctx.restore();
                        drawRoundRectPath(ctx, imgX, imgY, thumbSize, thumbSize, imgR);
                        ctx.strokeStyle = isPinkTheme ? 'rgba(244, 114, 182, 0.78)' : (isWhiteTheme ? 'rgba(99, 102, 241, 0.55)' : 'rgba(129, 140, 248, 0.72)');
                        ctx.lineWidth = Math.max(1.5, Math.round(2 * resScale));
                        ctx.stroke();
                        drewThumb = true;
                    }
                }
                if (!drewThumb) {
                    fillAndStrokeRoundRect(ctx, imgX, imgY, thumbSize, thumbSize, imgR, isWhiteTheme ? '#f1f5f9' : '#1e293b', 'rgba(148, 163, 184, 0.45)', 1.5);
                    ctx.font = `${Math.round(34 * pScale)}px sans-serif`;
                    ctx.textAlign = 'center';
                    ctx.textBaseline = 'middle';
                    ctx.fillText('🛍️', imgX + thumbSize / 2, imgY + thumbSize / 2);
                    ctx.textAlign = 'left';
                }

                // 우상단 대형 상품명 (가로 전체 폭 활용)
                const tx = imgX + thumbSize + Math.round(14 * pScale);
                const contentRight = cardX + cardW - pad;
                const maxTw = Math.max(120, contentRight - tx);
                const pName = `${pNum}번. ${activePinnedProduct.name || ''}`;
                ctx.textBaseline = 'top';
                ctx.font = `900 ${Math.round((isVert ? 18 : 19.5) * pScale)}px Pretendard, sans-serif`;
                ctx.fillStyle = isWhiteTheme ? '#0f172a' : '#ffffff';
                if (!isWhiteTheme) {
                    ctx.shadowColor = 'rgba(0, 0, 0, 0.72)';
                    ctx.shadowBlur = Math.round(6 * resScale);
                }
                ctx.fillText(drawEllipsisText(ctx, pName, maxTw), tx, bodyTop + Math.round(2 * pScale));
                ctx.shadowBlur = 0;

                // 우하단 우측: 강조 특가 콜아웃 박스 (오른쪽 여백 0% 채움)
                const priceStr = `${sellPrice.toLocaleString()}원`;
                const priceLabelTxt = '⚡ 라이브 특가';
                const priceFont = `900 ${Math.round((isVert ? 22 : 24) * pScale)}px Pretendard, sans-serif`;
                const priceLabelFont = `800 ${Math.round(10.5 * pScale)}px Pretendard, sans-serif`;
                ctx.font = priceFont;
                const priceTextW = ctx.measureText(priceStr).width;
                ctx.font = priceLabelFont;
                const priceLblW = ctx.measureText(priceLabelTxt).width;
                const pricePadX = Math.round(12 * pScale);
                const priceBoxW = Math.min(Math.round(maxTw * 0.56), Math.max(Math.round(122 * pScale), Math.round(Math.max(priceTextW, priceLblW) + pricePadX * 2)));
                const priceBoxH = Math.round(52 * pScale);
                const priceBoxX = contentRight - priceBoxW;
                const priceBoxY = bodyTop + bodyH - priceBoxH;

                const pBoxGrad = ctx.createLinearGradient(priceBoxX, priceBoxY, priceBoxX + priceBoxW, priceBoxY + priceBoxH);
                if (isWhiteTheme) {
                    pBoxGrad.addColorStop(0, '#fff1f2');
                    pBoxGrad.addColorStop(1, '#ffe4e6');
                } else if (isPinkTheme) {
                    pBoxGrad.addColorStop(0, 'rgba(244, 114, 182, 0.28)');
                    pBoxGrad.addColorStop(1, 'rgba(219, 39, 119, 0.14)');
                } else {
                    pBoxGrad.addColorStop(0, 'rgba(250, 204, 21, 0.22)');
                    pBoxGrad.addColorStop(1, 'rgba(234, 179, 8, 0.08)');
                }
                const pBoxBorder = isWhiteTheme ? '#f43f5e' : (isPinkTheme ? 'rgba(244, 114, 182, 0.85)' : 'rgba(250, 204, 21, 0.80)');
                fillAndStrokeRoundRect(ctx, priceBoxX, priceBoxY, priceBoxW, priceBoxH, Math.round(12 * pScale), pBoxGrad, pBoxBorder, 1.5);
                ctx.textAlign = 'right';
                ctx.textBaseline = 'top';
                ctx.font = priceLabelFont;
                ctx.fillStyle = isWhiteTheme ? '#e11d48' : (isPinkTheme ? '#fbcfe8' : '#fde047');
                ctx.fillText(priceLabelTxt, priceBoxX + priceBoxW - pricePadX, priceBoxY + Math.round(7 * pScale));
                ctx.textBaseline = 'bottom';
                ctx.font = priceFont;
                ctx.fillStyle = isWhiteTheme ? '#be123c' : (isPinkTheme ? '#f9a8d4' : '#fbbf24');
                ctx.fillText(drawEllipsisText(ctx, priceStr, priceBoxW - pricePadX * 1.5), priceBoxX + priceBoxW - pricePadX, priceBoxY + priceBoxH - Math.round(6 * pScale));
                ctx.textAlign = 'left';

                // 우하단 좌측: 할인 배지 + 취소선 정가 / 옵션·사이즈 칩
                const leftZoneMaxRight = priceBoxX - Math.round(10 * pScale);
                const metaRowY = bodyTop + Math.round(32 * pScale);
                ctx.textBaseline = 'middle';
                if (consPrice > sellPrice && sellPrice > 0) {
                    const discPct = Math.round(((consPrice - sellPrice) / consPrice) * 100);
                    const discTxt = `${discPct}% OFF`;
                    const discFont = `900 ${Math.round(11.5 * pScale)}px Pretendard, sans-serif`;
                    ctx.font = discFont;
                    const discW = Math.round(ctx.measureText(discTxt).width + 14 * pScale);
                    const discH = Math.round(20 * pScale);
                    const discGrad = ctx.createLinearGradient(tx, metaRowY, tx + discW, metaRowY + discH);
                    discGrad.addColorStop(0, '#ef4444');
                    discGrad.addColorStop(1, '#dc2626');
                    fillAndStrokeRoundRect(ctx, tx, metaRowY, discW, discH, Math.round(6 * pScale), discGrad, null, 0);
                    ctx.fillStyle = '#ffffff';
                    ctx.textAlign = 'center';
                    ctx.fillText(discTxt, tx + discW / 2, metaRowY + discH / 2 + 1);
                    ctx.textAlign = 'left';

                    const consX = tx + discW + Math.round(8 * pScale);
                    const consText = `정가 ${consPrice.toLocaleString()}원`;
                    ctx.font = `700 ${Math.round(12 * pScale)}px Pretendard, sans-serif`;
                    const availConsW = leftZoneMaxRight - consX;
                    if (availConsW > 36) {
                        const consDraw = drawEllipsisText(ctx, consText, availConsW);
                        ctx.fillStyle = isWhiteTheme ? '#64748b' : '#94a3b8';
                        ctx.fillText(consDraw, consX, metaRowY + discH / 2 + 1);
                        const consW = ctx.measureText(consDraw).width;
                        ctx.strokeStyle = isWhiteTheme ? '#64748b' : '#94a3b8';
                        ctx.lineWidth = 1.2;
                        ctx.beginPath();
                        ctx.moveTo(consX, metaRowY + discH / 2 + 1);
                        ctx.lineTo(consX + consW, metaRowY + discH / 2 + 1);
                        ctx.stroke();
                    }
                } else {
                    const promoTxt = '⚡ 방송 한정 특가';
                    ctx.font = `800 ${Math.round(11 * pScale)}px Pretendard, sans-serif`;
                    const promoW = Math.round(ctx.measureText(promoTxt).width + 14 * pScale);
                    if (tx + promoW <= leftZoneMaxRight) {
                        fillAndStrokeRoundRect(ctx, tx, metaRowY, promoW, Math.round(20 * pScale), Math.round(6 * pScale), isWhiteTheme ? '#eef2ff' : 'rgba(99, 102, 241, 0.25)', 'rgba(129, 140, 248, 0.5)', 1);
                        ctx.fillStyle = isWhiteTheme ? '#4338ca' : '#c7d2fe';
                        ctx.fillText(promoTxt, tx + Math.round(7 * pScale), metaRowY + Math.round(10.5 * pScale));
                    }
                }

                // 옵션/사이즈 칩 행
                if (sizeEntries.length > 0) {
                    const chipRowY = bodyTop + bodyH - Math.round(22 * pScale);
                    let sx = tx;
                    const chipH = Math.round(21 * pScale);
                    const optLbl = '옵션';
                    ctx.font = `800 ${Math.round(10.5 * pScale)}px Pretendard, sans-serif`;
                    const optLblW = Math.round(ctx.measureText(optLbl).width + 12 * pScale);
                    if (sx + optLblW <= leftZoneMaxRight) {
                        fillAndStrokeRoundRect(ctx, sx, chipRowY, optLblW, chipH, Math.round(6 * pScale), isWhiteTheme ? '#dbeafe' : 'rgba(59, 130, 246, 0.24)', isWhiteTheme ? '#93c5fd' : 'rgba(96, 165, 250, 0.52)', 1);
                        ctx.fillStyle = isWhiteTheme ? '#1d4ed8' : '#93c5fd';
                        ctx.textAlign = 'center';
                        ctx.fillText(optLbl, sx + optLblW / 2, chipRowY + chipH / 2 + 1);
                        ctx.textAlign = 'left';
                        sx += optLblW + Math.round(5 * pScale);
                    }
                    ctx.font = `800 ${Math.round(10.5 * pScale)}px Pretendard, sans-serif`;
                    sizeEntries.forEach(({ sz, stk }) => {
                        const chipTxt = stk > 0 ? sz : `${sz}(품절)`;
                        const cw = Math.round(ctx.measureText(chipTxt).width + 12 * pScale);
                        if (sx + cw > leftZoneMaxRight) return;
                        fillAndStrokeRoundRect(
                            ctx, sx, chipRowY, cw, chipH, Math.round(6 * pScale),
                            stk > 0 ? (isWhiteTheme ? '#f1f5f9' : 'rgba(255, 255, 255, 0.14)') : 'rgba(239, 68, 68, 0.16)',
                            stk > 0 ? (isWhiteTheme ? '#cbd5e1' : 'rgba(255, 255, 255, 0.30)') : 'rgba(239, 68, 68, 0.45)',
                            1
                        );
                        ctx.fillStyle = stk > 0 ? (isWhiteTheme ? '#0f172a' : '#f8fafc') : '#fca5a5';
                        ctx.textAlign = 'center';
                        ctx.fillText(chipTxt, sx + cw / 2, chipRowY + chipH / 2 + 1);
                        ctx.textAlign = 'left';
                        sx += cw + Math.round(5 * pScale);
                    });
                }
                ctx.restore();
            }

            // 브랜드 로고
            const showLogo = document.getElementById('toggleLogoShow')?.checked;
            const logoText = document.getElementById('logoTextInput')?.value.trim() || '라이브 커머스';
            if (showLogo) {
                const logoPos = document.getElementById('logoPosSelect')?.value || 'top-right';
                const logoWidthVal = parseInt(document.getElementById('logoWidthSlider')?.value || '200', 10) || 200;
                const offX = parseInt(document.getElementById('logoOffsetXSlider')?.value || '35', 10) || 35;
                const offY = parseInt(document.getElementById('logoOffsetYSlider')?.value || '30', 10) || 30;
                const logoOpacity = (parseInt(document.getElementById('logoOpacitySlider')?.value || '100', 10) || 100) / 100;
                ctx.save();
                ctx.globalAlpha = logoOpacity;
                if (currentLogoUrl) {
                    if (ytLogoImgSrc !== currentLogoUrl) {
                        ytLogoImgSrc = currentLogoUrl;
                        ytLogoImgCache = new Image();
                        ytLogoImgCache.crossOrigin = 'anonymous';
                        ytLogoImgCache.src = currentLogoUrl;
                    }
                    if (ytLogoImgCache && ytLogoImgCache.complete && ytLogoImgCache.naturalWidth > 0) {
                        const lw = logoWidthVal;
                        const lh = (ytLogoImgCache.naturalHeight / ytLogoImgCache.naturalWidth) * lw;
                        let lx = targetW - lw - offX, ly = offY;
                        if (logoPos === 'top-left') { lx = offX; ly = offY; }
                        else if (logoPos === 'top-center') { lx = (targetW - lw) / 2; ly = offY; }
                        else if (logoPos === 'bottom-right') { lx = targetW - lw - offX; ly = targetH - lh - (offY + 65); }
                        else if (logoPos === 'bottom-left') { lx = offX; ly = targetH - lh - (offY + 65); }
                        else if (logoPos === 'center') { lx = (targetW - lw) / 2; ly = (targetH - lh) / 2; }
                        ctx.drawImage(ytLogoImgCache, lx, ly, lw, lh);
                    }
                } else if (logoText) {
                    const lw = Math.max(170, logoWidthVal), lh = 46;
                    let lx = targetW - lw - offX, ly = offY;
                    if (logoPos === 'top-left') { lx = offX; ly = offY; }
                    else if (logoPos === 'top-center') { lx = (targetW - lw) / 2; ly = offY; }
                    else if (logoPos === 'bottom-right') { lx = targetW - lw - offX; ly = targetH - lh - (offY + 65); }
                    else if (logoPos === 'bottom-left') { lx = offX; ly = targetH - lh - (offY + 65); }
                    else if (logoPos === 'center') { lx = (targetW - lw) / 2; ly = (targetH - lh) / 2; }
                    fillAndStrokeRoundRect(ctx, lx, ly, lw, lh, 23, 'rgba(15, 23, 42, 0.92)', '#ec4899', 2);
                    ctx.fillStyle = '#ffffff';
                    ctx.font = '900 18px Pretendard, sans-serif';
                    ctx.textAlign = 'center';
                    ctx.textBaseline = 'middle';
                    ctx.fillText(logoText, lx + lw / 2, ly + lh / 2 + 1);
                    ctx.textAlign = 'left';
                    ctx.textBaseline = 'alphabetic';
                }
                ctx.restore();
            }

            if (currentBurninTimecodeState) {
                const nowDt = new Date();
                const tcStr = `⏱️ ${String(nowDt.getHours()).padStart(2, '0')}:${String(nowDt.getMinutes()).padStart(2, '0')}:${String(nowDt.getSeconds()).padStart(2, '0')}.${String(nowDt.getMilliseconds()).padStart(3, '0')}`;
                const tcW = 260, tcH = 40;
                const tcX = Math.max(16, targetW - tcW - 20);
                const tcY = Math.max(16, targetH - tcH - 20);
                ctx.save();
                fillAndStrokeRoundRect(ctx, tcX, tcY, tcW, tcH, 10, 'rgba(10, 15, 30, 0.90)', '#38bdf8', 2);
                ctx.fillStyle = '#fde047';
                ctx.font = '800 20px monospace';
                ctx.textBaseline = 'middle';
                ctx.fillText(tcStr, tcX + 14, tcY + tcH / 2 + 1);
                ctx.restore();
            }

            // 텍스트/오버레이가 깨지지 않도록 카메라 합성 레이어에만 초경량 WebGL 샤프닝 적용 (뷰티 필터 활성 시 Pass 2 내장 Unsharp 사용으로 중복 방지)
            if (!beautyAppliedToMain && studioSharpenEnabled && studioSharpener && studioSharpener.isAvailable()) {
                studioSharpener.applyToCanvas(ytCompositeCanvas, mainCtx);
            }
            mainCtx.drawImage(ytOverlayOnlyCanvas, 0, 0);

            const hasLocalBrowserVideo = Boolean(
                (webcamStream && webcamStream.active)
                || (screenStream && screenStream.active)
                || (videoEl && videoEl.style.display !== 'none' && videoEl.readyState >= 2 && videoEl.videoWidth > 0)
            );

            const pPosDigest = document.getElementById('productPosSelect')?.value || 'top-left';
            const pScaleDigest = document.getElementById('productScaleSlider')?.value || '125';
            const overlayDigest = JSON.stringify([
                targetW, targetH, theme,
                Boolean(showCustomImg), customImgUrl,
                showTicker, activeTickerText,
                showTimer, timerDigestSec,
                showPinned,
                activePinnedProduct ? (activePinnedProduct.num || activePinnedProduct.db_id || '') : '',
                activePinnedProduct ? (activePinnedProduct.name || '') : '',
                activePinnedProduct ? (activePinnedProduct.live_price || activePinnedProduct.price || 0) : 0,
                activePinnedProduct ? (activePinnedProduct.total_stock || 0) : 0,
                Boolean(ytPinnedImgCache && ytPinnedImgCache.complete && ytPinnedImgCache.naturalWidth > 0),
                pPosDigest, pScaleDigest,
                Boolean(showLogo), logoText,
                Boolean(currentBurninTimecodeState),
                currentStudioOverlayRev
            ]);
            const nowMs = Date.now();
            const overlayChanged = (overlayDigest !== ytLastUploadedOverlayDigest);
            const isOverlayOwnerOrUnassigned = (!ytLastOverlayOwnerClientId || ytLastOverlayOwnerClientId === STUDIO_OVERLAY_CLIENT_ID);
            const needKeepalive = (!overlayChanged && isOverlayOwnerOrUnassigned && (nowMs - ytLastOverlaySyncTs >= 8000));
            const shouldUploadOverlay = forceOverlayUpload || ytPendingOverlayResync || overlayChanged || needKeepalive;
            const sendForceHeader = Boolean(forceOverlayUpload || overlayChanged);
            if (shouldUploadOverlay && !ytUploadingOverlay) {
                ytPendingOverlayResync = false;
                ytUploadingOverlay = true;
                ytLastOverlaySyncTs = nowMs;
                const uploadDigestSnapshot = overlayDigest;
                ytOverlayOnlyCanvas.toBlob((ovBlob) => {
                    if (!ovBlob) {
                        ytUploadingOverlay = false;
                        if (ytPendingOverlayResync) {
                            ytPendingOverlayResync = false;
                            setTimeout(() => captureAndSendCompositeFrame(true), 30);
                        }
                        return;
                    }
                    fetch('/api/youtube/rtmp/overlay', {
                        method: 'POST',
                        headers: getOverlaySyncHeaders({ 'Content-Type': 'image/png' }, sendForceHeader),
                        body: ovBlob
                    }).then(async (r) => {
                        if (!r || !r.ok) return;
                        const respJson = await r.json().catch(() => null);
                        if (!respJson) return;
                        if (respJson.owner_client_id !== undefined) {
                            ytLastOverlayOwnerClientId = String(respJson.owner_client_id || '');
                        }
                        if (respJson.overlay_rev !== undefined && Number(respJson.overlay_rev) > currentStudioOverlayRev) {
                            currentStudioOverlayRev = Number(respJson.overlay_rev);
                        }
                        if (respJson.status === 'ok') {
                            ytLastUploadedOverlayDigest = uploadDigestSnapshot;
                        }
                    }).catch(() => {}).finally(() => {
                        ytUploadingOverlay = false;
                        if (ytPendingOverlayResync) {
                            ytPendingOverlayResync = false;
                            setTimeout(() => captureAndSendCompositeFrame(true), 30);
                        }
                    });
                }, 'image/png');
            } else if ((forceOverlayUpload || overlayChanged) && ytUploadingOverlay) {
                ytPendingOverlayResync = true;
            }

            const passthroughRunning = Boolean(browserH264Publisher && browserH264Publisher.isRunning());
            if (passthroughRunning) {
                browserH264Publisher.recordCompositeFrame();
            } else if (hasLocalBrowserVideo && ytRtmpInFlight < MAX_RTMP_IN_FLIGHT) {
                const blob = await new Promise((resolve) => ytCompositeCanvas.toBlob(resolve, 'image/jpeg', 0.88));
                if (blob) {
                    const seq = ++ytRtmpFrameSeq;
                    ytRtmpInFlight++;
                    const controller = (typeof AbortController !== 'undefined') ? new AbortController() : null;
                    const tId = controller ? setTimeout(() => controller.abort(), 1500) : null;
                    fetch(`/api/youtube/rtmp/frame?seq=${seq}`, {
                        method: 'POST',
                        headers: { 'Content-Type': 'image/jpeg' },
                        body: blob,
                        signal: controller ? controller.signal : undefined
                    }).then((r) => {
                        if (r && r.ok) _recordStudioBrowserUpload(blob.size || 0);
                    }).catch(() => {}).finally(() => {
                        if (tId) clearTimeout(tId);
                        ytRtmpInFlight = Math.max(0, ytRtmpInFlight - 1);
                    });
                }
            }
        } catch (e) {
        } finally {
            ytUploadingFrame = false;
            if (ytPendingOverlayResync && !ytUploadingOverlay) {
                setTimeout(() => captureAndSendCompositeFrame(true), 30);
            }
        }
    }

    async function runYouTubeCompositeCanvasLoop(userTriggered = false) {
        if (isSubWindowRole() && !userTriggered) return;
        if (ytCompositeLoopRunning) return;
        ytCompositeLoopRunning = true;
        while (isYouTubeRtmpActive || isTikTokRtmpActive || isInstagramRtmpActive) {
            const t0 = Date.now();
            await captureAndSendCompositeFrame();
            const videoEl = document.getElementById('monitorVideo');
            const hasLocalBrowserVideo = Boolean(
                (webcamStream && webcamStream.active)
                || (screenStream && screenStream.active)
                || (videoEl && videoEl.style.display !== 'none' && videoEl.readyState >= 2 && videoEl.videoWidth > 0)
            );
            const elapsed = Date.now() - t0;
            const targetSleep = hasLocalBrowserVideo ? Math.max(8, 33 - elapsed) : Math.max(150, 450 - elapsed);
            await ytWorkerSleep(targetSleep);
        }
        ytCompositeLoopRunning = false;
    }

    let ytConfigInitialized = false;
    let ttConfigInitialized = false;
    let igConfigInitialized = false;
    const ytTelemetryState = {
        active: false,
        currentFps: 0.0,
        targetFps: 30,
        framesSent: 0,
        elapsedSeconds: 0,
        audioActive: false,
        audioSource: 'none',
        targetLevelPct: 0.0,
        targetPeakPct: 0.0,
        displayLevelPct: 0.0,
        displayPeakPct: 0.0,
        localPcLevelPct: 0.0,
        localPcPeakPct: 0.0,
        localPcDb: -60.0,
        lastLocalPcTs: 0,
        audioDb: -60.0,
        audioBars: [0, 0, 0, 0, 0, 0, 0, 0]
    };

    function initStudioTelemetryMeters() {
        const mainTrack = document.getElementById('ytTelVuTrack');
        if (mainTrack && mainTrack.children.length === 0) {
            for (let i = 0; i < 24; i++) {
                const seg = document.createElement('span');
                seg.className = 'yt-vu-seg';
                mainTrack.appendChild(seg);
            }
        }
        const cardTrack = document.getElementById('ytCardVuTrack');
        if (cardTrack && cardTrack.children.length === 0) {
            for (let i = 0; i < 18; i++) {
                const seg = document.createElement('span');
                seg.className = 'yt-vu-seg';
                cardTrack.appendChild(seg);
            }
        }
        requestAnimationFrame(animateStudioTelemetryLoop);
    }

    function updateVuTrackDom(trackEl, levelPct, peakPct) {
        if (!trackEl) return;
        const segs = trackEl.children;
        const total = segs.length;
        if (!total) return;
        const activeCount = Math.round((Math.max(0, Math.min(100, levelPct)) / 100) * total);
        const peakIdx = peakPct >= 3 ? Math.min(total - 1, Math.max(0, Math.round((peakPct / 100) * total) - 1)) : -1;
        const greenLimit = Math.floor(total * 0.66);
        const yellowLimit = Math.floor(total * 0.86);
        for (let i = 0; i < total; i++) {
            const seg = segs[i];
            let cls = 'yt-vu-seg';
            if (i < activeCount) {
                if (i >= yellowLimit) cls += ' on-red';
                else if (i >= greenLimit) cls += ' on-yellow';
                else cls += ' on-green';
            } else if (i === peakIdx && peakIdx >= activeCount) {
                cls += ' peak-hold';
            }
            if (seg.className !== cls) seg.className = cls;
        }
    }

    let lastTelemetryPaintMs = 0;
    let lastTelemetryWasIdle = false;
    function animateStudioTelemetryLoop() {
        const nowMs = performance.now();
        if (document.visibilityState === 'hidden' || (nowMs - lastTelemetryPaintMs) < 65) {
            requestAnimationFrame(animateStudioTelemetryLoop);
            return;
        }
        const pcFresh = studioPcMicActive && (nowMs - ytTelemetryState.lastLocalPcTs < 280);
        const effTargetLvl = pcFresh ? Math.max(ytTelemetryState.targetLevelPct, ytTelemetryState.localPcLevelPct) : ytTelemetryState.targetLevelPct;
        const effTargetPeak = pcFresh ? Math.max(ytTelemetryState.targetPeakPct, ytTelemetryState.localPcPeakPct) : ytTelemetryState.targetPeakPct;

        if (effTargetLvl > ytTelemetryState.displayLevelPct) ytTelemetryState.displayLevelPct += (effTargetLvl - ytTelemetryState.displayLevelPct) * 0.42;
        else ytTelemetryState.displayLevelPct += (effTargetLvl - ytTelemetryState.displayLevelPct) * 0.14;
        if (ytTelemetryState.displayLevelPct < 0.4) ytTelemetryState.displayLevelPct = 0;

        if (effTargetPeak >= ytTelemetryState.displayPeakPct) ytTelemetryState.displayPeakPct = effTargetPeak;
        else ytTelemetryState.displayPeakPct = Math.max(ytTelemetryState.displayLevelPct, ytTelemetryState.displayPeakPct - 0.55);
        if (ytTelemetryState.displayPeakPct < 0.5) ytTelemetryState.displayPeakPct = 0;

        const dispLvl = ytTelemetryState.displayLevelPct;
        const dispPeak = ytTelemetryState.displayPeakPct;
        const isIdleNow = (dispLvl === 0 && dispPeak === 0 && effTargetLvl === 0 && effTargetPeak === 0);
        if (isIdleNow && lastTelemetryWasIdle) {
            lastTelemetryPaintMs = nowMs;
            requestAnimationFrame(animateStudioTelemetryLoop);
            return;
        }
        lastTelemetryPaintMs = nowMs;
        lastTelemetryWasIdle = isIdleNow;
        updateVuTrackDom(document.getElementById('ytTelVuTrack'), dispLvl, dispPeak);
        updateVuTrackDom(document.getElementById('ytCardVuTrack'), dispLvl, dispPeak);

        const eqWrap = document.getElementById('ytTelEqBars');
        if (eqWrap) {
            const bars = eqWrap.children;
            const phase = nowMs * 0.015;
            for (let i = 0; i < bars.length; i++) {
                let hPct = 18;
                if (dispLvl > 1.0) {
                    const wave = Math.sin(phase + i * 1.35) * 0.28 + 0.78;
                    hPct = Math.max(18, Math.min(100, Math.round(dispLvl * wave)));
                }
                const nextH = hPct + '%';
                const nextBg = hPct >= 85 ? '#ef4444' : (hPct >= 66 ? '#f59e0b' : '#10b981');
                if (bars[i].style.height !== nextH) bars[i].style.height = nextH;
                if (bars[i].style.backgroundColor !== nextBg) bars[i].style.backgroundColor = nextBg;
            }
        }

        const effDb = dispLvl <= 0.5 ? -60.0 : Math.max(-60.0, Math.min(0.0, -55.0 + (dispLvl / 100.0) * 55.0));
        const dbStr = `${effDb.toFixed(1)} dB (${Math.round(dispLvl)}%)`;
        const dbColor = dispLvl >= 85 ? '#dc2626' : (dispLvl >= 65 ? '#d97706' : (dispLvl > 1 ? '#059669' : '#64748b'));
        const telDbEl = document.getElementById('ytTelDbValue');
        if (telDbEl) {
            if (telDbEl.innerText !== dbStr) telDbEl.innerText = dbStr;
            if (telDbEl.style.color !== dbColor) telDbEl.style.color = dbColor;
        }
        const cardDbEl = document.getElementById('ytCardDbText');
        if (cardDbEl) {
            if (cardDbEl.innerText !== dbStr) cardDbEl.innerText = dbStr;
            if (cardDbEl.style.color !== dbColor) cardDbEl.style.color = dbColor;
        }

        requestAnimationFrame(animateStudioTelemetryLoop);
    }

    let ytStatusSyncInFlight = false;
    async function syncYouTubeDirectStatus() {
        if (ytStatusSyncInFlight) return;
        ytStatusSyncInFlight = true;
        try {
            const { ok, data } = await safeFetchJson('/api/youtube/status', { timeoutMs: 5000 });
            if (!ok) return;
            const chat = data.chat || {};
            const rtmp = data.rtmp || {};
            const ttChat = data.tiktok_chat || {};
            const ttRtmp = data.tiktok_rtmp || {};
            const igChat = data.instagram_chat || {};
            const igRtmp = data.instagram_rtmp || {};
            const anyRtmpActive = !!(rtmp.active || ttRtmp.active || igRtmp.active);
            if (global.UnifiedBroadcast && typeof global.UnifiedBroadcast.ensureYoutubeTargetIfActive === 'function') {
                global.UnifiedBroadcast.ensureYoutubeTargetIfActive(Boolean(rtmp.active || chat.active));
            }
            const primaryRtmp = rtmp.active ? rtmp : (ttRtmp.active ? ttRtmp : (igRtmp.active ? igRtmp : rtmp));

            ytTelemetryState.active = anyRtmpActive;
            ytTelemetryState.currentFps = Number(primaryRtmp.current_fps !== undefined ? primaryRtmp.current_fps : (anyRtmpActive ? primaryRtmp.fps : 0)) || 0;
            ytTelemetryState.targetFps = Number(primaryRtmp.fps || 30);
            ytTelemetryState.framesSent = Number(primaryRtmp.frames_sent || 0);
            ytTelemetryState.elapsedSeconds = Number(primaryRtmp.elapsed_seconds || 0);
            ytTelemetryState.audioActive = !!(primaryRtmp.audio_active || rtmp.audio_active || studioPcMicActive);
            ytTelemetryState.audioSource = studioPcMicActive
                ? (primaryRtmp.audio_source === 'mobile' || primaryRtmp.audio_source === 'both' ? 'both' : 'pc')
                : (primaryRtmp.audio_source || rtmp.audio_source || 'none');
            ytTelemetryState.targetLevelPct = Number(primaryRtmp.audio_level_pct || rtmp.audio_level_pct || 0);
            ytTelemetryState.targetPeakPct = Number(primaryRtmp.audio_peak_pct || rtmp.audio_peak_pct || 0);
            ytTelemetryState.audioDb = Number(primaryRtmp.audio_db !== undefined ? primaryRtmp.audio_db : -60.0);
            if (Array.isArray(primaryRtmp.audio_bars)) ytTelemetryState.audioBars = primaryRtmp.audio_bars;

            const fpsStr = `${ytTelemetryState.currentFps.toFixed(1)} FPS`;
            const framesFormatted = ytTelemetryState.framesSent.toLocaleString();

            const updateTelPill = (pillId, dotId, txtId, active, liveTxt, idleTxt, dotCol) => {
                const pill = document.getElementById(pillId);
                const dot = document.getElementById(dotId);
                const txt = document.getElementById(txtId);
                if (pill) pill.classList.toggle('live', !!active);
                if (dot) dot.style.background = active ? dotCol : '#94a3b8';
                if (txt) txt.innerText = active ? liveTxt : idleTxt;
            };
            updateTelPill('ytTelStatePill', 'ytTelStateDot', 'ytTelStateText', rtmp.active, '🔴 유튜브 송출 중', '유튜브 대기', '#ef4444');
            updateTelPill('ttTelStatePill', 'ttTelStateDot', 'ttTelStateText', ttRtmp.active, '🎵 틱톡 송출 중', '틱톡 대기', '#0284c7');
            updateTelPill('igTelStatePill', 'igTelStateDot', 'igTelStateText', igRtmp.active, '📸 인스타 송출 중', '인스타 대기', '#ec4899');

            const fpsValEl = document.getElementById('ytTelFpsValue');
            const framesValEl = document.getElementById('ytTelFramesValue');
            const elapsedWrap = document.getElementById('ytTelElapsedWrap');
            const elapsedValEl = document.getElementById('ytTelElapsedValue');
            const cardFrameBadge = document.getElementById('ytCardFrameBadge');

            if (anyRtmpActive) {
                if (fpsValEl) {
                    fpsValEl.innerText = fpsStr;
                    fpsValEl.style.color = ytTelemetryState.currentFps >= 24 ? '#059669' : '#d97706';
                }
                if (elapsedWrap) elapsedWrap.style.display = 'inline-flex';
                const mm = String(Math.floor(ytTelemetryState.elapsedSeconds / 60)).padStart(2, '0');
                const ss = String(ytTelemetryState.elapsedSeconds % 60).padStart(2, '0');
                if (elapsedValEl) elapsedValEl.innerText = `${mm}:${ss}`;
            } else {
                if (fpsValEl) { fpsValEl.innerText = '0.0 FPS'; fpsValEl.style.color = '#64748b'; }
                if (elapsedWrap) elapsedWrap.style.display = 'none';
            }
            if (framesValEl) framesValEl.innerText = `${framesFormatted} 프레임`;
            if (cardFrameBadge) {
                cardFrameBadge.innerText = `🎞️ ${fpsStr} · ${framesFormatted} 프레임`;
                cardFrameBadge.style.color = anyRtmpActive ? '#059669' : '#475569';
            }

            const micBadgeEl = document.getElementById('ytTelMicSourceBadge');
            if (micBadgeEl) {
                if (ytTelemetryState.audioSource === 'both') {
                    micBadgeEl.innerText = '📱+🎙️ 듀얼 마이크';
                    micBadgeEl.style.color = '#047857';
                } else if (ytTelemetryState.audioSource === 'pc') {
                    micBadgeEl.innerText = '🎙️ PC 마이크';
                    micBadgeEl.style.color = '#047857';
                } else if (ytTelemetryState.audioSource === 'mobile' || rtmp.audio_active) {
                    micBadgeEl.innerText = '📱 폰 마이크';
                    micBadgeEl.style.color = '#047857';
                } else {
                    micBadgeEl.innerText = '🔇 마이크 대기';
                    micBadgeEl.style.color = '#64748b';
                }
            }

            const telPayload = {
                type: 'YT_TELEMETRY_UPDATE',
                rtmp: {
                    active: ytTelemetryState.active,
                    current_fps: ytTelemetryState.currentFps,
                    fps: ytTelemetryState.targetFps,
                    frames_sent: ytTelemetryState.framesSent,
                    elapsed_seconds: ytTelemetryState.elapsedSeconds,
                    audio_active: ytTelemetryState.audioActive,
                    audio_source: ytTelemetryState.audioSource,
                    audio_level_pct: Math.max(ytTelemetryState.targetLevelPct, studioPcMicActive ? ytTelemetryState.localPcLevelPct : 0),
                    audio_peak_pct: Math.max(ytTelemetryState.targetPeakPct, studioPcMicActive ? ytTelemetryState.localPcPeakPct : 0),
                    audio_db: ytTelemetryState.audioDb,
                    audio_bars: ytTelemetryState.audioBars
                }
            };
            syncChannel.postMessage(telPayload);
            const ovIframe = document.getElementById('overlayIframe');
            if (ovIframe && ovIframe.contentWindow) {
                try { ovIframe.contentWindow.postMessage(telPayload, '*'); } catch (e) {}
            }

            if (!ytConfigInitialized) {
                ytConfigInitialized = true;
                const chInp = document.getElementById('ytChannelInput');
                const rtmpInp = document.getElementById('ytRtmpUrlInput');
                const keyInp = document.getElementById('ytStreamKeyInput');
                const vBitInp = document.getElementById('ytVideoBitrateInput');
                const aBitInp = document.getElementById('ytAudioBitrateInput');
                const kfInp = document.getElementById('ytKeyframeIntervalInput');
                if (chInp && !chInp.value && chat.channel_input) chInp.value = chat.channel_input;
                if (rtmpInp && rtmp.rtmp_url) rtmpInp.value = rtmp.rtmp_url;
                if (keyInp && !keyInp.value && rtmp.stream_key) keyInp.value = rtmp.stream_key;
                if (vBitInp && rtmp.video_bitrate_kbps) vBitInp.value = rtmp.video_bitrate_kbps;
                if (aBitInp && rtmp.audio_bitrate_kbps) aBitInp.value = String(rtmp.audio_bitrate_kbps);
                if (kfInp && rtmp.keyframe_interval_sec) kfInp.value = String(rtmp.keyframe_interval_sec);
                if (rtmp.audio_gain_pct) onYouTubeAudioGainInput(rtmp.audio_gain_pct);
            }
            if (!ttConfigInitialized) {
                ttConfigInitialized = true;
                const ttChInp = document.getElementById('ttChannelInput');
                const ttRtmpInp = document.getElementById('ttRtmpUrlInput');
                const ttKeyInp = document.getElementById('ttStreamKeyInput');
                const ttVBitInp = document.getElementById('ttVideoBitrateInput');
                const ttKfInp = document.getElementById('ttKeyframeIntervalInput');
                if (ttChInp && !ttChInp.value && ttChat.channel_input) ttChInp.value = ttChat.channel_input;
                if (ttRtmpInp && !ttRtmpInp.value && ttRtmp.rtmp_url) ttRtmpInp.value = ttRtmp.rtmp_url;
                if (ttKeyInp && !ttKeyInp.value && ttRtmp.stream_key) ttKeyInp.value = ttRtmp.stream_key;
                if (ttVBitInp && ttRtmp.video_bitrate_kbps) ttVBitInp.value = ttRtmp.video_bitrate_kbps;
                if (ttKfInp && ttRtmp.keyframe_interval_sec) ttKfInp.value = String(ttRtmp.keyframe_interval_sec);
            }
            if (!igConfigInitialized) {
                igConfigInitialized = true;
                const igChInp = document.getElementById('igChannelInput');
                const igRtmpInp = document.getElementById('igRtmpUrlInput');
                const igKeyInp = document.getElementById('igStreamKeyInput');
                const igVBitInp = document.getElementById('igVideoBitrateInput');
                const igKfInp = document.getElementById('igKeyframeIntervalInput');
                if (igChInp && !igChInp.value && igChat.channel_input) igChInp.value = igChat.channel_input;
                if (igRtmpInp && igRtmp.rtmp_url) igRtmpInp.value = igRtmp.rtmp_url;
                if (igKeyInp && !igKeyInp.value && igRtmp.stream_key) igKeyInp.value = igRtmp.stream_key;
                if (igVBitInp && igRtmp.video_bitrate_kbps) igVBitInp.value = igRtmp.video_bitrate_kbps;
                if (igKfInp && igRtmp.keyframe_interval_sec) igKfInp.value = String(igRtmp.keyframe_interval_sec);
            }

            const bufHealthEl = document.getElementById('ytAudioBufferHealthText');
            if (bufHealthEl) {
                const bufMs = Math.round(Number(rtmp.audio_buffer_ms || 0));
                const gPct = Number(rtmp.audio_gain_pct || 240);
                bufHealthEl.innerText = (rtmp.audio_active || studioPcMicActive)
                    ? `✅ 48kHz 원음 유지 버퍼(${bufMs}ms) · 음량 보정 ${gPct}%`
                    : '선명한 한국어 발음 보정 필터 적용 중';
            }

            const updateChatUi = (cObj, btnConnId, btnDiscId, stId, cntId, idleMsg) => {
                const btnConn = document.getElementById(btnConnId);
                const btnDisc = document.getElementById(btnDiscId);
                const stEl = document.getElementById(stId);
                const cntEl = document.getElementById(cntId);
                if (cObj.active) {
                    if (btnConn) btnConn.innerText = '🔄 재연결';
                    if (btnDisc) btnDisc.style.display = 'inline-flex';
                    if (stEl) { stEl.innerText = cObj.status_text || '🟢 실시간 채팅 수신 중'; stEl.style.color = '#059669'; }
                    if (cntEl) { cntEl.style.display = 'inline'; cntEl.innerText = `수신 ${cObj.collected_count || 0}건`; }
                } else {
                    if (btnConn) btnConn.innerText = '💬 채팅 연결';
                    if (btnDisc) btnDisc.style.display = 'none';
                    if (stEl) { stEl.innerText = cObj.last_error ? `⚠️ ${cObj.last_error}` : idleMsg; stEl.style.color = '#64748b'; }
                    if (cntEl) cntEl.style.display = 'none';
                }
            };
            updateChatUi(chat, 'btnYtChatConnect', 'btnYtChatDisconnect', 'ytChatStatusText', 'ytChatCountBadge', '채널 주소를 입력하면 실시간 채팅이 자동 연동됩니다.');
            updateChatUi(ttChat, 'btnTtChatConnect', 'btnTtChatDisconnect', 'ttChatStatusText', 'ttChatCountBadge', '틱톡 아이디를 입력하면 실시간 채팅·시청자가 연동됩니다.');
            updateChatUi(igChat, 'btnIgChatConnect', 'btnIgChatDisconnect', 'igChatStatusText', 'igChatCountBadge', '인스타그램 아이디를 입력하면 실시간 채팅·시청자가 연동됩니다.');

            const audioStatusEl = document.getElementById('ytAudioInputStatusText');
            if (audioStatusEl) {
                if (studioPcMicActive) {
                    audioStatusEl.innerText = '🟢 음성 송출 중: PC 마이크 + 스마트폰 마이크';
                    audioStatusEl.style.color = '#047857';
                } else if (rtmp.audio_active) {
                    audioStatusEl.innerText = '🟢 음성 송출 중: 스마트폰 카메라 마이크 수신 중';
                    audioStatusEl.style.color = '#047857';
                } else {
                    audioStatusEl.innerText = '🎤 음성 송출: 스마트폰 마이크 자동 연동 대기';
                    audioStatusEl.style.color = '#0369a1';
                }
            }

            const stage5Yt = (data.video_diagnostics && data.video_diagnostics.stage5_youtube_server) || {};
            const ytLiveVid = (chat && chat.video_id) || stage5Yt.video_id || '';
            const isYtActuallyOnAir = Boolean(rtmp.is_verified_live || ytLiveVid || stage5Yt.is_live);
            const isTtVerifiedLive = Boolean(ttRtmp.active && ttRtmp.is_verified_live);
            const isIgVerifiedLive = Boolean(igRtmp.active && igRtmp.is_verified_live);

            const wasAnyRtmpActive = Boolean(isYouTubeRtmpActive || isTikTokRtmpActive || isInstagramRtmpActive);
            if (data.overlay_owner_client_id !== undefined) {
                ytLastOverlayOwnerClientId = String(data.overlay_owner_client_id || '');
            }
            if (data.overlay_rev !== undefined) {
                const srvRev = Number(data.overlay_rev) || 0;
                if (srvRev > currentStudioOverlayRev) {
                    currentStudioOverlayRev = srvRev;
                    const vis = data.overlay_visibility;
                    if (vis && typeof vis === 'object') {
                        const showPin = !!vis.show_pinned;
                        ['togglePinnedShow', 'togglePinnedQuick', 'togglePinnedBottomQuick', 'toggleProductQuick', 'toggleProduct'].forEach((id) => {
                            const el = document.getElementById(id);
                            if (el) el.checked = showPin;
                        });
                        updatePinnedVisStatusUI(showPin);
                        const showTk = !!vis.show_ticker;
                        ['toggleTicker', 'toggleTickerQuick', 'toggleTickerStyle'].forEach((id) => {
                            const el = document.getElementById(id);
                            if (el) el.checked = showTk;
                        });
                        updateTickerStatusBadgeUI(showTk);
                        const showTm = !!vis.show_timer;
                        ['toggleTimerShow', 'toggleTimerQuick', 'toggleTimerBottomQuick'].forEach((id) => {
                            const el = document.getElementById(id);
                            if (el) el.checked = showTm;
                        });
                        if (vis.ticker_message) {
                            const tInp = document.getElementById('tickerInput');
                            if (tInp && document.activeElement !== tInp) tInp.value = String(vis.ticker_message);
                        }
                    }
                    ytLastUploadedOverlayDigest = '';
                }
            }
            isYouTubeRtmpActive = !!rtmp.active;
            isTikTokRtmpActive = !!ttRtmp.active;
            isInstagramRtmpActive = !!igRtmp.active;
            if (anyRtmpActive) runYouTubeCompositeCanvasLoop(!wasAnyRtmpActive);

            const rtmpBadge = document.getElementById('ytRtmpStatusBadge');
            const ttRtmpBadge = document.getElementById('ttRtmpStatusBadge');
            const igRtmpBadge = document.getElementById('igRtmpStatusBadge');
            if (rtmpBadge) rtmpBadge.innerText = rtmp.active ? (isYtActuallyOnAir ? '유튜브 송출중' : '유튜브 대기중') : (rtmp.last_error ? '유튜브 오류' : '유튜브 대기');
            if (ttRtmpBadge) ttRtmpBadge.innerText = ttRtmp.active ? (isTtVerifiedLive ? '틱톡 송출중' : '틱톡 대기중') : (ttRtmp.last_error ? '틱톡 오류' : '틱톡 대기');
            if (igRtmpBadge) igRtmpBadge.innerText = igRtmp.active ? (isIgVerifiedLive ? '인스타 송출중' : '인스타 대기중') : (igRtmp.last_error ? '인스타 오류' : '인스타 대기');

            const toggleDisplay = (id, show, disp = 'inline-flex') => {
                const el = document.getElementById(id);
                if (el) el.style.display = show ? disp : 'none';
            };
            toggleDisplay('btnStartYtRtmp', !rtmp.active);
            toggleDisplay('btnApplyYtBitrate', !!rtmp.active);
            toggleDisplay('btnStopYtRtmp', !!rtmp.active);
            toggleDisplay('btnStartTtRtmp', !ttRtmp.active);
            toggleDisplay('btnStopTtRtmp', !!ttRtmp.active);
            toggleDisplay('btnStartIgRtmp', !igRtmp.active);
            toggleDisplay('btnStopIgRtmp', !!igRtmp.active);
            toggleDisplay('ytOnAirNoticeBox', !!rtmp.active, 'flex');

            const mainStatusPill = document.getElementById('mainBroadcastStatusPill');
            const activeStatusBox = document.getElementById('simulcastLiveActiveStatusBox');
            const activeStatusText = document.getElementById('simulcastLiveActiveStatusText');
            const hdrLiveBox = document.getElementById('headerLiveIndicatorBox');
            const hdrLiveDot = document.getElementById('headerLiveIndicatorDot');
            const hdrLiveTxt = document.getElementById('headerLiveIndicatorText');
            const hdrSimLbl = document.getElementById('headerSimulcastBtnLabel');
            const hdrNewBtn = document.getElementById('btnStartNewBroadcast');
            const headerDot = document.getElementById('headerYtStatusDot');

            const liveMm = String(Math.floor(ytTelemetryState.elapsedSeconds / 60)).padStart(2, '0');
            const liveSs = String(ytTelemetryState.elapsedSeconds % 60).padStart(2, '0');
            const anyVerifiedLive = Boolean((rtmp.active && isYtActuallyOnAir) || isTtVerifiedLive || isIgVerifiedLive);

            toggleDisplay('btnStartSimulcastRtmp', !anyRtmpActive);
            toggleDisplay('simulcastLiveActiveStatusBox', anyRtmpActive, 'flex');
            toggleDisplay('btnStopSimulcastRtmp', anyRtmpActive);

            if (anyRtmpActive) {
                const stateLabel = anyVerifiedLive ? `🔴 방송중 (${liveMm}:${liveSs})` : `🟡 신호전송 (${liveMm}:${liveSs})`;
                if (activeStatusText) activeStatusText.innerText = stateLabel;
                if (mainStatusPill) mainStatusPill.innerText = stateLabel;
                if (hdrLiveBox) {
                    hdrLiveBox.style.background = anyVerifiedLive ? '#fee2e2' : '#fef3c7';
                    hdrLiveBox.style.borderColor = anyVerifiedLive ? '#ef4444' : '#f59e0b';
                    hdrLiveBox.style.color = anyVerifiedLive ? '#991b1b' : '#92400e';
                }
                if (hdrLiveDot) hdrLiveDot.style.background = anyVerifiedLive ? '#ef4444' : '#d97706';
                if (hdrLiveTxt) hdrLiveTxt.innerText = stateLabel;
                if (hdrSimLbl) hdrSimLbl.innerText = stateLabel;
                if (headerDot) headerDot.style.background = anyVerifiedLive ? '#10b981' : '#f59e0b';
                if (hdrNewBtn) hdrNewBtn.innerHTML = '<span>⏹️ 방송 종료</span>';
            } else {
                if (mainStatusPill) mainStatusPill.innerText = '⚪ 방송 대기';
                if (hdrLiveBox) {
                    hdrLiveBox.style.background = '';
                    hdrLiveBox.style.borderColor = '';
                    hdrLiveBox.style.color = '';
                }
                if (hdrLiveDot) hdrLiveDot.style.background = '#94a3b8';
                if (hdrLiveTxt) hdrLiveTxt.innerText = '방송 대기중';
                if (hdrSimLbl) hdrSimLbl.innerText = '▶️🎵📸 동시송출 대기';
                if (headerDot) headerDot.style.background = '#e2e8f0';
                if (hdrNewBtn) hdrNewBtn.innerHTML = '<span>🆕 새 방송 시작</span>';
            }

            studioPlatformRtmpStates = {
                youtube: rtmp || {},
                tiktok: ttRtmp || {},
                instagram: igRtmp || {}
            };
            if (data.simulcast_bridge) renderSimulcastBridgeUI(data.simulcast_bridge);
            if (data.video_diagnostics) {
                studioLastVideoDiag = data.video_diagnostics;
                renderVideoDiagnosticsUI(data.video_diagnostics);
            }
            if (data.audio_diagnostics) renderAudioDiagnosticsUI(data.audio_diagnostics);
            renderLiveVideoTelemetryUI();
        } catch (e) {
        } finally {
            ytStatusSyncInFlight = false;
        }
    }

    // ------------------------------------------------------------------
    // 11. 자동 송출 브릿지 & 셀렉터 핫픽스
    // ------------------------------------------------------------------
    let bridgePreviewPlatform = 'instagram';
    let bridgeDockOpen = false;
    let bridgeTitleInitialized = false;
    let bridgePreviewLoading = false;

    function toggleSimulcastBrowserDock(forceOpen = null) {
        const panel = document.getElementById('simulcastBrowserDockPanel');
        const btn = document.getElementById('btnToggleBrowserDock');
        if (!panel) return;
        bridgeDockOpen = (forceOpen !== null) ? !!forceOpen : !bridgeDockOpen;
        panel.style.display = bridgeDockOpen ? 'flex' : 'none';
        if (btn) btn.innerText = bridgeDockOpen ? '🌐 내장 브라우저 독 ▴' : '🌐 내장 브라우저 독 ▾';
        if (bridgeDockOpen) refreshBridgePreviewScreenshot();
    }

    function switchBridgePreviewPlatform(platform) {
        bridgePreviewPlatform = (platform === 'tiktok') ? 'tiktok' : (platform === 'youtube' ? 'youtube' : 'instagram');
        refreshBridgePreviewScreenshot();
    }

    function refreshBridgePreviewScreenshot() {
        if (!bridgeDockOpen || bridgePreviewLoading) return;
        const imgEl = document.getElementById('bridgeLivePreviewImg');
        const emptyEl = document.getElementById('bridgeLivePreviewEmpty');
        if (!imgEl) return;
        bridgePreviewLoading = true;
        const probe = new Image();
        probe.onload = () => {
            imgEl.src = probe.src;
            imgEl.style.display = 'block';
            if (emptyEl) emptyEl.style.display = 'none';
            bridgePreviewLoading = false;
        };
        probe.onerror = () => { bridgePreviewLoading = false; };
        probe.src = `/api/simulcast/bridge/screenshot/${bridgePreviewPlatform}?t=${Date.now()}`;
    }

    async function onBridgePreviewImageClick(ev) {
        const imgEl = document.getElementById('bridgeLivePreviewImg');
        if (!imgEl || imgEl.style.display === 'none') return;
        const rect = imgEl.getBoundingClientRect();
        if (!rect || rect.width < 10 || rect.height < 10) return;
        const targetX = Math.round(((ev.clientX - rect.left) / rect.width) * 1280);
        const targetY = Math.round(((ev.clientY - rect.top) / rect.height) * 820);
        try {
            await fetch(`/api/simulcast/bridge/action/${bridgePreviewPlatform}`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ action: 'REMOTE_CLICK', x: targetX, y: targetY })
            });
            setTimeout(refreshBridgePreviewScreenshot, 450);
        } catch (e) {}
    }

    async function sendBridgeRemoteText(pressEnter = true) {
        const inp = document.getElementById('bridgeRemoteTextInput');
        const txt = inp ? inp.value : '';
        try {
            await fetch(`/api/simulcast/bridge/action/${bridgePreviewPlatform}`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ action: 'REMOTE_TEXT', text: txt, press_enter: Boolean(pressEnter) })
            });
            if (inp) inp.value = '';
            setTimeout(refreshBridgePreviewScreenshot, 500);
        } catch (e) {}
    }

    async function sendBridgeRemoteKey(keyName) {
        try {
            await fetch(`/api/simulcast/bridge/action/${bridgePreviewPlatform}`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ action: 'REMOTE_KEY', key: keyName })
            });
            setTimeout(refreshBridgePreviewScreenshot, 400);
        } catch (e) {}
    }

    async function closeBridgePopupTab() {
        try {
            await fetch(`/api/simulcast/bridge/action/${bridgePreviewPlatform}`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ action: 'CLOSE_POPUP' })
            });
            setTimeout(refreshBridgePreviewScreenshot, 500);
        } catch (e) {}
    }

    async function openBridgeLoginWindow(platform) {
        toggleSimulcastBrowserDock(true);
        switchBridgePreviewPlatform(platform);
        try {
            const { ok, data } = await safeFetchJson(`/api/simulcast/bridge/open-login/${platform}`, { method: 'POST' });
            toast(data.message || (ok ? `🌐 ${platform} 로그인 창을 열었습니다.` : `${platform} 로그인 창 열기 실패`));
            setTimeout(refreshBridgePreviewScreenshot, 1200);
        } catch (e) {
            toast('브라우저 열기 오류: ' + e.message);
        }
    }

    async function triggerBridgeManualAction(platform, action) {
        const title = document.getElementById('simulcastUnifiedTitleInput')?.value.trim() || '실시간 라이브 특가 방송';
        try {
            const { ok, data } = await safeFetchJson(`/api/simulcast/bridge/action/${platform}`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ action, title })
            });
            toast(data.message || (ok ? `🤖 ${platform} 실행 요청됨` : `${platform} 실행 실패`));
            setTimeout(refreshBridgePreviewScreenshot, 800);
        } catch (e) {}
    }

    async function startOneClickAutoSimulcast() {
        const title = document.getElementById('simulcastUnifiedTitleInput')?.value.trim() || '실시간 라이브 특가 방송';
        const enableYt = !!document.getElementById('chkBridgeYt')?.checked;
        const enableTt = !!document.getElementById('chkBridgeTt')?.checked;
        const enableIg = !!document.getElementById('chkBridgeIg')?.checked;
        if (!enableYt && !enableTt && !enableIg) {
            toast('송출할 플랫폼을 최소 1개 이상 선택해 주세요.');
            return;
        }
        const btn = document.getElementById('btnStartAutoBridgeSimulcast');
        try {
            if (btn) { btn.innerText = '⏳ 진행 중...'; btn.disabled = true; }
            await captureAndSendCompositeFrame();
            const dim = getRtmpOutputDimensions();
            const { ok, data } = await safeFetchJson('/api/simulcast/bridge/start', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    title,
                    enable_yt: enableYt,
                    enable_tt: enableTt,
                    enable_ig: enableIg,
                    width: dim.w,
                    height: dim.h,
                    fps: 30,
                    yt_channel_input: document.getElementById('ytChannelInput')?.value.trim() || '',
                    tt_channel_input: document.getElementById('ttChannelInput')?.value.trim() || '',
                    ig_channel_input: document.getElementById('igChannelInput')?.value.trim() || ''
                })
            });
            if (ok && data.status === 'ok') {
                runYouTubeCompositeCanvasLoop(true);
                toast(data.message || '🚀 자동 키 추출·동시 송출을 시작했습니다.');
                if (data.bridge) renderSimulcastBridgeUI(data.bridge);
                await syncYouTubeDirectStatus();
            } else {
                toast(data.message || '자동 송출 시작 실패');
            }
        } catch (e) {
            toast('자동 송출 브릿지 오류: ' + e.message);
        } finally {
            if (btn) { btn.innerText = '🚀 자동 키추출·송출'; btn.disabled = false; }
        }
    }

    function renderSimulcastBridgeUI(bridge) {
        if (!bridge) return;
        const titleInp = document.getElementById('simulcastUnifiedTitleInput');
        if (!bridgeTitleInitialized && titleInp && bridge.broadcast_title) {
            titleInp.value = bridge.broadcast_title;
            bridgeTitleInitialized = true;
        }
        const curStep = Number(bridge.current_step || 0);
        for (let i = 1; i <= 5; i++) {
            const pill = document.getElementById(`bridgeStepPill${i}`);
            if (!pill) continue;
            if (curStep === 6 || curStep > i) {
                pill.style.background = '#ecfdf5';
                pill.style.borderColor = '#10b981';
                pill.style.color = '#047857';
            } else if (curStep === i) {
                pill.style.background = '#eef2ff';
                pill.style.borderColor = '#6366f1';
                pill.style.color = '#3730a3';
            } else {
                pill.style.background = '#ffffff';
                pill.style.borderColor = '#e2e8f0';
                pill.style.color = '#64748b';
            }
        }
        const sumLine = document.getElementById('bridgeStatusSummaryLine');
        if (sumLine) {
            if (bridge.last_error) {
                sumLine.innerText = `❌ ${bridge.last_error}`;
                sumLine.style.color = '#dc2626';
            } else if (bridge.status_text) {
                sumLine.innerText = `🤖 ${bridge.status_text}`;
                sumLine.style.color = curStep === 6 ? '#047857' : '#334155';
            }
        }
        const plats = bridge.platforms || {};
        [
            ['youtube', 'bridgeYtLoginBadge', 'bridgeYtKeyInfo'],
            ['instagram', 'bridgeIgLoginBadge', 'bridgeIgKeyInfo'],
            ['tiktok', 'bridgeTtLoginBadge', 'bridgeTtKeyInfo']
        ].forEach(([key, badgeId, keyId]) => {
            const info = plats[key] || {};
            const badge = document.getElementById(badgeId);
            const kLbl = document.getElementById(keyId);
            if (badge) {
                if (info.logged_in) { badge.innerText = '🟢 로그인됨'; badge.style.color = '#047857'; }
                else if (info.login_required) { badge.innerText = '🟡 로그인 필요'; badge.style.color = '#b45309'; }
                else { badge.innerText = info.browser_running ? '🔵 확인 중' : '확인 전'; badge.style.color = '#64748b'; }
            }
            if (kLbl) {
                kLbl.innerText = info.has_stream_key ? `🔑 키 확보 (${info.masked_stream_key || ''})` : (info.status || '대기 중');
                kLbl.style.color = info.has_stream_key ? '#047857' : '#64748b';
            }
        });
    }

    async function openSimulcastSelectorsModal() {
        const modal = document.getElementById('simulcastSelectorsModal');
        const txt = document.getElementById('simulcastSelectorsTextarea');
        if (!modal || !txt) return;
        try {
            const { ok, data } = await safeFetchJson('/api/simulcast/selectors');
            if (ok && data.selectors) txt.value = JSON.stringify(data.selectors, null, 2);
        } catch (e) {}
        modal.style.display = 'flex';
    }

    function closeSimulcastSelectorsModal() {
        const modal = document.getElementById('simulcastSelectorsModal');
        if (modal) modal.style.display = 'none';
    }

    async function saveSimulcastSelectorsHotfix() {
        const txt = document.getElementById('simulcastSelectorsTextarea');
        if (!txt) return;
        let parsed = null;
        try { parsed = JSON.parse(txt.value); } catch (e) { toast('JSON 형식 오류: ' + e.message); return; }
        try {
            const { ok, data } = await safeFetchJson('/api/simulcast/selectors', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(parsed)
            });
            if (ok && data.status === 'ok') {
                toast(data.message || '🛠️ 셀렉터 핫픽스 설정이 저장되었습니다.');
                closeSimulcastSelectorsModal();
            } else {
                toast(data.message || '저장 실패');
            }
        } catch (e) {
            toast('저장 오류: ' + e.message);
        }
    }

    // ------------------------------------------------------------------
    // 12. 방송 진단 (영상 지연 · 음성 감도/끊김 · 실시간 음파 분석기)
    // ------------------------------------------------------------------
    let currentBurninTimecodeState = false;

    function openMonitoringTab(mode = 'video') {
        const targetMode = (mode === 'audio') ? 'audio' : 'video';
        switchTab('tab-monitoring');
        switchMonitoringSubView(targetMode);
    }

    function switchMonitoringSubView(mode = 'video') {
        const targetMode = (mode === 'audio') ? 'audio' : 'video';
        const btnVid = document.getElementById('monSubBtnVideo');
        const btnAud = document.getElementById('monSubBtnAudio');
        const secVid = document.getElementById('monSectionVideo');
        const secAud = document.getElementById('monSectionAudio');
        const cardVid = document.getElementById('monTopCardVideo');
        const cardAud = document.getElementById('monTopCardAudio');
        const pillVid = document.getElementById('monTopPillVideo');
        const pillAud = document.getElementById('monTopPillAudio');

        if (btnVid) btnVid.classList.toggle('active', targetMode === 'video');
        if (btnAud) btnAud.classList.toggle('active', targetMode === 'audio');
        if (secVid) secVid.style.display = (targetMode === 'video') ? 'flex' : 'none';
        if (secAud) secAud.style.display = (targetMode === 'audio') ? 'flex' : 'none';

        if (cardVid) {
            cardVid.style.background = targetMode === 'video' ? '#eff6ff' : '#f8fafc';
            cardVid.style.border = targetMode === 'video' ? '2px solid #2563eb' : '1px solid #cbd5e1';
        }
        if (cardAud) {
            cardAud.style.background = targetMode === 'audio' ? '#ecfdf5' : '#f8fafc';
            cardAud.style.border = targetMode === 'audio' ? '2px solid #10b981' : '1px solid #cbd5e1';
        }
        if (pillVid) {
            pillVid.innerText = targetMode === 'video' ? '선택됨' : '보기';
            pillVid.style.background = targetMode === 'video' ? '#dbeafe' : '#e2e8f0';
            pillVid.style.color = targetMode === 'video' ? '#1e40af' : '#475569';
        }
        if (pillAud) {
            pillAud.innerText = targetMode === 'audio' ? '선택됨' : '보기';
            pillAud.style.background = targetMode === 'audio' ? '#d1fae5' : '#e2e8f0';
            pillAud.style.color = targetMode === 'audio' ? '#065f46' : '#475569';
        }
    }

    function applyStageVisualState(prefix, stageNum, statusType, valStr, subLeftStr, subRightStr, hudValStr, hudSubStr, pct) {
        const clampedPct = Math.max(4, Math.min(100, Math.round(pct)));
        const colorHex = statusType === 'bad' ? '#dc2626' : (statusType === 'warn' ? '#d97706' : '#059669');
        const barColor = statusType === 'bad' ? '#ef4444' : (statusType === 'warn' ? '#f59e0b' : '#10b981');
        const pillTxt = statusType === 'bad' ? '🔴 주의' : (statusType === 'warn' ? '🟡 확인' : '🟢 쾌적');

        const hudDot = document.getElementById(`${prefix}Stage${stageNum}Dot`);
        const hudVal = document.getElementById(`${prefix}Stage${stageNum}Val`);
        const hudBar = document.getElementById(`${prefix}Stage${stageNum}Bar`);
        const hudSub = document.getElementById(`${prefix}Stage${stageNum}Sub`);
        if (hudDot) hudDot.style.background = barColor;
        if (hudVal) { hudVal.innerText = hudValStr || valStr; hudVal.style.color = colorHex; }
        if (hudBar) { hudBar.style.width = `${clampedPct}%`; hudBar.style.background = barColor; }
        if (hudSub && hudSubStr !== undefined) hudSub.innerText = hudSubStr;

        const diagPrefix = prefix === 'hudAudio' ? 'diagAudio' : 'diag';
        const pillEl = document.getElementById(`${diagPrefix}PillStage${stageNum}`);
        const metricEl = document.getElementById(`${diagPrefix}Stage${stageNum}Text`);
        const gaugeEl = document.getElementById(`${diagPrefix}GaugeStage${stageNum}`);
        const metaL = document.getElementById(`${diagPrefix}MetaStage${stageNum}Left`);
        const metaR = document.getElementById(`${diagPrefix}MetaStage${stageNum}Right`);
        if (pillEl) { pillEl.innerText = pillTxt; pillEl.style.color = colorHex; }
        if (metricEl) { metricEl.innerText = valStr; metricEl.style.color = colorHex; }
        if (gaugeEl) { gaugeEl.style.width = `${clampedPct}%`; gaugeEl.style.background = barColor; }
        if (metaL && subLeftStr !== undefined) metaL.innerText = subLeftStr;
        if (metaR && subRightStr !== undefined) metaR.innerText = subRightStr;
    }

    function _fmtMbpsAndKb(kbps) {
        if (typeof kbps !== 'number' || !Number.isFinite(kbps) || kbps < 0) return '-';
        const mbps = (kbps / 1000).toFixed(2);
        const kbSec = Math.round(kbps / 8);
        return `${mbps} Mbps (${kbSec.toLocaleString()} KB/s)`;
    }

    function _getActiveRxSnapshot() {
        const now = Date.now();
        const mainSlot = Number((camSwitcherState && camSwitcherState.active_main_cam) || 1) === 2 ? 2 : 1;
        const localWc = mainSlot === 1 ? cam1LocalWebcamStream : cam2LocalWebcamStream;
        const videoEl = document.getElementById('monitorVideo');
        if (localWc && _isMediaStreamLive(localWc)) {
            _ensureRenderedFpsMonitor(videoEl);
            const vt = localWc.getVideoTracks ? localWc.getVideoTracks()[0] : null;
            const st = (vt && typeof vt.getSettings === 'function') ? (vt.getSettings() || {}) : {};
            const w = Number(st.width || (videoEl && videoEl.videoWidth) || 0);
            const h = Number(st.height || (videoEl && videoEl.videoHeight) || 0);
            const effRenFps = _getEffectiveRenderedFps();
            const fps = effRenFps !== null ? effRenFps : (Number(st.frameRate || 0) || null);
            return {
                mode: 'webcam',
                slot: mainSlot,
                pillText: '💻 로컬 웹캠',
                severity: 'ok',
                transport: 'LOCAL-WEBCAM',
                width: w,
                height: h,
                fps: fps,
                renderedFps: effRenFps,
                kbps: null,
                mbps: null,
                kbPerSec: null,
                totalBytesMB: null,
                rttMs: null,
                jitterMs: null,
                jitterBufferDelayMs: null,
                jitterBufferMinDelayMs: null,
                processingDelayMs: null,
                assemblyTimeMs: null,
                rvfcReceiveToDisplayMs: null,
                rvfcProcessingMs: null,
                totalEstLatencyMs: null,
                packetsLost: null,
                packetLossPct: null,
                framesDropped: null,
                freezeCount: null,
                totalFreezesDurationSec: null,
                decodeTimeMs: null,
                decoderImpl: '',
                codec: 'RAW'
            };
        }

        if (studioWebRtcPc && studioWebRtcLiveStats && (now - studioWebRtcLiveStats.updatedAt) < 5000) {
            const ws = studioWebRtcLiveStats;
            const isTcp = ws.transport === 'TCP';
            const sev = (isTcp || (ws.packetLossPct !== null && ws.packetLossPct >= 3) || (ws.fps !== null && ws.fps < 15))
                ? (ws.fps !== null && ws.fps < 8 ? 'bad' : 'warn')
                : 'ok';
            const pillTxt = isTcp
                ? '⚠️ WebRTC TCP'
                : (ws.transport === 'UDP' ? '⚡ WebRTC UDP' : (ws.transport === 'P2P' ? '⚡ WebRTC P2P' : '⚡ WebRTC'));
            return Object.assign({
                mode: 'webrtc',
                slot: ws.camSlot || mainSlot,
                pillText: pillTxt,
                severity: sev
            }, ws, { transport: ws.transportDetail || ws.transport || 'WebRTC' });
        }

        const hs = studioHttpFallbackStats[mainSlot];
        if (hs && (now - hs.updatedAt) < 6000) {
            return {
                mode: 'http_fallback',
                slot: mainSlot,
                pillText: '⚠️ HTTP 폴백',
                severity: hs.fps >= 15 ? 'warn' : 'bad',
                transport: 'HTTP-JPEG 폴백',
                width: hs.width,
                height: hs.height,
                fps: hs.fps,
                renderedFps: null,
                kbps: hs.kbps,
                mbps: hs.mbps,
                kbPerSec: hs.kbPerSec,
                totalBytesMB: hs.totalBytesMB,
                rttMs: hs.rttMs,
                jitterMs: null,
                jitterBufferDelayMs: null,
                jitterBufferMinDelayMs: null,
                processingDelayMs: null,
                assemblyTimeMs: null,
                rvfcReceiveToDisplayMs: null,
                rvfcProcessingMs: null,
                totalEstLatencyMs: null,
                packetsLost: null,
                packetLossPct: null,
                framesDropped: null,
                freezeCount: null,
                totalFreezesDurationSec: null,
                decodeTimeMs: null,
                decoderImpl: `JPEG 평균 ${hs.avgFrameKb}KB`,
                codec: 'JPEG'
            };
        }

        return {
            mode: 'idle',
            slot: mainSlot,
            pillText: '⚪ 카메라 대기',
            severity: 'idle',
            transport: '대기',
            width: 0,
            height: 0,
            fps: null,
            renderedFps: null,
            kbps: null,
            mbps: null,
            kbPerSec: null,
            totalBytesMB: null,
            rttMs: null,
            jitterMs: null,
            jitterBufferDelayMs: null,
            jitterBufferMinDelayMs: null,
            processingDelayMs: null,
            assemblyTimeMs: null,
            rvfcReceiveToDisplayMs: null,
            rvfcProcessingMs: null,
            totalEstLatencyMs: null,
            packetsLost: null,
            packetLossPct: null,
            framesDropped: null,
            freezeCount: null,
            totalFreezesDurationSec: null,
            decodeTimeMs: null,
            decoderImpl: '',
            codec: ''
        };
    }

    function _computeRoll60Stats() {
        const now = Date.now();
        const cutoff = now - 60000;
        studioRxRoll60 = studioRxRoll60.filter((s) => s.ts >= cutoff);
        const fpsArr = studioRxRoll60.map((s) => s.fps).filter((v) => typeof v === 'number' && Number.isFinite(v) && v >= 0 && v <= 120);
        const mbpsArr = studioRxRoll60.map((s) => s.mbps).filter((v) => typeof v === 'number' && Number.isFinite(v));
        const rttArr = studioRxRoll60.map((s) => s.rttMs).filter((v) => typeof v === 'number' && Number.isFinite(v));
        const calc = (arr, digits) => {
            if (!arr.length) return null;
            let min = arr[0], max = arr[0], sum = 0;
            for (let i = 0; i < arr.length; i++) {
                if (arr[i] < min) min = arr[i];
                if (arr[i] > max) max = arr[i];
                sum += arr[i];
            }
            const f = Math.pow(10, digits);
            return {
                min: Math.round(min * f) / f,
                avg: Math.round((sum / arr.length) * f) / f,
                max: Math.round(max * f) / f
            };
        };
        return {
            samples: studioRxRoll60.length,
            fps: calc(fpsArr, 1),
            mbps: calc(mbpsArr, 2),
            rttMs: calc(rttArr, 1)
        };
    }

    function _diagnoseSection1Bottleneck(rx, tx) {
        if (rx.mode === 'idle') {
            return { level: 'idle', text: '⚪ 카메라 연결 대기 중 — 실제 영상이 들어오면 병목 여부를 자동 판별합니다.' };
        }
        if (rx.mode === 'webcam') {
            return { level: 'ok', text: `✅ PC 로컬 웹캠 직결 수신 중 (${rx.width || '-'}×${rx.height || '-'})` };
        }
        if (!tx || !tx.fresh) {
            return { level: 'warn', text: '⚠️ 모바일 폰 송신 텔레메트리 미수신 — 모바일 페이지를 새로고침하면 구버전 캐시가 해제되어 양방향 대조가 표시됩니다.' };
        }
        const expectedVer = (global.LiveBridgeWebRtcHelper && global.LiveBridgeWebRtcHelper.version) || 'v12';
        const txVerNum = parseInt(String(tx.helper_version || '').replace(/[^0-9]/g, ''), 10) || 0;
        const expVerNum = parseInt(String(expectedVer).replace(/[^0-9]/g, ''), 10) || 12;
        if (tx.helper_version && txVerNum > 0 && txVerNum < expVerNum) {
            return { level: 'warn', text: `⚠️ 모바일 폰이 구버전(${tx.helper_version})입니다. 모바일 브라우저를 강제 새로고침하세요.` };
        }
        if (Number(tx.webrtc_peers || 0) >= 2) {
            return { level: 'warn', text: `⚠️ 모바일 폰 중복 송출 피어 감지 (${tx.webrtc_peers}개) — 2중 CPU 인코딩으로 지연이 증가할 수 있습니다. 모바일/스튜디오를 새로고침하세요.` };
        }
        if (rx.mode === 'webrtc' && String(rx.transport || '').includes('TCP')) {
            return { level: 'bad', text: '🔴 TURN-TCP 릴레이로 연결됨 — 패킷 손실 시 화면 멈춤이 발생합니다. 네트워크/UDP 3478·49152-49300 확인 필요.' };
        }
        if (rx.mode === 'http_fallback') {
            return { level: 'warn', text: `🟡 WebRTC 미연결로 HTTP JPEG 폴백 동작 중 (${rx.fps !== null ? rx.fps.toFixed(1) : 0} FPS) — 모바일/스튜디오 새로고침 후 UDP 직통 연결을 확인하세요.` };
        }
        if (tx.quality_limitation_reason === 'cpu') {
            return { level: 'bad', text: '🔴 모바일 폰 CPU 인코더 제한 감지 — 발열/배터리 절전/백그라운드 앱 정리 필요.' };
        }
        const isH264MtkRisk = String(rx.codec || tx.codec || '').toUpperCase() === 'H264' && (
            tx.quality_limitation_reason === 'bandwidth'
            || (rx.freezeCount || 0) >= 3
            || String(tx.encoder_impl || '').toLowerCase().includes('mtk')
        );
        const vp8Hint = isH264MtkRisk ? ' (상단 코덱을 VP8로 전환해 비교해 보세요)' : '';
        if (tx.quality_limitation_reason === 'bandwidth' || (rx.packetLossPct !== null && rx.packetLossPct >= 3)) {
            return { level: 'warn', text: `🟡 LTE/네트워크 대역폭·패킷 손실 제한 감지 (손실 ${rx.packetLossPct !== null ? rx.packetLossPct.toFixed(1) : '-'}%, 송신 제한: ${tx.quality_limitation_reason || '-'}).${vp8Hint}` };
        }
        if (rx.fps !== null && rx.fps < 15) {
            return { level: 'bad', text: `🔴 낮은 수신 FPS 감지 (${rx.fps.toFixed(1)} FPS) — 폰 송신 FPS(${tx.send_fps !== null && tx.send_fps !== undefined ? tx.send_fps : '-'}) 및 RTT(${rx.rttMs !== null ? rx.rttMs : '-'}ms)를 확인하세요.${vp8Hint}` };
        }
        return { level: 'ok', text: `✅ 정상 직통 수신 중 (${rx.transport}, ${rx.width}×${rx.height}, ${rx.fps !== null ? rx.fps.toFixed(1) : '-'} FPS, ${_fmtMbpsAndKb(rx.kbps)})` };
    }

    function _renderSinglePlatformCard(prefix, state, isYouTube) {
        const st = state && typeof state === 'object' ? state : {};
        const card = document.getElementById(`diagPlatCard${prefix}`);
        const badge = document.getElementById(`diagPlat${prefix}Status`);
        const setTxt = (id, t) => { const el = document.getElementById(id); if (el) el.innerText = t; };
        const ff = st.ffmpeg_telemetry || {};
        const active = !!st.active;
        const verified = !!st.is_verified_live;
        const hasErr = Boolean(st.last_error && !active);

        if (card) {
            card.classList.remove('is-idle', 'is-live', 'is-sending', 'is-error');
            card.classList.add(active ? (verified ? 'is-live' : 'is-sending') : (hasErr ? 'is-error' : 'is-idle'));
        }
        if (badge) {
            if (active && verified) {
                badge.innerText = '🔴 온에어';
                badge.style.background = '#fee2e2';
                badge.style.color = '#991b1b';
            } else if (active) {
                badge.innerText = '🟡 신호전송';
                badge.style.background = '#fef3c7';
                badge.style.color = '#92400e';
            } else if (hasErr) {
                badge.innerText = '❌ 오류';
                badge.style.background = '#fee2e2';
                badge.style.color = '#991b1b';
            } else {
                badge.innerText = '⚪ 대기';
                badge.style.background = '#e2e8f0';
                badge.style.color = '#475569';
            }
        }

        const w = Number(st.width || 0);
        const h = Number(st.height || 0);
        const kf = Number(st.keyframe_interval_sec || 0);
        const curFps = active ? Number(ff.fps || st.current_fps || 0) : 0;
        const tgtFps = Number(st.fps || 0);
        const upKbps = active ? Number(st.rtmp_uplink_kbps || ff.bitrate_kbps || 0) : 0;
        const tgtKbps = Number(st.video_bitrate_kbps || 0);
        const spd = active ? Number(ff.speed || 0) : 0;
        const qf = active ? Number(ff.queued_frames || 0) : 0;
        const framesSent = Number(st.frames_sent || 0);
        const totalMb = Number(st.rtmp_bytes_sent_total_mb || 0);
        const blkAvg = Number(st.rtmp_send_block_avg_ms || 0);
        const blkMax = Number(st.rtmp_send_block_max_ms || 0);
        const elapsed = Number(st.elapsed_seconds || 0);
        const mm = String(Math.floor(elapsed / 60)).padStart(2, '0');
        const ss = String(elapsed % 60).padStart(2, '0');

        setTxt(`diagPlat${prefix}Res`, (w > 0 && h > 0) ? `${w}×${h}${kf ? ` · ${kf}s` : ''}` : '-');
        setTxt(`diagPlat${prefix}Fps`, active ? `${curFps.toFixed(1)} / ${tgtFps || '-'} FPS` : '-');
        setTxt(`diagPlat${prefix}Speed`, active ? `${(upKbps / 1000).toFixed(2)} Mbps (${Math.round(upKbps)} / ${tgtKbps} kbps)` : (tgtKbps ? `목표 ${tgtKbps} kbps` : '-'));
        setTxt(`diagPlat${prefix}Enc`, active ? `${spd ? spd.toFixed(2) + 'x' : '-'} · 큐 ${qf}f` : '-');
        setTxt(`diagPlat${prefix}Total`, (active || framesSent > 0) ? `${framesSent.toLocaleString()}f · ${totalMb.toFixed(2)} MB` : '-');
        setTxt(`diagPlat${prefix}Sock`, active ? `${blkAvg.toFixed(1)} / ${blkMax.toFixed(1)} ms` : '-');
        if (isYouTube) {
            const ytLat = st.yt_server_latency || {};
            const bufSec = ytLat.live_readahead_sec;
            const bufStr = (bufSec !== null && bufSec !== undefined) ? `+${Number(bufSec).toFixed(1)}s` : '대기';
            setTxt('diagPlatYtExtra', active ? `${mm}:${ss} · ${bufStr}` : `버퍼 ${bufStr}`);
        } else {
            setTxt(`diagPlat${prefix}Extra`, active ? `${mm}:${ss}` : '-');
        }
        const errEl = document.getElementById(`diagPlat${prefix}Err`);
        if (errEl) {
            if (st.last_error) {
                errEl.style.display = 'block';
                errEl.innerText = String(st.last_error);
            } else {
                errEl.style.display = 'none';
                errEl.innerText = '';
            }
        }
    }

    function renderLiveVideoTelemetryUI() {
        const rx = _getActiveRxSnapshot();
        const tx = studioSenderTelemetryByCam[rx.slot] || null;
        if (pendingCodecSwitch || pendingVideoProfileSwitch) {
            _checkPendingMediaSwitchesComplete(rx, tx);
        }
        const now = Date.now();
        if (rx.mode !== 'idle' && (now - studioLastRollSampleTs) >= 950) {
            studioLastRollSampleTs = now;
            studioRxRoll60.push({
                ts: now,
                fps: rx.fps,
                mbps: rx.mbps,
                rttMs: rx.rttMs
            });
        }
        const roll = _computeRoll60Stats();
        const setTxt = (id, t) => { const el = document.getElementById(id); if (el) el.innerText = t; };

        // 1) 송출 미리보기 화면 바로 아래 1줄 실시간 수신 바
        const strip = document.getElementById('monitorLiveRxStrip');
        const pill = document.getElementById('rxStripPathPill');
        if (strip) {
            strip.classList.remove('is-ok', 'is-warn', 'is-bad', 'is-idle');
            strip.classList.add(`is-${rx.severity}`);
        }
        if (pill) {
            pill.classList.remove('is-ok', 'is-warn', 'is-bad', 'is-idle');
            pill.classList.add(`is-${rx.severity}`);
            pill.innerText = rx.pillText;
        }
        setTxt('rxStripResVal', (rx.width > 0 && rx.height > 0) ? `${rx.width}×${rx.height}` : '-');
        setTxt('rxStripFpsVal', rx.fps !== null ? `${rx.fps.toFixed(1)} FPS` : '0.0 FPS');
        setTxt('rxStripSpeedVal', rx.kbps !== null ? _fmtMbpsAndKb(rx.kbps) : (rx.mode === 'webcam' ? '로컬 직결' : '0.00 Mbps'));
        const hasLatParts = rx.mode === 'webrtc' && (rx.totalEstLatencyMs !== null && rx.totalEstLatencyMs !== undefined || rx.rttMs !== null || rx.jitterBufferDelayMs !== null || rx.decodeTimeMs !== null);
        const estLatencyMs = hasLatParts
            ? (rx.totalEstLatencyMs !== null && rx.totalEstLatencyMs !== undefined
                ? Math.round(rx.totalEstLatencyMs)
                : Math.round((rx.rttMs ? rx.rttMs * 0.5 : 0) + (rx.jitterBufferDelayMs || 0) + (rx.decodeTimeMs || 0)))
            : null;
        setTxt('rxStripLatencyVal', estLatencyMs !== null ? `~${estLatencyMs}ms` : '-');
        const netParts = [];
        if (rx.rttMs !== null) netParts.push(`RTT ${Math.round(rx.rttMs)}ms`);
        else netParts.push('RTT -');
        if (rx.packetLossPct !== null) netParts.push(`손실 ${rx.packetLossPct.toFixed(1)}%`);
        else netParts.push('손실 -');
        setTxt('rxStripNetVal', netParts.join(' · '));

        // 2) 방송진단 → 영상지연진단 구역 1 (모바일 폰 ↔ OBS 스튜디오)
        const codecSel = document.getElementById('studioWebRtcCodecSelect');
        if (codecSel && codecSel.value !== studioWebRtcCodecPref) {
            codecSel.value = studioWebRtcCodecPref;
        }
        const profSel = document.getElementById('studioWebRtcProfileSelect');
        const curProf = studioVideoProfileByCam[rx.slot] || 'hd720';
        if (profSel && profSel.value !== curProf) {
            profSel.value = curProf;
        }
        setTxt('diagSec1CamSlotBadge', rx.mode === 'idle' ? `CAM ${rx.slot} 대기` : `CAM ${rx.slot} · ${rx.transport}`);
        const verdict = _diagnoseSection1Bottleneck(rx, tx);
        const verdictEl = document.getElementById('diagSec1VerdictBanner');
        if (verdictEl) {
            verdictEl.classList.remove('is-ok', 'is-warn', 'is-bad', 'is-idle');
            verdictEl.classList.add(`is-${verdict.level}`);
            verdictEl.innerText = verdict.text;
        }

        if (tx && tx.fresh) {
            setTxt('diagTxVersion', `${tx.client_page || 'mobile'} · ${tx.helper_version || '미확인'}${tx.anti_blur_enabled ? ' (잔상방지 ON)' : ''}`);
            setTxt('diagTxCaptureRes', (tx.capture_width > 0 && tx.capture_height > 0) ? `${tx.capture_width}×${tx.capture_height}${tx.capture_fps ? ` @ ${tx.capture_fps}f` : ''}` : '-');
            setTxt('diagTxSendRes', (tx.send_width > 0 && tx.send_height > 0) ? `${tx.send_width}×${tx.send_height}` : '-');
            setTxt('diagTxSendFps', (tx.send_fps !== null && tx.send_fps !== undefined) ? `${Number(tx.send_fps).toFixed(1)} FPS` : '-');
            setTxt('diagTxSendSpeed', (tx.send_kbps !== null && tx.send_kbps !== undefined)
                ? `${_fmtMbpsAndKb(Number(tx.send_kbps))}${tx.target_max_kbps ? ` / 목표 ${Math.round(tx.target_max_kbps)}k` : ''}`
                : '-');
            setTxt('diagTxLimitReason', tx.quality_limitation_reason || '없음');
            setTxt('diagTxCodecEnc', [tx.codec, tx.encoder_impl].filter(Boolean).join(' · ') || '-');
            setTxt('diagTxHttpFallback', (tx.http_upload_fps !== null && tx.http_upload_fps !== undefined)
                ? `${Number(tx.http_upload_fps).toFixed(1)} FPS · ${Number(tx.http_upload_kbps || 0).toFixed(0)} kbps`
                : '-');
            if (typeof tx.webrtc_peers === 'number') {
                setTxt('diagTxPeers', tx.webrtc_peers >= 2
                    ? `⚠️ ${tx.webrtc_peers}개 (2중 인코딩 주의)`
                    : `${tx.webrtc_peers}개 (정상)`);
            } else {
                setTxt('diagTxPeers', '-');
            }
            const encTxt = (tx.encode_time_ms !== null && tx.encode_time_ms !== undefined) ? `${Number(tx.encode_time_ms).toFixed(1)}ms` : '-';
            const pacerTxt = (tx.packet_send_delay_ms !== null && tx.packet_send_delay_ms !== undefined) ? `${Number(tx.packet_send_delay_ms).toFixed(1)}ms` : '-';
            const audioTxt = tx.audio_upload_active === true ? '송신 중' : (tx.audio_upload_active === false ? '절전 대기' : '-');
            setTxt('diagTxLatencyDetail', `인코드 ${encTxt} · 페이서 ${pacerTxt} · 오디오 ${audioTxt}`);
        } else {
            ['diagTxVersion', 'diagTxCaptureRes', 'diagTxSendRes', 'diagTxSendFps', 'diagTxSendSpeed', 'diagTxLimitReason', 'diagTxCodecEnc', 'diagTxHttpFallback', 'diagTxPeers', 'diagTxLatencyDetail']
                .forEach((id) => setTxt(id, '-'));
            if (rx.mode !== 'idle' && rx.mode !== 'webcam') {
                setTxt('diagTxVersion', '미보고 (폰 새로고침 필요)');
            }
        }

        setTxt('diagRxTransport', rx.transport || '-');
        setTxt('diagRxRes', (rx.width > 0 && rx.height > 0) ? `${rx.width}×${rx.height}` : '-');
        const decFpsTxt = rx.fps !== null ? `${rx.fps.toFixed(1)}` : '-';
        const renFpsTxt = rx.renderedFps !== null ? `${rx.renderedFps.toFixed(1)}` : '-';
        const occludedSuffix = _isRenderedFpsModalOccluded(rx) ? ' (진단창 가림 절전)' : '';
        setTxt('diagRxFps', rx.mode === 'idle' ? '-' : `${decFpsTxt} / ${renFpsTxt} FPS${occludedSuffix}`);
        setTxt('diagRxSpeed', rx.kbps !== null ? _fmtMbpsAndKb(rx.kbps) : (rx.mode === 'webcam' ? '로컬 직결' : '-'));
        setTxt('diagRxTotalMb', rx.totalBytesMB !== null ? `${rx.totalBytesMB.toFixed(2)} MB` : '-');
        const rttStr = rx.rttMs !== null ? `${rx.rttMs.toFixed(1)}ms` : '-';
        const jitStr = rx.jitterMs !== null ? `${rx.jitterMs.toFixed(1)}ms` : '-';
        const jbStr = rx.jitterBufferDelayMs !== null ? `${rx.jitterBufferDelayMs.toFixed(1)}ms` : '-';
        setTxt('diagRxRttJitter', rx.mode === 'idle' ? '-' : `${rttStr} · ${jitStr} · ${jbStr}`);
        setTxt('diagRxLowLatency', rx.mode === 'webrtc'
            ? (studioWebRtcLowLatencyMeta.applied
                ? `⚡ 0ms 활성${studioWebRtcLowLatencyMeta.resets > 0 ? ` · 리셋 ${studioWebRtcLowLatencyMeta.resets}회` : ''}`
                : '기본 버퍼')
            : '-');
        if (rx.mode === 'webrtc') {
            const asmStr = rx.assemblyTimeMs !== null && rx.assemblyTimeMs !== undefined ? `${rx.assemblyTimeMs.toFixed(1)}ms` : '-';
            const procStr = rx.processingDelayMs !== null && rx.processingDelayMs !== undefined ? `${rx.processingDelayMs.toFixed(1)}ms` : '-';
            const r2dStr = rx.rvfcReceiveToDisplayMs !== null && rx.rvfcReceiveToDisplayMs !== undefined ? `${rx.rvfcReceiveToDisplayMs.toFixed(1)}ms` : '-';
            const jbMinStr = rx.jitterBufferMinDelayMs !== null && rx.jitterBufferMinDelayMs !== undefined ? `${rx.jitterBufferMinDelayMs.toFixed(1)}ms` : '-';
            setTxt('diagRxPipelineDetail', `조립 ${asmStr} · 처리 ${procStr} · 화면출력 ${r2dStr} · 최소버퍼 ${jbMinStr}`);
        } else {
            setTxt('diagRxPipelineDetail', '-');
        }
        setTxt('diagRxLoss', rx.packetLossPct !== null
            ? `${rx.packetLossPct.toFixed(1)}% (누적 ${rx.packetsLost || 0})`
            : (rx.packetsLost !== null ? `누적 ${rx.packetsLost}` : '-'));
        setTxt('diagRxDropFreeze', rx.framesDropped !== null
            ? `드롭 ${rx.framesDropped}f · 프리징 ${rx.freezeCount || 0}회 (${Number(rx.totalFreezesDurationSec || 0).toFixed(1)}s)`
            : '-');
        setTxt('diagRxCodecDec', [
            rx.codec,
            rx.decodeTimeMs !== null ? `${rx.decodeTimeMs.toFixed(1)}ms/f` : '',
            rx.decoderImpl
        ].filter(Boolean).join(' · ') || '-');

        setTxt('diagRoll60Fps', roll.fps ? `60초 FPS: 최저 ${roll.fps.min} / 평균 ${roll.fps.avg} / 최고 ${roll.fps.max} (${roll.samples}건)` : '60초 FPS: 대기');
        setTxt('diagRoll60Mbps', roll.mbps ? `60초 속도: 최저 ${roll.mbps.min} / 평균 ${roll.mbps.avg} / 최고 ${roll.mbps.max} Mbps` : '60초 속도: 대기');
        setTxt('diagRoll60Rtt', roll.rttMs ? `60초 RTT: 평균 ${roll.rttMs.avg} / 최고 ${roll.rttMs.max} ms` : '60초 RTT: 대기');

        // 3) 방송진단 → 영상지연진단 구역 2 (OBS 스튜디오 → 유튜브 · 틱톡 · 인스타)
        const ytSt = studioPlatformRtmpStates.youtube || {};
        const ttSt = studioPlatformRtmpStates.tiktok || {};
        const igSt = studioPlatformRtmpStates.instagram || {};
        const activeCount = [ytSt, ttSt, igSt].filter((s) => s && s.active).length;
        setTxt('diagSec2ActiveBadge', activeCount > 0 ? `${activeCount}개 플랫폼 송출 중` : '송출 대기');
        const up = _getStudioBrowserUploadStats();
        const ptRunning = Boolean(browserH264Publisher && typeof browserH264Publisher.isRunning === 'function' && browserH264Publisher.isRunning());
        const ingestMode = ptRunning
            ? '브라우저 H.264 패스스루'
            : (activeCount > 0 ? (ytSt.input_mode === 'server_mjpeg' || !up.fps ? '서버 MJPEG/카메라 합성' : '스튜디오 JPEG 업로드') : '대기');
        setTxt('diagIngestMode', ingestMode);
        setTxt('diagIngestUploadFps', `${up.fps.toFixed(1)} FPS`);
        setTxt('diagIngestUploadSpeed', _fmtMbpsAndKb(up.kbps));
        setTxt('diagIngestInFlight', String(ytRtmpInFlight || 0));

        _renderSinglePlatformCard('Yt', ytSt, true);
        _renderSinglePlatformCard('Tt', ttSt, false);
        _renderSinglePlatformCard('Ig', igSt, false);
    }

    function resetVideoTelemetryHistory() {
        studioRxRoll60 = [];
        studioLastRollSampleTs = 0;
        studioHttpFallbackTotals[1] = 0;
        studioHttpFallbackTotals[2] = 0;
        studioHttpFallbackWindows[1] = [];
        studioHttpFallbackWindows[2] = [];
        studioBrowserUploadWin.length = 0;
        renderLiveVideoTelemetryUI();
        toast('🔄 최근 60초 실측 통계가 초기화되었습니다.');
    }

    async function copyVideoTelemetryReport() {
        const rx = _getActiveRxSnapshot();
        const tx = studioSenderTelemetryByCam[rx.slot] || null;
        const roll = _computeRoll60Stats();
        const up = _getStudioBrowserUploadStats();
        const platLine = (label, st) => {
            if (!st || !st.active) return `- ${label}: 대기`;
            const ff = st.ffmpeg_telemetry || {};
            const kbps = Number(st.rtmp_uplink_kbps || ff.bitrate_kbps || 0);
            return `- ${label}: ${st.width || 0}×${st.height || 0} · FFmpeg ${Number(ff.fps || st.current_fps || 0).toFixed(1)}/${st.fps || 0} FPS · ${(kbps / 1000).toFixed(2)} Mbps (${Math.round(kbps)}/${st.video_bitrate_kbps || 0} kbps) · 속도 ${Number(ff.speed || 0).toFixed(2)}x · 큐 ${ff.queued_frames || 0}f · ${Number(st.frames_sent || 0)}f (${Number(st.rtmp_bytes_sent_total_mb || 0).toFixed(2)}MB) · RTMP지연 ${Number(st.rtmp_send_block_avg_ms || 0).toFixed(1)}/${Number(st.rtmp_send_block_max_ms || 0).toFixed(1)}ms`;
        };
        const lines = [
            `[LiveBridge 영상 전송 실측 리포트] ${new Date().toLocaleString('ko-KR')}`,
            `① 모바일 폰 → OBS 스튜디오 (CAM ${rx.slot})`,
            `- 폰 송신: ${tx && tx.fresh ? `${tx.client_page}/${tx.helper_version} | 원본 ${tx.capture_width}×${tx.capture_height} | 송신 ${tx.send_width}×${tx.send_height} | ${tx.send_fps ?? '-'} FPS | ${tx.send_kbps ?? '-'} kbps | 인코드 ${tx.encode_time_ms ?? '-'}ms · 페이서 ${tx.packet_send_delay_ms ?? '-'}ms · 오디오 ${tx.audio_upload_active === true ? '송신' : (tx.audio_upload_active === false ? '절전' : '-')} | 피어:${tx.webrtc_peers ?? '-'}개 | 제한:${tx.quality_limitation_reason || '없음'} | ${tx.codec || '-'}` : '미수신'}`,
            `- OBS 수신: ${rx.transport} | ${rx.width}×${rx.height} | 디코딩 ${rx.fps ?? '-'} / 렌더 ${rx.renderedFps ?? '-'} FPS | ${rx.kbps !== null ? _fmtMbpsAndKb(rx.kbps) : '-'} | RTT ${rx.rttMs ?? '-'}ms | 조립 ${rx.assemblyTimeMs ?? '-'}ms · 처리 ${rx.processingDelayMs ?? '-'}ms · 화면출력 ${rx.rvfcReceiveToDisplayMs ?? '-'}ms · 최소버퍼 ${rx.jitterBufferMinDelayMs ?? '-'}ms | 추정지연 ${rx.mode === 'webrtc' ? `~${rx.totalEstLatencyMs !== null && rx.totalEstLatencyMs !== undefined ? Math.round(rx.totalEstLatencyMs) : Math.round((rx.rttMs ? rx.rttMs * 0.5 : 0) + (rx.jitterBufferDelayMs || 0) + (rx.decodeTimeMs || 0))}ms` : '-'} | 손실 ${rx.packetLossPct ?? '-'}% | 드롭 ${rx.framesDropped ?? '-'}f | 프리징 ${rx.freezeCount ?? '-'}회 | 저지연힌트:${studioWebRtcLowLatencyMeta.applied ? `0ms(리셋${studioWebRtcLowLatencyMeta.resets || 0})` : '기본'}`,
            `- 60초 통계: FPS ${roll.fps ? `${roll.fps.min}/${roll.fps.avg}/${roll.fps.max}` : '-'} | Mbps ${roll.mbps ? `${roll.mbps.min}/${roll.mbps.avg}/${roll.mbps.max}` : '-'} | RTT ${roll.rttMs ? `${roll.rttMs.avg}/${roll.rttMs.max}` : '-'}ms`,
            `② OBS 스튜디오 → 플랫폼 (업로드 ${up.fps.toFixed(1)} FPS / ${_fmtMbpsAndKb(up.kbps)})`,
            platLine('유튜브', studioPlatformRtmpStates.youtube),
            platLine('틱톡', studioPlatformRtmpStates.tiktok),
            platLine('인스타', studioPlatformRtmpStates.instagram)
        ];
        const text = lines.join('\n');
        let copied = false;
        try {
            if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function' && window.isSecureContext) {
                await navigator.clipboard.writeText(text);
                copied = true;
            }
        } catch (e) {}
        if (!copied) {
            try {
                const ta = document.createElement('textarea');
                ta.value = text;
                ta.setAttribute('readonly', 'readonly');
                ta.style.position = 'fixed';
                ta.style.top = '-9999px';
                ta.style.left = '-9999px';
                document.body.appendChild(ta);
                ta.select();
                copied = Boolean(document.execCommand && document.execCommand('copy'));
                document.body.removeChild(ta);
            } catch (e2) {}
        }
        toast(copied ? '📋 실측 진단 수치를 클립보드에 복사했습니다.' : '📋 리포트 생성 완료 (브라우저 복사 제한)');
        return text;
    }

    if (!studioTelemetryRenderTimer) {
        studioTelemetryRenderTimer = setInterval(() => {
            try { renderLiveVideoTelemetryUI(); } catch (e) {}
        }, 1000);
    }

    function setStudioWebRtcCodecPref(mode, opts) {
        studioWebRtcCodecPref = _normalizeStudioCodecPref(mode);
        const fromAuto = Boolean(opts && opts.fromAutoPilot);
        if (!fromAuto) {
            try { localStorage.setItem('studio_webrtc_codec_pref', studioWebRtcCodecPref); } catch (e) {}
        }
        const sel = document.getElementById('studioWebRtcCodecSelect');
        if (sel && sel.value !== studioWebRtcCodecPref) sel.value = studioWebRtcCodecPref;
        studioRxRoll60 = [];
        studioLastRollSampleTs = 0;
        const labelMap = { vp8: 'VP8 (안정·무프리징)', vp9: 'VP9 (고효율)', h264: 'H.264 (하드웨어)', auto: '자동' };
        if (isMobileActive && !webcamStream && !screenStream) {
            pendingCodecSwitch = {
                target: studioWebRtcCodecPref,
                label: labelMap[studioWebRtcCodecPref] || studioWebRtcCodecPref,
                startedAt: Date.now()
            };
            stopStudioMobileWebRtc();
            studioWebRtcAttempts = 0;
            connectStudioMobileWebRtc();
            toast(`🎬 WebRTC 코덱을 ${labelMap[studioWebRtcCodecPref]}로 변경해 재연결합니다.`);
        } else {
            pendingCodecSwitch = null;
            showStudioSwitchCompleteOsd(`${labelMap[studioWebRtcCodecPref]} 코덱 설정 완료`, '다음 카메라 연결부터 적용', '🎬', 1000);
            toast(`🎬 다음 WebRTC 연결부터 ${labelMap[studioWebRtcCodecPref]} 코덱이 적용됩니다.`);
        }
        renderLiveVideoTelemetryUI();
    }

    async function setStudioWebRtcVideoProfile(profile, opts) {
        const norm = _normalizeStudioVideoProfile(profile);
        const fromAuto = Boolean(opts && opts.fromAutoPilot);
        const activeCam = Number((camSwitcherState && camSwitcherState.active_main_cam) || 1) === 2 ? 2 : 1;
        studioVideoProfileByCam[activeCam] = norm;
        const sel = document.getElementById('studioWebRtcProfileSelect');
        if (sel && sel.value !== norm) sel.value = norm;
        studioRxRoll60 = [];
        studioLastRollSampleTs = 0;
        const labelMap = {
            ultra_low_latency: '초저지연 (0.2초 · 480p)',
            hd720: '720p 선명 (1.0x)',
            fps30_540p: '30FPS 부드러움 (540p)',
            fps30_480p: '30FPS 초고속 (480p)'
        };
        if (pendingVideoProfileSwitch && pendingVideoProfileSwitch.fallbackTimer) {
            clearTimeout(pendingVideoProfileSwitch.fallbackTimer);
        }
        pendingVideoProfileSwitch = null;
        try {
            const { ok, data } = await safeFetchJson('/api/camera/video-profile', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ cam: activeCam, video_profile: norm }),
                timeoutMs: 4000
            });
            if (ok && data && data.video_profile) {
                studioVideoProfileByCam[activeCam] = _normalizeStudioVideoProfile(data.video_profile);
            }
            if (!fromAuto) {
                const curRx = _getActiveRxSnapshot();
                if (curRx && curRx.mode === 'webrtc' && curRx.width > 0) {
                    if (_matchesVideoProfileResolution(norm, curRx.width, curRx.height)) {
                        const fpsTxt = curRx.fps !== null ? ` · ${curRx.fps.toFixed(1)} FPS` : '';
                        showStudioSwitchCompleteOsd(`${labelMap[norm]} 전환 완료`, `실측 ${curRx.width}×${curRx.height}${fpsTxt}`, '⚡', 1000);
                    } else {
                        const fallbackTimer = setTimeout(() => {
                            if (pendingVideoProfileSwitch && pendingVideoProfileSwitch.target === norm) {
                                pendingVideoProfileSwitch = null;
                                showStudioSwitchCompleteOsd(`${labelMap[norm]} 적용 완료`, `카메라 ${activeCam} 설정 저장됨`, '⚡', 1000);
                            }
                        }, 4000);
                        pendingVideoProfileSwitch = {
                            cam: activeCam,
                            target: norm,
                            label: labelMap[norm],
                            startedAt: Date.now(),
                            fallbackTimer: fallbackTimer
                        };
                    }
                } else {
                    showStudioSwitchCompleteOsd(`${labelMap[norm]} 설정 완료`, `카메라 ${activeCam} 연결 시 적용`, '⚡', 1000);
                }
                toast(`⚡ 카메라 ${activeCam} 화질·FPS 모드를 ${labelMap[norm]}로 적용했습니다 (2.5초 내 반영).`);
            }
        } catch (e) {
            if (!fromAuto) toast('⚠️ 화질·FPS 모드 저장에 실패했습니다.');
        }
        renderLiveVideoTelemetryUI();
    }

    global.__getStudioAutoPilotState = function () {
        return {
            enabled: studioAutoPilotEnabled,
            plan: studioAutoPilotPlan,
            runtime: studioAutoPilotRuntime
        };
    };

    global.__getStudioVideoTelemetry = function () {
        const rx = _getActiveRxSnapshot();
        return {
            codecPref: studioWebRtcCodecPref,
            videoProfile: studioVideoProfileByCam[rx.slot] || 'hd720',
            rx: rx,
            tx: studioSenderTelemetryByCam[rx.slot] || null,
            roll60: _computeRoll60Stats(),
            upload: _getStudioBrowserUploadStats(),
            platforms: studioPlatformRtmpStates
        };
    };

    function renderVideoDiagnosticsUI(diag) {
        if (!diag) return;
        const s1 = diag.stage1_camera_ingest || {};
        const s2 = diag.stage2_server_compositor || {};
        const s3 = diag.stage3_ffmpeg_encoder || {};
        const s4 = diag.stage4_rtmp_uplink || {};
        const s5 = diag.stage5_youtube_server || {};
        const sum = diag.summary || {};

        currentBurninTimecodeState = !!diag.burnin_timecode;
        const btnBurnin = document.getElementById('btnToggleBurninTimecode');
        const btnHudBurnin = document.getElementById('btnHudBurninTimecode');
        if (btnBurnin) btnBurnin.innerText = currentBurninTimecodeState ? '⏱️ 화면 타임코드: 켜짐' : '⏱️ 화면 타임코드: 꺼짐';
        if (btnHudBurnin) btnHudBurnin.innerText = currentBurninTimecodeState ? '⏱️ 화면 시간표시 켜짐' : '⏱️ 화면 시간표시 꺼짐';

        const localSecNum = Number(sum.local_pipeline_delay_sec || 0);
        const localSec = localSecNum.toFixed(2);
        const localMs = Math.round(Number(sum.local_pipeline_delay_ms || 0));
        const ytBufSec = Number(sum.youtube_server_buffer_sec || 0);
        const estMobSecNum = Number(sum.estimated_total_mobile_delay_sec || 0);
        const estMobSec = estMobSecNum.toFixed(1);

        const setTxt = (id, t) => { const el = document.getElementById(id); if (el) el.innerText = t; };
        setTxt('hudLocalDelayPill', `🏠 내 PC: ${localSec}초`);
        setTxt('hudYtBufferPill', s5.video_id ? `☁️ 유튜브: +${ytBufSec.toFixed(1)}초` : '☁️ 유튜브: 대기');
        setTxt('hudTotalMobileDelayPill', ytBufSec > 0 ? `📱 예상 지연: 약 ${estMobSec}초` : `🏠 로컬 지연: ${localSec}초`);
        setTxt('diagTotalDelayBadge', ytBufSec > 0 ? `예상 지연: 약 ${estMobSec}초` : `로컬 지연: ${localSec}초`);
        setTxt('diagLocalDelayVal', `${localSec}초 (${localMs}ms)`);
        setTxt('diagYtBufferVal', s5.video_id ? `+${ytBufSec.toFixed(1)}초` : '방송 감지 대기');
        setTxt('miniVideoDiagSummaryText', ytBufSec > 0 ? `내 PC ${localSec}초 + 유튜브 ${ytBufSec.toFixed(1)}초` : `내 PC 지연 ${localSec}초 (${localMs}ms)`);
        setTxt('monSumVideoVal', ytBufSec > 0 ? `약 ${estMobSec}초` : `${localSec}초 (쾌적)`);
        setTxt('monSumVideoSub', ytBufSec > 0 ? `내 PC ${localSec}s + 유튜브 ${ytBufSec.toFixed(1)}s` : '내 PC 지연 + 유튜브 버퍼');

        const rxLive = _getActiveRxSnapshot();
        const realRes = (rxLive.width > 0 && rxLive.height > 0)
            ? `${rxLive.width}×${rxLive.height}`
            : (s1.resolution || '대기 (-)');
        const realFps = rxLive.fps !== null
            ? rxLive.fps
            : (s1.webrtc_fps_decoded ? Number(s1.webrtc_fps_decoded) : 0);
        const realDrops = rxLive.framesDropped !== null
            ? rxLive.framesDropped
            : Number(s1.webrtc_frames_dropped || 0);
        const s1Ms = Number(s1.stage1_est_delay_ms || 0);
        applyStageVisualState('hud', 1, s1Ms > 300 ? 'bad' : (s1Ms > 160 ? 'warn' : 'ok'), `${(s1Ms / 1000).toFixed(2)}초`, `해상도 ${realRes}`, `드롭 ${realDrops}f`, `${(s1Ms / 1000).toFixed(2)}초`, realFps > 0 ? `${Math.round(realFps)}프레임` : '대기', (s1Ms / 250) * 100);
        const s2Ms = Number(s2.stage2_est_delay_ms || 0);
        applyStageVisualState('hud', 2, s2Ms > 250 ? 'bad' : (s2Ms > 90 ? 'warn' : 'ok'), `${(s2Ms / 1000).toFixed(2)}초`, `대기 ${Number(s2.cam_frame_age_avg_ms || 0).toFixed(1)}ms`, `합성 ${Number(s2.compositor_build_avg_ms || 0).toFixed(1)}ms`, `${(s2Ms / 1000).toFixed(2)}초`, '합성 정상', (s2Ms / 150) * 100);
        const s3LagMs = Math.max(0, Number(s3.internal_lag_ms || 0));
        const qf = Number(s3.queued_frames || 0);
        applyStageVisualState('hud', 3, (s3LagMs > 1200 || qf > 35) ? 'bad' : 'ok', `${(s3LagMs / 1000).toFixed(2)}초`, `대기큐 ${qf}프레임`, `속도 ${Number(s3.speed_x || 1).toFixed(2)}x`, `${(s3LagMs / 1000).toFixed(2)}초`, `대기 ${qf}프레임`, Math.max((s3LagMs / 1000) * 100, 10));
        const s4Ms = Number(s4.stage4_est_delay_ms || 0);
        applyStageVisualState('hud', 4, Number(s4.send_block_avg_ms || 0) > 25 ? 'bad' : 'ok', `${(s4Ms / 1000).toFixed(2)}초`, `전송 대기 ${Number(s4.send_block_avg_ms || 0).toFixed(1)}ms`, `${Number(s4.uplink_kbps || 0).toFixed(0)} kbps`, `${(s4Ms / 1000).toFixed(2)}초`, `${Number(s4.uplink_kbps || 0).toFixed(0)} kbps`, (s4Ms / 60) * 100);
        applyStageVisualState('hud', 5, s5.video_id ? (ytBufSec >= 10 ? 'bad' : 'ok') : 'warn', s5.video_id ? `+${ytBufSec.toFixed(1)}초` : '감지 대기', s5.video_id ? `유튜브 ID: ${s5.video_id}` : '방송 연결 시 자동 진단', '목표: 2~4초', s5.video_id ? `+${ytBufSec.toFixed(1)}초` : '감지 대기', s5.video_id ? '측정 완료' : '자동 진단', s5.video_id ? 30 : 20);
    }

    function renderAudioDiagnosticsUI(aDiag) {
        if (!aDiag) return;
        const s1 = aDiag.stage1_mic_capture || {};
        const s2 = aDiag.stage2_jitter_buffer || {};
        const s3 = aDiag.stage3_dsp_preamp || {};
        const s4 = aDiag.stage4_ffmpeg_aac_sync || {};
        const s5 = aDiag.stage5_broadcast_quality || {};
        const sens = aDiag.sensitivity || {};
        const drop = aDiag.dropouts || {};

        const bufMs = Number(s2.buffer_ms || 0).toFixed(0);
        const underruns10s = Number(drop.underruns_10s ?? s2.underruns_10s ?? 0);
        const pktGaps10s = Number(drop.pkt_gaps_10s || 0);
        const cleanStreakSec = Number(drop.clean_streak_sec || 0);
        const lvlPct = Number(sens.level_pct ?? s3.level_pct ?? 0);
        const peakPct = Number(sens.peak_pct ?? s3.peak_pct ?? 0);
        const rmsDb = Number(sens.rms_db ?? s3.rms_db ?? -60).toFixed(1);
        const peakDb = Number(sens.peak_db ?? -60).toFixed(1);
        const nfDb = Number(sens.noise_floor_db ?? -56).toFixed(1);
        const vadPct = Number(sens.voice_activity_10s_pct ?? 0).toFixed(1);
        const avDrift = Number(s4.av_sync_drift_ms || 0).toFixed(1);
        const clipPct = Number(drop.clip_pct_10s ?? s3.clip_pct_10s ?? 0).toFixed(1);
        const gainPct = Number(sens.gain_pct ?? s3.gain_pct ?? 240);

        const setTxt = (id, t) => { const el = document.getElementById(id); if (el) el.innerText = t; };
        setTxt('hudAudioSensPill', s1.active ? `🎙️ 감도: ${rmsDb} dB` : '🎙️ 감도: 대기');
        setTxt('hudAudioDropPill', `🚨 음성 끊김: ${underruns10s}회`);
        setTxt('hudAudioSyncPill', `⚖️ 화면-음성 오차: ${avDrift} ms`);
        setTxt('sensSnrBadgeText', `배경소음 ${nfDb} dB`);
        setTxt('sensRmsVal', `${rmsDb} dB`);
        setTxt('sensPeakVal', `${peakDb} dB`);
        setTxt('sensVadVal', `${vadPct}%`);
        setTxt('sensGainVal', `${gainPct}%`);
        setTxt('dropPktGapVal', `최근 10초 ${pktGaps10s}회`);
        setTxt('dropUnderrunVal', `최근 10초 ${underruns10s}회`);
        setTxt('dropClipVal', `최근 10초 ${clipPct}%`);
        setTxt('dropStreakVal', `${cleanStreakSec}초 연속`);
        setTxt('diagAudioBufferSummaryVal', s1.active ? `${bufMs} ms (안정)` : '대기 중');
        setTxt('diagAudioLevelSyncVal', `${rmsDb} dB · 오차 ${avDrift}ms`);
        setTxt('diagAudioUnderrunSubVal', `버퍼 부족 ${underruns10s}회 · 소리 깨짐 ${clipPct}%`);
        setTxt('monSumAudioVal', s1.active ? `감도 ${rmsDb}dB · 끊김 ${underruns10s}회` : '48kHz 원음 유지');
        setTxt('monSumAudioSub', `감도 ${rmsDb}dB · 음성 끊김 ${underruns10s}회`);
        setTxt('miniAudioDiagSummaryText', s1.active ? `🎤 감도 ${rmsDb}dB · 버퍼 ${bufMs}ms · 음성 끊김 ${underruns10s}회` : '🎤 48kHz 원음 유지 오디오 파이프라인 대기 중');

        const barFill = document.getElementById('sensLiveBarFill');
        if (barFill) barFill.style.width = `${Math.max(0, Math.min(100, lvlPct))}%`;
        const peakMark = document.getElementById('sensLivePeakMarker');
        if (peakMark) peakMark.style.left = `${Math.max(0, Math.min(99, peakPct))}%`;

        const sensAdvEl = document.getElementById('sensAdviceText');
        if (sensAdvEl && sens.advice) sensAdvEl.innerText = `💡 ${sens.advice}`;

        applyStageVisualState('hudAudio', 1, s1.status || 'ok', `${Number(s1.pkt_rate_per_sec || 0).toFixed(1)} pkt/s`, '48000 Hz', `패킷 간격 ${Number(s1.pkt_interval_avg_ms || 40).toFixed(0)}ms`, `${Number(s1.pkt_rate_per_sec || 0).toFixed(1)}/s`, '48kHz 원음 유지', 30);
        applyStageVisualState('hudAudio', 2, s2.status || 'ok', `버퍼 ${bufMs}ms`, '48kHz 원음 유지', `버퍼 부족 ${underruns10s}회`, `${bufMs}ms`, `음성 끊김 ${underruns10s}회`, 30);
        applyStageVisualState('hudAudio', 3, s3.status || 'ok', `${rmsDb} dB`, `소리 깨짐 ${clipPct}%`, `증폭 ${gainPct}%`, `${rmsDb}dB`, `소리 깨짐 ${clipPct}%`, Math.max(10, lvlPct));
        applyStageVisualState('hudAudio', 4, s4.status || 'ok', `오차 ${avDrift}ms`, 'AAC 128kbps · 48kHz', `싱크 오차 ${avDrift}ms`, `${avDrift}ms`, '48kHz 스테레오', 20);
        applyStageVisualState('hudAudio', 5, s5.status || 'ok', '동일 송출', '48kHz 원음 유지', '왜곡 없음', '원음 유지', '48kHz 원음 유지', 15);
    }

    async function resetAudioDiagnosticsBuffer() {
        try {
            const { ok, data } = await safeFetchJson('/api/youtube/audio-diagnostics/reset', { method: 'POST' });
            if (ok) {
                if (data.audio_diagnostics) renderAudioDiagnosticsUI(data.audio_diagnostics);
                toast('🔄 오디오 버퍼와 음성 끊김 카운터가 초기화되었습니다.');
            }
        } catch (e) {}
    }

    async function toggleVideoBurninTimecode() {
        const nextVal = !currentBurninTimecodeState;
        try {
            const { ok, data } = await safeFetchJson('/api/youtube/video-diagnostics/burnin', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ enabled: nextVal })
            });
            if (ok && data.status === 'ok') {
                currentBurninTimecodeState = !!data.burnin_timecode;
                toast(currentBurninTimecodeState ? '⏱️ 화면 시간 표시가 켜졌습니다.' : '⏱️ 화면 시간 표시가 꺼졌습니다.');
                await syncYouTubeDirectStatus();
            }
        } catch (e) {}
    }

    async function refreshYouTubeLatencyDiagnostics() {
        const btn = document.getElementById('btnRefreshYtLatencyDiag');
        try {
            if (btn) { btn.innerText = '⏳ 조회 중...'; btn.disabled = true; }
            const chIn = document.getElementById('ytChannelInput')?.value.trim() || '';
            let vidParam = '';
            const m = chIn.match(/(?:v=|\/live\/|youtu\.be\/)([a-zA-Z0-9_-]{11})/);
            if (m) vidParam = `&video_id=${encodeURIComponent(m[1])}`;
            const { ok, data } = await safeFetchJson(`/api/youtube/video-diagnostics?refresh_yt=1${vidParam}`);
            if (ok) {
                renderVideoDiagnosticsUI(data);
                toast('🔍 유튜브 지연 상태를 다시 확인했습니다.');
            }
        } catch (e) {
        } finally {
            if (btn) { btn.innerText = '🔍 유튜브 지연 다시 확인'; btn.disabled = false; }
        }
    }

    // ------------------------------------------------------------------
    // 13. PC 스튜디오 마이크 & 폰 음성 PC 듣기
    // ------------------------------------------------------------------
    let studioPcMicActive = false;
    let studioMicStream = null;
    let studioAudioCtx = null;
    let studioAudioProc = null;
    let studioMicSendInFlight = false;
    let studioMicSeq = 0;
    let studioMicChunks = [];
    let studioMicSamples = 0;

    async function toggleStudioPcMic() {
        const btn = document.getElementById('btnStudioPcMic');
        if (studioPcMicActive) {
            studioPcMicActive = false;
            if (studioAudioProc) {
                try { studioAudioProc.disconnect(); } catch (e) {}
                studioAudioProc = null;
            }
            if (studioMicStream) {
                studioMicStream.getTracks().forEach((t) => t.stop());
                studioMicStream = null;
            }
            ytTelemetryState.localPcLevelPct = 0;
            ytTelemetryState.localPcPeakPct = 0;
            ytTelemetryState.localPcDb = -60.0;
            if (btn) {
                btn.innerText = '🎙️ PC 마이크 켜기';
                btn.classList.remove('active');
            }
            toast('🔇 PC 마이크 음성 송출이 꺼졌습니다.');
            syncYouTubeDirectStatus();
            return;
        }
        if (!navigator.mediaDevices || typeof navigator.mediaDevices.getUserMedia !== 'function') {
            toast('현재 브라우저에서 마이크 접근을 지원하지 않습니다.');
            return;
        }
        try {
            studioMicStream = await navigator.mediaDevices.getUserMedia({
                audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: { ideal: 1 }, sampleRate: { ideal: 48000 } },
                video: false
            });
            const AudioCtx = global.AudioContext || global.webkitAudioContext;
            if (!studioAudioCtx) studioAudioCtx = new AudioCtx({ sampleRate: 48000 });
            if (studioAudioCtx.state === 'suspended') await studioAudioCtx.resume();

            const src = studioAudioCtx.createMediaStreamSource(studioMicStream);
            studioAudioProc = studioAudioCtx.createScriptProcessor(2048, 1, 1);
            const zeroGain = studioAudioCtx.createGain();
            zeroGain.gain.value = 0;

            const flushStudioMic = () => {
                if (studioMicSendInFlight || studioMicChunks.length === 0) return;
                studioMicSendInFlight = true;
                const mySeq = ++studioMicSeq;
                const chunks = studioMicChunks;
                const total = studioMicSamples;
                studioMicChunks = [];
                studioMicSamples = 0;
                const merged = new Int16Array(total);
                let off = 0;
                for (const c of chunks) { merged.set(c, off); off += c.length; }
                const payload = total > 24000 ? merged.subarray(total - 24000) : merged;
                const hdrs = { 'Content-Type': 'application/octet-stream' };
                const csrf = getObsCsrfToken();
                if (csrf) hdrs['X-CSRF-Token'] = csrf;
                fetch(resolveCameraUrl(`/api/camera/audio?sr=48000&src=pc&seq=${mySeq}`), {
                    method: 'POST',
                    credentials: 'same-origin',
                    headers: hdrs,
                    body: new Uint8Array(payload.buffer, payload.byteOffset, payload.byteLength)
                }).catch(() => {}).finally(() => {
                    studioMicSendInFlight = false;
                    if (studioMicSamples >= 1920) flushStudioMic();
                });
            };

            studioAudioProc.onaudioprocess = (ev) => {
                if (!studioPcMicActive) return;
                const input = ev.inputBuffer.getChannelData(0);
                const inLen = input.length;
                if (!inLen) return;
                const pcm16 = new Int16Array(inLen);
                let sqSum = 0, pk = 0;
                for (let i = 0; i < inLen; i++) {
                    const s = Math.max(-0.98, Math.min(0.98, input[i] * 1.05));
                    const val = s < 0 ? Math.round(s * 0x8000) : Math.round(s * 0x7FFF);
                    pcm16[i] = val;
                    const av = Math.abs(val);
                    if (av > pk) pk = av;
                    sqSum += av * av;
                }
                const rms = Math.sqrt(sqSum / inLen);
                if (pk <= 16 && rms <= 12) {
                    ytTelemetryState.localPcLevelPct = 0;
                    ytTelemetryState.localPcPeakPct = 0;
                    ytTelemetryState.localPcDb = -60.0;
                } else {
                    const dbRms = Math.max(-60, Math.min(0, 20 * Math.log10(Math.max(1, rms) / 32768)));
                    const dbPk = Math.max(-60, Math.min(0, 20 * Math.log10(Math.max(1, pk) / 32768)));
                    const effDb = Math.max(-55, Math.min(0, Math.max(dbRms + 6, dbPk)));
                    ytTelemetryState.localPcLevelPct = Math.max(0, Math.min(100, ((effDb + 55) / 55) * 100));
                    ytTelemetryState.localPcPeakPct = Math.max(0, Math.min(100, ((Math.max(-55, dbPk) + 55) / 55) * 100));
                    ytTelemetryState.localPcDb = Number(effDb.toFixed(2));
                }
                ytTelemetryState.lastLocalPcTs = performance.now();
                studioMicChunks.push(pcm16);
                studioMicSamples += pcm16.length;
                if (studioMicSamples >= 1920 && !studioMicSendInFlight) flushStudioMic();
            };

            src.connect(studioAudioProc);
            studioAudioProc.connect(zeroGain);
            zeroGain.connect(studioAudioCtx.destination);
            studioPcMicActive = true;
            if (btn) {
                btn.innerText = '🔴 PC 마이크 송출 중';
                btn.classList.add('active');
            }
            toast('🎙️ PC 마이크 음성(48kHz) 송출이 시작되었습니다.');
            syncYouTubeDirectStatus();
        } catch (err) {
            toast('PC 마이크 권한을 확인해 주세요: ' + err.message);
        }
    }

    let extAudioCtx = null;
    let extAudioProc = null;
    let extAudioSendInFlight = false;
    let extAudioSeq = 0;
    let extAudioChunks = [];
    let extAudioSamples = 0;

    async function connectExternalAudioStreamToRtmp(mediaStream, sourceLabel = 'VDO.Ninja 오디오', sourceType = 'mobile') {
        try {
            if (!mediaStream || !mediaStream.getAudioTracks || mediaStream.getAudioTracks().length === 0) return;
            if (extAudioProc) {
                try { extAudioProc.disconnect(); } catch (e) {}
                extAudioProc = null;
            }
            const AudioCtx = global.AudioContext || global.webkitAudioContext;
            if (!extAudioCtx) extAudioCtx = new AudioCtx({ sampleRate: 48000 });
            if (extAudioCtx.state === 'suspended') await extAudioCtx.resume();
            const src = extAudioCtx.createMediaStreamSource(mediaStream);
            extAudioProc = extAudioCtx.createScriptProcessor(2048, 1, 1);
            const zeroGain = extAudioCtx.createGain();
            zeroGain.gain.value = 0;
            const effSrc = (sourceType === 'pc') ? 'pc' : 'mobile';
            const effSub = (effSrc === 'mobile') ? 'webrtc_mobile' : 'pc_mic';
            const flushExtAudio = () => {
                if (extAudioSendInFlight || extAudioChunks.length === 0) return;
                extAudioSendInFlight = true;
                const mySeq = ++extAudioSeq;
                const chunks = extAudioChunks;
                const total = extAudioSamples;
                extAudioChunks = [];
                extAudioSamples = 0;
                const merged = new Int16Array(total);
                let off = 0;
                for (const c of chunks) { merged.set(c, off); off += c.length; }
                const payload = total > 24000 ? merged.subarray(total - 24000) : merged;
                const hdrs = { 'Content-Type': 'application/octet-stream' };
                const csrf = getObsCsrfToken();
                if (csrf) hdrs['X-CSRF-Token'] = csrf;
                fetch(resolveCameraUrl(`/api/camera/audio?sr=48000&src=${effSrc}&subsrc=${effSub}&seq=${mySeq}`), {
                    method: 'POST',
                    credentials: 'same-origin',
                    headers: hdrs,
                    body: new Uint8Array(payload.buffer, payload.byteOffset, payload.byteLength)
                }).catch(() => {}).finally(() => {
                    extAudioSendInFlight = false;
                    if (extAudioSamples >= 1920) flushExtAudio();
                });
            };
            extAudioProc.onaudioprocess = (ev) => {
                if (!mediaStream.active) return;
                const input = ev.inputBuffer.getChannelData(0);
                const pcm16 = new Int16Array(input.length);
                for (let i = 0; i < input.length; i++) {
                    const s = Math.max(-0.98, Math.min(0.98, input[i] * 1.05));
                    pcm16[i] = s < 0 ? Math.round(s * 0x8000) : Math.round(s * 0x7FFF);
                }
                extAudioChunks.push(pcm16);
                extAudioSamples += pcm16.length;
                if (extAudioSamples >= 1920 && !extAudioSendInFlight) flushExtAudio();
            };
            src.connect(extAudioProc);
            extAudioProc.connect(zeroGain);
            zeroGain.connect(extAudioCtx.destination);
            toast(`🔊 ${sourceLabel} 오디오가 연결되었습니다.`);
        } catch (e) {}
    }

    let phoneAudioMonitorEnabled = false;
    let phoneAudioMonitorVolPct = 100;
    let phoneMonitorAudioCtx = null;
    let phoneMonitorGainNode = null;
    let phoneMonitorLastSeq = 0;
    let phoneMonitorNextPlayTime = 0;
    let phoneMonitorInFlight = false;
    let phoneMonitorLastSample = 0;
    let phoneMonitorTimer = null;

    function ensurePhoneMonitorAudioContext() {
        try {
            const AudioCtx = global.AudioContext || global.webkitAudioContext;
            if (!AudioCtx) return null;
            if (!phoneMonitorAudioCtx) {
                phoneMonitorAudioCtx = new AudioCtx({ sampleRate: 48000 });
                phoneMonitorGainNode = phoneMonitorAudioCtx.createGain();
                phoneMonitorGainNode.gain.value = phoneAudioMonitorEnabled ? (phoneAudioMonitorVolPct / 100.0) : 0;
                phoneMonitorGainNode.connect(phoneMonitorAudioCtx.destination);
                phoneMonitorAudioCtx.onstatechange = () => updatePhoneAudioMonitorUi();
            }
            if (phoneMonitorAudioCtx.state === 'suspended' && phoneAudioMonitorEnabled) {
                phoneMonitorAudioCtx.resume().then(() => updatePhoneAudioMonitorUi()).catch(() => {});
            }
            return phoneMonitorAudioCtx;
        } catch (e) {
            return null;
        }
    }

    function updatePhoneAudioMonitorUi() {
        const quickBtn = document.getElementById('btnQuickPhoneAudioMonitor');
        const subBtn = document.getElementById('btnSubtabPhoneAudioMonitor');
        const stateTxt = document.getElementById('phoneAudioMonitorStateText');
        const volSlider = document.getElementById('phoneAudioMonitorVolSlider');
        const volVal = document.getElementById('phoneAudioMonitorVolVal');

        if (volSlider && Number(volSlider.value) !== phoneAudioMonitorVolPct) volSlider.value = phoneAudioMonitorVolPct;
        if (volVal) volVal.innerText = phoneAudioMonitorVolPct + '%';
        if (phoneMonitorGainNode && phoneMonitorAudioCtx) {
            phoneMonitorGainNode.gain.setValueAtTime(phoneAudioMonitorEnabled ? (phoneAudioMonitorVolPct / 100.0) : 0.0, phoneMonitorAudioCtx.currentTime);
        }

        const isSuspended = phoneAudioMonitorEnabled && phoneMonitorAudioCtx && phoneMonitorAudioCtx.state === 'suspended';
        if (quickBtn) {
            if (!phoneAudioMonitorEnabled) {
                quickBtn.innerText = '🔇 폰 음성 듣기 꺼짐';
                quickBtn.style.color = '#475569';
                quickBtn.style.background = '#ffffff';
                quickBtn.style.borderColor = '#cbd5e1';
            } else if (isSuspended) {
                quickBtn.innerText = '🔊 클릭하여 듣기 시작';
                quickBtn.style.color = '#b45309';
                quickBtn.style.background = '#fffbeb';
                quickBtn.style.borderColor = '#f59e0b';
            } else {
                quickBtn.innerText = `🔊 폰 음성 듣기 (${phoneAudioMonitorVolPct}%)`;
                quickBtn.style.color = '#047857';
                quickBtn.style.background = '#ecfdf5';
                quickBtn.style.borderColor = '#10b981';
            }
        }
        if (subBtn) {
            subBtn.innerText = !phoneAudioMonitorEnabled ? '🔇 듣기 켜기 (꺼짐)' : (isSuspended ? '🔊 클릭하여 출력 시작' : '🔊 폰 음성 듣기 중');
            subBtn.classList.toggle('active', phoneAudioMonitorEnabled && !isSuspended);
        }
        if (stateTxt) {
            stateTxt.innerText = !phoneAudioMonitorEnabled
                ? '하울링 방지를 위해 기본 꺼져 있습니다. (이어폰 착용 시 켜세요)'
                : (isSuspended ? '화면을 한 번 클릭하면 폰 음성이 들립니다.' : `🟢 스마트폰 마이크 음성을 PC에서 듣는 중 (${phoneAudioMonitorVolPct}%)`);
        }
    }

    async function togglePhoneAudioMonitor() {
        const ctx = ensurePhoneMonitorAudioContext();
        if (phoneAudioMonitorEnabled && ctx && ctx.state === 'suspended') {
            try { await ctx.resume(); } catch (e) {}
            phoneMonitorLastSeq = 0;
            updatePhoneAudioMonitorUi();
            toast('🔊 스마트폰 음성 듣기가 활성화되었습니다.');
            return;
        }
        phoneAudioMonitorEnabled = !phoneAudioMonitorEnabled;
        try { localStorage.setItem(tKey('obs_phone_audio_monitor_v2_enabled'), phoneAudioMonitorEnabled ? '1' : '0'); } catch (e) {}
        if (phoneAudioMonitorEnabled) {
            if (!phoneMonitorTimer) phoneMonitorTimer = setInterval(pollPhoneMonitorAudioTick, 30);
            if (ctx && ctx.state === 'suspended') {
                try { await ctx.resume(); } catch (e) {}
            }
            phoneMonitorLastSeq = 0;
            phoneMonitorNextPlayTime = 0;
            toast('🔊 스마트폰 음성 실시간 듣기가 켜졌습니다.');
        } else {
            if (phoneMonitorTimer) {
                clearInterval(phoneMonitorTimer);
                phoneMonitorTimer = null;
            }
            toast('🔇 스마트폰 음성 PC 듣기가 꺼졌습니다.');
        }
        updatePhoneAudioMonitorUi();
        syncChannel.postMessage({ type: 'PHONE_AUDIO_MONITOR_SYNC', enabled: phoneAudioMonitorEnabled, volumePct: phoneAudioMonitorVolPct });
    }

    function onPhoneAudioMonitorVolInput(val) {
        phoneAudioMonitorVolPct = Math.max(0, Math.min(200, parseInt(val || '100', 10) || 0));
        try { localStorage.setItem(tKey('obs_phone_audio_monitor_vol'), String(phoneAudioMonitorVolPct)); } catch (e) {}
        ensurePhoneMonitorAudioContext();
        updatePhoneAudioMonitorUi();
        syncChannel.postMessage({ type: 'PHONE_AUDIO_MONITOR_SYNC', enabled: phoneAudioMonitorEnabled, volumePct: phoneAudioMonitorVolPct });
    }

    async function pollPhoneMonitorAudioTick() {
        if (!phoneAudioMonitorEnabled || phoneAudioMonitorVolPct <= 0 || phoneMonitorInFlight) return;
        const ctx = ensurePhoneMonitorAudioContext();
        if (!ctx || ctx.state !== 'running') return;
        phoneMonitorInFlight = true;
        const audioCtrl = (typeof AbortController !== 'undefined') ? new AbortController() : null;
        const audioTimer = audioCtrl ? setTimeout(() => { try { audioCtrl.abort(); } catch (e) {} }, 2000) : null;
        try {
            const res = await fetch(resolveCameraUrl(`/api/camera/audio/pull?after_seq=${phoneMonitorLastSeq}&v=2`), {
                cache: 'no-store',
                signal: audioCtrl ? audioCtrl.signal : undefined
            });
            if (audioTimer) clearTimeout(audioTimer);
            if (!res.ok) return;
            const seqHdr = parseInt(res.headers.get('X-Audio-Seq') || '0', 10);
            if (seqHdr > 0) phoneMonitorLastSeq = seqHdr;
            const buf = await res.arrayBuffer();
            if (!buf || buf.byteLength < 4) return;
            const sampleRateHdr = parseInt(res.headers.get('X-Audio-Sample-Rate') || '48000', 10) || 48000;
            const sampleCount = buf.byteLength >> 1;
            const pcm16 = new Int16Array(buf, 0, sampleCount);
            const audioBuf = ctx.createBuffer(1, sampleCount, sampleRateHdr);
            const chData = audioBuf.getChannelData(0);
            for (let i = 0; i < sampleCount; i++) chData[i] = pcm16[i] / 32768.0;

            const now = ctx.currentTime;
            let resetQueue = false;
            if (phoneMonitorNextPlayTime <= 0 || (now - phoneMonitorNextPlayTime) > 0.60) {
                phoneMonitorNextPlayTime = now + 0.24;
                resetQueue = true;
            } else if (phoneMonitorNextPlayTime < now) {
                phoneMonitorNextPlayTime = now + 0.012;
            } else if (phoneMonitorNextPlayTime > now + 1.20) {
                phoneMonitorNextPlayTime = now + 0.28;
                resetQueue = true;
            }
            const fadeLen = Math.min(48, sampleCount);
            const startVal = resetQueue ? 0.0 : phoneMonitorLastSample;
            for (let i = 0; i < fadeLen; i++) {
                const w = (i + 1) / fadeLen;
                chData[i] = startVal * (1.0 - w) + chData[i] * w;
            }
            if (sampleCount > 0) phoneMonitorLastSample = chData[sampleCount - 1];
            const src = ctx.createBufferSource();
            src.buffer = audioBuf;
            src.connect(phoneMonitorGainNode);
            src.start(phoneMonitorNextPlayTime);
            phoneMonitorNextPlayTime += audioBuf.duration;
        } catch (e) {
        } finally {
            if (audioTimer) clearTimeout(audioTimer);
            phoneMonitorInFlight = false;
        }
    }

    function initPhoneAudioMonitor() {
        if (isSubWindowRole()) {
            phoneAudioMonitorEnabled = false;
            updatePhoneAudioMonitorUi();
            return;
        }
        try {
            const savedEn = localStorage.getItem(tKey('obs_phone_audio_monitor_v2_enabled'));
            phoneAudioMonitorEnabled = (savedEn === '1');
            const savedVol = localStorage.getItem(tKey('obs_phone_audio_monitor_vol'));
            if (savedVol !== null) {
                const parsedV = parseInt(savedVol, 10);
                if (!isNaN(parsedV)) phoneAudioMonitorVolPct = Math.max(0, Math.min(200, parsedV));
            }
        } catch (e) {}
        ensurePhoneMonitorAudioContext();
        updatePhoneAudioMonitorUi();
        const unlockAudioOnGesture = () => {
            if (phoneMonitorAudioCtx && phoneMonitorAudioCtx.state === 'suspended' && phoneAudioMonitorEnabled) {
                phoneMonitorAudioCtx.resume().then(() => {
                    phoneMonitorLastSeq = 0;
                    updatePhoneAudioMonitorUi();
                }).catch(() => {});
            }
        };
        ['pointerdown', 'click', 'touchstart', 'keydown'].forEach((evt) => {
            global.addEventListener(evt, unlockAudioOnGesture, { passive: true });
        });
        if (phoneAudioMonitorEnabled && !phoneMonitorTimer) {
            phoneMonitorTimer = setInterval(pollPhoneMonitorAudioTick, 30);
        }
    }

    // ------------------------------------------------------------------
    // 14. 실시간 음파 분석기 (Scope)
    // ------------------------------------------------------------------
    const SCOPE_SR = 48000;
    const SCOPE_FFT_N = 4096;
    const SCOPE_TAPS = ['raw', 'dsp', 'out'];
    const SCOPE_COLORS = { raw: '#22d3ee', dsp: '#facc15', out: '#f472b6' };
    const SCOPE_LABELS = { raw: '① 원음', dsp: '② 보정후', out: '③ 송출' };
    const SCOPE_ZOOMS = [
        { k: 1, ms: 200, label: '🔍 ×1' },
        { k: 10, ms: 20, label: '🔍 ×10' },
        { k: 100, ms: 5, label: '🔍 ×100' }
    ];
    let scopeTap = 'raw';
    let scopeRunning = false;
    let scopePaused = false;
    let scopeZoomIdx = 0;
    let scopeBypass = false;
    let scopeTimer = null;
    let scopeInFlight = false;
    let scopeHann = null;

    function scopeFft(re, im) {
        const n = re.length;
        for (let i = 1, j = 0; i < n; i++) {
            let bit = n >> 1;
            for (; j & bit; bit >>= 1) j ^= bit;
            j ^= bit;
            if (i < j) {
                let t = re[i]; re[i] = re[j]; re[j] = t;
                t = im[i]; im[i] = im[j]; im[j] = t;
            }
        }
        for (let len = 2; len <= n; len <<= 1) {
            const ang = -2 * Math.PI / len;
            const wr = Math.cos(ang), wi = Math.sin(ang);
            for (let i = 0; i < n; i += len) {
                let cr = 1, ci = 0;
                for (let k = 0; k < len / 2; k++) {
                    const a = i + k, b = a + len / 2;
                    const xr = re[b] * cr - im[b] * ci;
                    const xi = re[b] * ci + im[b] * cr;
                    re[b] = re[a] - xr; im[b] = im[a] - xi;
                    re[a] += xr; im[a] += xi;
                    const ncr = cr * wr - ci * wi;
                    ci = cr * wi + ci * wr; cr = ncr;
                }
            }
        }
    }

    function scopeSpectrumDb(pcm) {
        const N = SCOPE_FFT_N;
        if (!scopeHann) {
            scopeHann = new Float32Array(N);
            for (let i = 0; i < N; i++) scopeHann[i] = 0.5 - 0.5 * Math.cos(2 * Math.PI * i / (N - 1));
        }
        const re = new Float64Array(N), im = new Float64Array(N);
        const off = Math.max(0, pcm.length - N);
        for (let i = 0; i < N; i++) {
            const v = (off + i < pcm.length) ? pcm[off + i] : 0;
            re[i] = (v / 32768) * scopeHann[i];
        }
        scopeFft(re, im);
        const out = new Float32Array(N / 2);
        for (let k = 0; k < N / 2; k++) {
            const mag = Math.sqrt(re[k] * re[k] + im[k] * im[k]) / (N / 4);
            out[k] = 20 * Math.log10(mag + 1e-12);
        }
        return out;
    }

    function scopeDrawWave(data) {
        const cv = document.getElementById('scopeWave');
        if (!cv) return;
        const ctx = cv.getContext('2d');
        const W = cv.width, H = cv.height;
        ctx.fillStyle = '#020617';
        ctx.fillRect(0, 0, W, H);
        ctx.strokeStyle = 'rgba(255,255,255,0.12)';
        ctx.beginPath(); ctx.moveTo(0, H / 2); ctx.lineTo(W, H / 2); ctx.stroke();
        const z = SCOPE_ZOOMS[scopeZoomIdx];
        const nShow = Math.round(SCOPE_SR * z.ms / 1000);
        const taps = scopeTap === 'all' ? SCOPE_TAPS : [scopeTap];
        for (const t of taps) {
            const pcm = data[t];
            if (!pcm || !pcm.length) continue;
            const seg = pcm.subarray(Math.max(0, pcm.length - nShow));
            const yOf = (v) => H / 2 - Math.max(-1, Math.min(1, (v / 32768) * z.k)) * (H / 2 - 2);
            ctx.strokeStyle = SCOPE_COLORS[t];
            ctx.lineWidth = 1;
            ctx.beginPath();
            const spp = seg.length / W;
            for (let x = 0; x < W; x++) {
                const idx = Math.min(seg.length - 1, Math.floor(x * spp));
                const y = yOf(seg[idx]);
                if (x === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
            }
            ctx.stroke();
        }
    }

    function scopeDrawSpec(specs) {
        const cv = document.getElementById('scopeSpec');
        if (!cv) return;
        const ctx = cv.getContext('2d');
        const W = cv.width, H = cv.height;
        ctx.fillStyle = '#020617';
        ctx.fillRect(0, 0, W, H);
        const taps = scopeTap === 'all' ? SCOPE_TAPS : [scopeTap];
        for (const t of taps) {
            const sp = specs[t];
            if (!sp) continue;
            ctx.strokeStyle = SCOPE_COLORS[t];
            ctx.beginPath();
            for (let x = 0; x < W; x++) {
                const k = Math.min(sp.length - 1, Math.floor((x / W) * (sp.length / 2)));
                const y = H - ((sp[k] + 130) / 120) * H;
                if (x === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
            }
            ctx.stroke();
        }
    }

    async function scopeTick() {
        if (!scopeRunning || scopePaused || scopeInFlight) return;
        scopeInFlight = true;
        try {
            const data = {};
            await Promise.all(SCOPE_TAPS.map(async (t) => {
                const res = await fetch(obsUrl(`/api/audio/scope?tap=${t}&ms=200`), { cache: 'no-store' });
                if (!res.ok) return;
                if (t === 'raw') scopeBypass = res.headers.get('X-Dsp-Bypass') === '1';
                const buf = await res.arrayBuffer();
                data[t] = new Int16Array(buf, 0, buf.byteLength >> 1);
            }));
            const specs = {};
            for (const t of SCOPE_TAPS) {
                if (data[t] && data[t].length >= 512) specs[t] = scopeSpectrumDb(data[t]);
            }
            scopeDrawWave(data);
            scopeDrawSpec(specs);
            const st = document.getElementById('scopeStatus');
            const have = SCOPE_TAPS.filter((t) => data[t] && data[t].length).map((t) => SCOPE_LABELS[t]).join(' ');
            if (st) st.innerText = have ? `수신 중: ${have}` : '데이터 대기 중';
            scopeUpdateBypassBtn();
        } catch (e) {
        } finally {
            scopeInFlight = false;
        }
    }

    function scopeSetTap(t) {
        scopeTap = t;
        document.querySelectorAll('.scope-tap-btn').forEach((b) => b.classList.toggle('active', b.dataset.tap === t));
        if (!scopeRunning) scopeToggleRun();
    }

    function scopeToggleRun() {
        scopeRunning = !scopeRunning;
        const btn = document.getElementById('scopeRunBtn');
        if (btn) btn.innerText = scopeRunning ? '⏹ 분석 중지' : '▶ 분석 시작';
        if (scopeRunning) {
            scopePaused = false;
            const pb = document.getElementById('scopePauseBtn');
            if (pb) pb.innerText = '⏸ 정지';
            if (!scopeTimer) scopeTimer = setInterval(scopeTick, 125);
            scopeTick();
        } else if (scopeTimer) {
            clearInterval(scopeTimer);
            scopeTimer = null;
            const st = document.getElementById('scopeStatus');
            if (st) st.innerText = '중지됨';
        }
    }

    function scopeTogglePause() {
        scopePaused = !scopePaused;
        const pb = document.getElementById('scopePauseBtn');
        if (pb) pb.innerText = scopePaused ? '▶ 재개' : '⏸ 정지';
    }

    function scopeCycleZoom() {
        scopeZoomIdx = (scopeZoomIdx + 1) % SCOPE_ZOOMS.length;
        const zb = document.getElementById('scopeZoomBtn');
        if (zb) zb.innerText = SCOPE_ZOOMS[scopeZoomIdx].label;
    }

    function scopeUpdateBypassBtn() {
        const b = document.getElementById('scopeBypassBtn');
        if (!b) return;
        b.innerText = scopeBypass ? '🔀 보정 우회 켜짐' : '🔀 보정 우회 꺼짐';
    }

    async function scopeToggleBypass() {
        try {
            const { ok, data: d } = await safeFetchJson('/api/audio/dsp-bypass', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ enabled: !scopeBypass })
            });
            if (!ok) return;
            scopeBypass = !!d.enabled;
            scopeUpdateBypassBtn();
            toast(scopeBypass ? '🔀 보정 우회가 켜졌습니다.' : '🔀 보정 우회가 꺼졌습니다.');
        } catch (e) {}
    }

    async function scopeSaveSnapshot() {
        const box = document.getElementById('scopeSnapshotBox');
        try {
            const { ok, data: d } = await safeFetchJson(obsUrl('/api/audio/scope/snapshot'), { method: 'POST' });
            if (!ok || d.status !== 'ok') throw new Error(d.message || '실패');
            const links = (d.files || []).map((f) => `<a href="${escapeStudioHtml(obsUrl(`/api/audio/scope/snapshot/${encodeURIComponent(f.file)}`))}" style="color:${escapeStudioHtml(SCOPE_COLORS[f.tap] || '#38bdf8')}; margin-right:8px;">${escapeStudioHtml(SCOPE_LABELS[f.tap] || f.tap)} ${Number(f.seconds || 0)}s</a>`).join('');
            if (box) box.innerHTML = `💾 저장 완료: ${links}`;
            toast('💾 10초 WAV 스냅샷이 저장되었습니다.');
        } catch (e) {
            if (box) box.innerText = '⚠️ 스냅샷 저장 실패: ' + e.message;
        }
    }

    async function initAudioScope() {
        document.querySelectorAll('.scope-tap-btn').forEach((b) => b.classList.toggle('active', b.dataset.tap === scopeTap));
        try {
            const { ok, data: d } = await safeFetchJson('/api/audio/dsp-bypass');
            if (ok) {
                scopeBypass = !!d.enabled;
            }
        } catch (e) {}
        scopeUpdateBypassBtn();
    }

    // ------------------------------------------------------------------
    // 15. VDO.Ninja 무선 카메라 모달
    // ------------------------------------------------------------------
    let vdoNinjaConfig = { stream_id: '', embed_active: false, push_url: '', view_url: '' };
    let vdoReceiverWin = null;
    let vdoNinjaSyncInFlight = false;

    async function loadVdoNinjaConfig() {
        if (vdoNinjaSyncInFlight) return;
        vdoNinjaSyncInFlight = true;
        try {
            const { ok, data } = await safeFetchJson('/api/overlay/vdo-ninja', { timeoutMs: 5000 });
            if (!ok) return;
            vdoNinjaConfig = data;
            updateVdoNinjaUi();
        } catch (e) {} finally {
            vdoNinjaSyncInFlight = false;
        }
    }

    function updateVdoNinjaUi() {
        const idInput = document.getElementById('vdoStreamIdInput');
        const pushTxt = document.getElementById('vdoPushUrlText');
        const qrImg = document.getElementById('vdoPushQrImg') || document.getElementById('vdoQrImg');
        const badge = document.getElementById('vdoNinjaStatusBadge');
        const embedBtn = document.getElementById('btnVdoEmbedToggle');
        const monIframe = document.getElementById('monitorVdoIframe');

        if (idInput && vdoNinjaConfig.stream_id) idInput.value = vdoNinjaConfig.stream_id;
        const effectiveId = vdoNinjaConfig.stream_id || (idInput && idInput.value ? idInput.value.trim() : 'livecam_1324');
        const audioMode = vdoNinjaConfig.audio_mode || 'music_raw';
        const defaultPushUrl = audioMode === 'voice_clean'
            ? `https://vdo.ninja/?push=${encodeURIComponent(effectiveId)}&autostart&quality=0&audiodevice=1&proaudio=1`
            : `https://vdo.ninja/?push=${encodeURIComponent(effectiveId)}&autostart&quality=0&audiodevice=1&proaudio=1&denoise=0&echocancellation=0&autogain=0&stereo=1`;
        const effectivePushUrl = vdoNinjaConfig.push_url || defaultPushUrl;

        const btnMusicRaw = document.getElementById('btnVdoModeMusicRaw');
        const btnVoiceClean = document.getElementById('btnVdoModeVoiceClean');
        if (btnMusicRaw && btnVoiceClean) {
            btnMusicRaw.classList.toggle('active', audioMode !== 'voice_clean');
            btnVoiceClean.classList.toggle('active', audioMode === 'voice_clean');
        }
        if (pushTxt && effectivePushUrl) {
            pushTxt.value = effectivePushUrl;
            pushTxt.innerText = effectivePushUrl;
        }
        if (qrImg && effectivePushUrl) {
            if (!qrImg.dataset || qrImg.dataset.lastPushUrl !== effectivePushUrl) {
                qrImg.src = `https://api.qrserver.com/v1/create-qr-code/?size=220x220&data=${encodeURIComponent(effectivePushUrl)}`;
                if (qrImg.dataset) qrImg.dataset.lastPushUrl = effectivePushUrl;
            }
        }
        if (badge) {
            const isCapturing = !!(screenStream && screenStream.active);
            const rcv = vdoNinjaConfig.receiver || {};
            if (rcv.connected || isCapturing || vdoNinjaConfig.embed_active) {
                badge.style.display = 'inline-flex';
                badge.innerText = rcv.connected ? `🥷 VDO.Ninja 연동 중 (${rcv.video_width || 1080}x${rcv.video_height || 1920})` : '🥷 VDO.Ninja 연동 중';
            } else {
                badge.style.display = 'none';
            }
        }
        const rcvPill = document.getElementById('vdoReceiverStatusPill');
        if (rcvPill) {
            const rcv = vdoNinjaConfig.receiver || {};
            rcvPill.innerText = rcv.connected ? `🟢 수신 중 (${rcv.video_width || 0}x${rcv.video_height || 0})` : (rcv.status_text || '🔌 자동 수신 대기 중');
        }
        if (!isSubWindowRole() && vdoNinjaConfig.receiver && vdoNinjaConfig.receiver.connected) {
            userManuallyDisabledMobileCam = false;
            if (!isMobileActive && !webcamStream && !screenStream) setMobileCamState(true, true, true);
            else if (isMobileActive && currentBgMode === 'transparent') changeBgMode('screen');
        }
        if (embedBtn) {
            embedBtn.innerText = vdoNinjaConfig.embed_active ? '🟢 원본 뷰어 표시 중 (해제)' : '📺 원본 뷰어 직접 띄우기';
            embedBtn.classList.toggle('active', !!vdoNinjaConfig.embed_active);
        }
        if (monIframe) {
            if (vdoNinjaConfig.embed_active && vdoNinjaConfig.view_url && !(screenStream && screenStream.active)) {
                if (monIframe.src !== vdoNinjaConfig.view_url) monIframe.src = vdoNinjaConfig.view_url;
                monIframe.style.zIndex = '3';
                monIframe.style.display = 'block';
            } else {
                monIframe.style.display = 'none';
                if (!vdoNinjaConfig.embed_active) monIframe.src = '';
            }
        }
    }

    async function connectVdoToBuiltInObs() {
        const idInput = document.getElementById('vdoStreamIdInput');
        const streamId = (idInput && idInput.value ? idInput.value.trim() : vdoNinjaConfig.stream_id) || 'livecam_1324';
        try {
            userManuallyDisabledMobileCam = false;
            setMobileCamState(true, true);
            changeBgMode('screen');
            const { ok, data } = await safeFetchJson('/api/overlay/vdo-ninja', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ stream_id: streamId, embed_active: vdoNinjaConfig.embed_active, reconnect: true })
            });
            if (ok && data.status === 'ok') {
                vdoNinjaConfig = data;
                updateVdoNinjaUi();
            }
            closeVdoNinjaModal();
            toast('⚡ 스튜디오 화면에 VDO.Ninja 카메라가 연동되었습니다.');
        } catch (e) {}
    }

    async function openVdoNinjaModal() {
        await loadVdoNinjaConfig();
        const modal = document.getElementById('vdoNinjaModal');
        if (modal) modal.style.display = 'flex';
    }

    function closeVdoNinjaModal() {
        const modal = document.getElementById('vdoNinjaModal');
        if (modal) modal.style.display = 'none';
    }

    async function generateNewVdoStreamId() {
        const newId = 'livecam_' + Math.random().toString(36).substring(2, 8);
        const idInput = document.getElementById('vdoStreamIdInput');
        if (idInput) idInput.value = newId;
        await saveVdoNinjaConfig();
    }

    async function setVdoAudioMode(mode) {
        vdoNinjaConfig.audio_mode = (mode === 'voice_clean') ? 'voice_clean' : 'music_raw';
        await saveVdoNinjaConfig(false);
        toast(vdoNinjaConfig.audio_mode === 'music_raw' ? '🎵 음악·원음 고감도 모드가 적용되었습니다.' : '🗣️ 근접 목소리 모드가 적용되었습니다.');
    }

    async function saveVdoNinjaConfig(showMsg = true) {
        const idInput = document.getElementById('vdoStreamIdInput');
        const streamId = (idInput ? idInput.value : '').trim();
        if (!streamId) {
            toast('VDO.Ninja 스트림 ID를 입력해 주세요.');
            return;
        }
        try {
            const { ok, data } = await safeFetchJson('/api/overlay/vdo-ninja', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    stream_id: streamId,
                    embed_active: vdoNinjaConfig.embed_active,
                    audio_mode: vdoNinjaConfig.audio_mode || 'music_raw'
                })
            });
            if (ok && data.status === 'ok') {
                vdoNinjaConfig = data;
                updateVdoNinjaUi();
                syncChannel.postMessage({ type: 'VDO_NINJA_EMBED', embed_active: vdoNinjaConfig.embed_active, view_url: vdoNinjaConfig.view_url });
                if (showMsg) toast(`🥷 VDO.Ninja 스트림 ID(${vdoNinjaConfig.stream_id})가 적용되었습니다.`);
            }
        } catch (e) {}
    }

    function copyVdoPushUrl() {
        if (!vdoNinjaConfig.push_url || !navigator.clipboard) return;
        navigator.clipboard.writeText(vdoNinjaConfig.push_url).then(() => {
            toast('📋 VDO.Ninja 스마트폰 연결 주소가 복사되었습니다.');
        }).catch(() => {});
    }

    function openVdoNinjaReceiverWindow() {
        if (!vdoNinjaConfig.view_url) return;
        vdoReceiverWin = global.open(vdoNinjaConfig.view_url, 'VdoNinjaReceiverWindow', 'width=540,height=960,menubar=no,toolbar=no,location=no,status=no');
    }

    async function startVdoNinjaCapture() {
        closeVdoNinjaModal();
        if (!vdoReceiverWin || vdoReceiverWin.closed) {
            openVdoNinjaReceiverWindow();
            await new Promise((r) => setTimeout(r, 700));
        }
        await startScreenShare();
        updateVdoNinjaUi();
    }

    async function toggleVdoNinjaEmbed() {
        try {
            const nextActive = !vdoNinjaConfig.embed_active;
            const { ok, data } = await safeFetchJson('/api/overlay/vdo-ninja', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ stream_id: vdoNinjaConfig.stream_id, embed_active: nextActive })
            });
            if (ok && data.status === 'ok') {
                vdoNinjaConfig = data;
                if (nextActive) changeBgMode('screen');
                updateVdoNinjaUi();
                syncChannel.postMessage({ type: 'VDO_NINJA_EMBED', embed_active: vdoNinjaConfig.embed_active, view_url: vdoNinjaConfig.view_url });
                const overlayIframe = document.getElementById('overlayIframe');
                if (overlayIframe && overlayIframe.contentWindow) {
                    overlayIframe.contentWindow.postMessage({ type: 'VDO_NINJA_EMBED', embed_active: vdoNinjaConfig.embed_active, view_url: vdoNinjaConfig.view_url }, '*');
                }
                toast(nextActive ? '🟢 원본 뷰어가 표시됩니다.' : '⚪ 원본 뷰어 표시가 해제되었습니다.');
            }
        } catch (e) {}
    }

    // ------------------------------------------------------------------
    // 16. 호스트 모니터 제어 & 클라우드 쇼핑몰 연동 모달
    // ------------------------------------------------------------------
    async function onHostMonitorControlChange() {
        const hostMirrorEl = document.getElementById('toggleHostMonitorMirror');
        const hostOverlayEl = document.getElementById('toggleHostMonitorOverlay');
        const mirrored = hostMirrorEl ? !!hostMirrorEl.checked : false;
        const showOverlay = hostOverlayEl ? !!hostOverlayEl.checked : true;
        try {
            syncChannel.postMessage({ type: 'HOST_MONITOR_CONTROL', host_monitor_mirrored: mirrored, host_monitor_show_overlay: showOverlay });
        } catch (e) {}
        await saveWidgetSettings();
        toast(`📺 호스트 화면: 거울 ${mirrored ? '켜짐' : '꺼짐'} · 자막 ${showOverlay ? '표시' : '숨김'}`);
    }

    function updateStudioHostModeUI(activeMode) {
        const raw = String(activeMode || 'MONITOR').toUpperCase();
        const mode = (raw === 'DEFAULT' || raw === 'PRODUCTS') ? 'MONITOR' : raw;
        const badge = document.getElementById('studioHostModeBadge');
        if (badge) {
            const map = { MONITOR: '📺 3분할 기본', YOUTUBE: '▶️ 유튜브 웹', TIKTOK: '🎵 틱톡 웹', INSTAGRAM: '📸 인스타 웹' };
            badge.innerText = map[mode] || '📺 3분할 기본';
        }
    }

    let hostViewModeSyncInFlight = false;
    async function syncStudioHostViewMode() {
        if (hostViewModeSyncInFlight) return;
        hostViewModeSyncInFlight = true;
        try {
            const { ok, data } = await safeFetchJson('/api/host/data?source=obs_studio', { timeoutMs: 5000 });
            if (!ok) return;
            if (data.host_view_mode && data.host_view_mode.mode) updateStudioHostModeUI(data.host_view_mode.mode);
        } catch (e) {} finally {
            hostViewModeSyncInFlight = false;
        }
    }

    function _resolvePublicMallBaseUrl(rawUrl) {
        const tenantMallBase = (global.__MALL_BASE_URL__ || '').trim().replace(/\/$/, '');
        if (tenantMallBase) {
            if (/^https?:\/\//i.test(tenantMallBase)) return tenantMallBase;
            return `${global.location.origin}${tenantMallBase.startsWith('/') ? '' : '/'}${tenantMallBase}`;
        }
        const fallback = `${global.location.protocol}//${global.location.hostname}:6001`;
        if (!rawUrl) return fallback;
        let u = String(rawUrl).trim().replace(/\/$/, '').replace(/:(3000|6000)(?=\/|$)/, ':6001');
        if (u.includes('localhost') || u.includes('127.0.0.1')) {
            try {
                const parsed = new URL(u);
                return `${global.location.protocol}//${global.location.hostname}:${parsed.port || '6001'}`;
            } catch (e) {
                return fallback;
            }
        }
        return u;
    }

    async function initCloudMallHeaderLink() {
        const linkEl = document.getElementById('studioCloudMallLink');
        if (linkEl) {
            const hrefVal = linkEl.getAttribute('href') || '';
            linkEl.href = _resolvePublicMallBaseUrl(hrefVal.replace(/\/live$/, '')) + '/live';
        }
        try {
            const { ok, data: cfg } = await safeFetchJson('/api/agent/cloud-config');
            if (!ok) return;
            const targetBase = _resolvePublicMallBaseUrl(cfg.public_mall_url || cfg.mall_url);
            if (linkEl && targetBase) linkEl.href = targetBase + '/live';
        } catch (e) {}
    }

    async function openCloudMallConfigModal() {
        const modal = document.getElementById('cloudMallConfigModal');
        if (!modal) return;
        try {
            const { ok, data: cfg } = await safeFetchJson('/api/agent/cloud-config');
            if (ok) {
                const urlInp = document.getElementById('cloudMallUrlInput');
                const chk = document.getElementById('cloudMallAgentOnlyChk');
                if (urlInp) {
                    urlInp.value = (global.__MALL_BASE_URL__ || '').trim()
                        ? _resolvePublicMallBaseUrl(cfg.mall_url)
                        : (cfg.mall_url || `${global.location.protocol}//${global.location.hostname}:6001`);
                }
                if (chk) chk.checked = Boolean(cfg.agent_only_mode);
            }
        } catch (e) {}
        modal.style.display = 'flex';
    }

    function closeCloudMallConfigModal() {
        const modal = document.getElementById('cloudMallConfigModal');
        if (modal) modal.style.display = 'none';
    }

    async function saveCloudMallConfig() {
        const mall_url = document.getElementById('cloudMallUrlInput')?.value.trim() || '';
        const sync_secret = document.getElementById('cloudMallSecretInput')?.value.trim() || '';
        const agent_only_mode = Boolean(document.getElementById('cloudMallAgentOnlyChk')?.checked);
        const payload = { mall_url, agent_only_mode };
        if (sync_secret) payload.sync_secret = sync_secret;
        try {
            const { ok, data } = await safeFetchJson('/api/agent/cloud-config', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload)
            });
            if (ok && data.status === 'ok') {
                const linkEl = document.getElementById('studioCloudMallLink');
                const targetBase = _resolvePublicMallBaseUrl(data.public_mall_url || data.mall_url);
                if (linkEl && targetBase) linkEl.href = targetBase + '/live';
                toast(data.message || '클라우드 쇼핑몰 연동 설정이 저장되었습니다.');
                closeCloudMallConfigModal();
            } else {
                toast(data.message || '설정 저장 실패');
            }
        } catch (e) {
            toast('연동 오류: ' + e.message);
        }
    }

    if (syncChannel && typeof syncChannel.addEventListener === 'function') {
        syncChannel.addEventListener('message', (ev) => {
            if (!ev || !ev.data) return;
            if (ev.data.type === 'HOST_VIEW_MODE_UPDATE') {
                const m = ev.data.mode || (ev.data.host_view_mode && ev.data.host_view_mode.mode);
                if (m) updateStudioHostModeUI(m);
            }
        });
    }

    function getStudioTelemetryState() {
        const pcFresh = studioPcMicActive && (performance.now() - ytTelemetryState.lastLocalPcTs < 1000);
        const effLocalPct = pcFresh ? Number(ytTelemetryState.localPcLevelPct || 0) : 0;
        const effLocalDb = pcFresh ? Number(ytTelemetryState.localPcDb !== undefined ? ytTelemetryState.localPcDb : -60.0) : -60.0;
        const effLevelPct = Math.max(Number(ytTelemetryState.targetLevelPct || 0), effLocalPct);
        const hasLiveLocalCam = Boolean(
            (webcamStream && webcamStream.active)
            || (screenStream && screenStream.active)
            || (cam1LocalWebcamStream && cam1LocalWebcamStream.active)
            || (cam2LocalWebcamStream && cam2LocalWebcamStream.active)
        );
        const hasRemoteCam = Boolean(
            lastCam1ActiveState
            || lastCam2ActiveState
            || (vdoNinjaConfig && vdoNinjaConfig.receiver && vdoNinjaConfig.receiver.connected)
        );
        return {
            audioDb: Number(ytTelemetryState.audioDb !== undefined ? ytTelemetryState.audioDb : -60.0),
            audioLevelPct: effLevelPct,
            localPcDb: effLocalDb,
            localPcLevelPct: effLocalPct,
            micSource: ytTelemetryState.audioSource || (studioPcMicActive ? 'pc' : 'none'),
            isYouTubeRtmpActive: !!isYouTubeRtmpActive,
            isBroadcastLive: !!(isYouTubeRtmpActive || isTikTokRtmpActive || isInstagramRtmpActive || ytTelemetryState.active),
            isCameraConnected: hasLiveLocalCam || hasRemoteCam
        };
    }

    function getStudioMicStream() {
        return studioMicStream || null;
    }

    // window.* 명시 노출 (인라인 핸들러 및 SPEC §5.3 호환)
    Object.assign(global, {
        getStudioTelemetryState,
        getStudioMicStream,
        resizeMonitorViewport,
        onAspectRatioChange,
        onResolutionPresetChange,
        applyCustomResolution,
        updateMonitorViewportRatio,
        openStudioControlModal,
        closeStudioControlModal,
        switchTab,
        switchYtSubTab,
        switchYtDirectSubtab: switchYtSubTab,
        startScreenShare,
        stopScreenShare,
        toggleWebcam,
        toggleMobileCam,
        setMobileCamState,
        switchMainCamera,
        toggleMainCameraSwitch,
        setCameraLayoutMode,
        setPipPosition: setCameraPipPosition,
        setCameraPipPosition,
        toggleCamWebcam,
        toggleDualCamPreviewCollapse,
        toggleMirror,
        changeBgMode,
        loadProductList,
        renderVisualProductPicker,
        selectVisualProduct,
        openQuickProductPicker,
        closeQuickProductPicker,
        renderQuickProductPickerGrid,
        onProductSelectChange,
        checkCurrentlyPinnedProduct,
        applyPinProduct,
        clearPinProduct,
        startTimer,
        stopTimer,
        sendTickerMessage,
        setQuickTicker,
        hideTickerBanner,
        onCustomImageToggle,
        uploadCustomImageFile,
        applyCustomImageUrl,
        removeCustomImage,
        onCustomImageSizeChange,
        onCustomImageOpacityChange,
        syncLogoToggles,
        uploadLogoFile,
        applyLogoUrl,
        removeLogoImage,
        onLogoWidthChange,
        onLogoOffsetChange,
        onLogoOpacityChange,
        onOverlayScaleChange,
        syncPinnedToggles,
        syncProductToggles,
        syncTimerToggles,
        syncTickerToggles,
        syncToastToggles,
        saveWidgetSettings,
        loadInitialSettings,
        selectQrModalCam,
        switchQrUrlMode,
        copyCurrentQrCameraUrl,
        renewCameraUrl,
        openQrModal,
        closeQrModal,
        copyOverlayObsUrl,
        copyOverlayUrl: copyOverlayObsUrl,
        reloadMonitor,
        openNewBroadcastModal,
        closeNewBroadcastModal,
        onHeaderBroadcastControlClick,
        confirmStartNewBroadcast,
        openBroadcastHistoryModal,
        closeBroadcastHistoryModal,
        loadBroadcastHistoryList,
        selectBroadcastSession,
        switchHistorySubTab,
        restoreSelectedBroadcastSession,
        deleteSelectedBroadcastSession,
        scrollToYouTubeDirectCard,
        toggleStreamKeyVisibility,
        toggleTtStreamKeyVisibility,
        toggleIgStreamKeyVisibility,
        onYouTubeAudioGainInput,
        stepYouTubeAudioGain,
        applyYouTubeAudioGain,
        toggleYouTubeAudioAgc,
        saveYouTubeDirectConfig,
        connectYouTubeDirectChat,
        disconnectYouTubeDirectChat,
        startYouTubeDirectRtmp,
        stopYouTubeDirectRtmp,
        saveTikTokDirectConfig,
        connectTikTokDirectChat,
        disconnectTikTokDirectChat,
        startTikTokDirectRtmp,
        stopTikTokDirectRtmp,
        saveInstagramDirectConfig,
        connectInstagramDirectChat,
        disconnectInstagramDirectChat,
        startInstagramDirectRtmp,
        stopInstagramDirectRtmp,
        startSimulcastDirectRtmp,
        stopSimulcastDirectRtmp,
        toggleSimulcastBrowserDock,
        switchBridgePreviewPlatform,
        onBridgePreviewImageClick,
        sendBridgeRemoteText,
        sendBridgeRemoteKey,
        closeBridgePopupTab,
        openBridgeLoginWindow,
        triggerBridgeManualAction,
        startOneClickAutoSimulcast,
        openSimulcastSelectorsModal,
        closeSimulcastSelectorsModal,
        saveSimulcastSelectorsHotfix,
        openMonitoringTab,
        switchMonitoringSubView,
        scrollToVideoDiagCard: () => openMonitoringTab('video'),
        resetAudioDiagnosticsBuffer,
        toggleVideoBurninTimecode,
        refreshYouTubeLatencyDiagnostics,
        resetVideoTelemetryHistory,
        copyVideoTelemetryReport,
        setStudioWebRtcCodecPref,
        setStudioWebRtcVideoProfile,
        toggleStudioAutoPilotMode,
        reoptimizeStudioAutoPilot,
        toggleStudioPcMic,
        togglePhoneAudioMonitor,
        onPhoneAudioMonitorVolInput,
        scopeSetTap,
        scopeToggleRun,
        scopeTogglePause,
        scopeCycleZoom,
        scopeToggleBypass,
        scopeSaveSnapshot,
        openVdoNinjaModal,
        closeVdoNinjaModal,
        generateNewVdoStreamId,
        setVdoAudioMode,
        saveVdoNinjaConfig,
        copyVdoPushUrl,
        openVdoNinjaReceiverWindow,
        startVdoNinjaCapture,
        connectVdoToBuiltInObs,
        toggleVdoNinjaEmbed,
        onHostMonitorControlChange,
        openCloudMallConfigModal,
        closeCloudMallConfigModal,
        saveCloudMallConfig,
        loadMobileVoiceProfile,
        selectMobileVoicePreset,
        onMobileVoiceSliderInput,
        saveMobileVoiceProfile
    });

    // ==========================================
    // 🎙️ 스마트폰 마이크 원격 음성 최적화 컨트롤러
    // ==========================================
    let mobileVoiceProfileState = {
        preset: 'far_clear',
        clarity_db: 0.0,
        noise_reduction: 35,
        preamp_gain_pct: 100,
        aec_enabled: false,
        bypass: false,
        rev: 1
    };

    function syncMobileVoiceProfileUI(prof) {
        if (!prof || typeof prof !== 'object') return;
        mobileVoiceProfileState = Object.assign({}, mobileVoiceProfileState, prof);
        document.querySelectorAll('.voice-preset-btn').forEach((btn) => {
            btn.classList.toggle('is-active', btn.dataset.voicePreset === mobileVoiceProfileState.preset);
        });
        const clSlider = document.getElementById('vpClaritySlider');
        const nrSlider = document.getElementById('vpNoiseSlider');
        const prSlider = document.getElementById('vpPreampSlider');
        const aecChk = document.getElementById('vpAecToggle');
        const bpChk = document.getElementById('vpBypassToggle');
        if (clSlider) clSlider.value = String(mobileVoiceProfileState.clarity_db ?? 0);
        if (nrSlider) nrSlider.value = String(mobileVoiceProfileState.noise_reduction ?? 35);
        if (prSlider) prSlider.value = String(mobileVoiceProfileState.preamp_gain_pct ?? 100);
        if (aecChk) aecChk.checked = !!mobileVoiceProfileState.aec_enabled;
        if (bpChk) bpChk.checked = !!mobileVoiceProfileState.bypass;
        onMobileVoiceSliderInput();
    }

    function onMobileVoiceSliderInput() {
        const cl = Number(document.getElementById('vpClaritySlider')?.value ?? 0);
        const nr = Math.round(Number(document.getElementById('vpNoiseSlider')?.value ?? 35));
        const pr = Math.round(Number(document.getElementById('vpPreampSlider')?.value ?? 100));
        const clVal = document.getElementById('vpClarityVal');
        const nrVal = document.getElementById('vpNoiseVal');
        const prVal = document.getElementById('vpPreampVal');
        if (clVal) clVal.innerText = `${cl >= 0 ? '+' : ''}${cl.toFixed(1)} dB`;
        if (nrVal) nrVal.innerText = `${nr}%`;
        if (prVal) prVal.innerText = `${pr}%`;
    }

    async function loadMobileVoiceProfile() {
        try {
            const { ok, data } = await safeFetchJson('/api/audio/voice-profile');
            if (ok && data && data.status === 'ok' && data.profile) {
                syncMobileVoiceProfileUI(data.profile);
            }
        } catch (e) {}
    }

    async function selectMobileVoicePreset(preset) {
        const p = String(preset || 'far_clear').trim().toLowerCase();
        const updates = { preset: p, bypass: p === 'raw' };
        if (p === 'noise_suppress' && Number(document.getElementById('vpNoiseSlider')?.value || 0) < 60) {
            updates.noise_reduction = 70;
        }
        await saveMobileVoiceProfile(updates);
    }

    async function saveMobileVoiceProfile(overrideUpdates) {
        const payload = Object.assign({
            preset: mobileVoiceProfileState.preset || 'far_clear',
            clarity_db: Number(document.getElementById('vpClaritySlider')?.value ?? 0),
            noise_reduction: Math.round(Number(document.getElementById('vpNoiseSlider')?.value ?? 35)),
            preamp_gain_pct: Math.round(Number(document.getElementById('vpPreampSlider')?.value ?? 100)),
            aec_enabled: !!document.getElementById('vpAecToggle')?.checked,
            bypass: !!document.getElementById('vpBypassToggle')?.checked,
        }, overrideUpdates || {});
        try {
            const { ok, data } = await safeFetchJson('/api/audio/voice-profile', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload),
            });
            if (ok && data && data.status === 'ok' && data.profile) {
                syncMobileVoiceProfileUI(data.profile);
                const statusEl = document.getElementById('vpSyncStatusText');
                if (statusEl) {
                    statusEl.innerText = `적용됨 (rev ${data.profile.rev}) · 2초 내 폰 반영`;
                }
                const labelMap = {
                    far_clear: '📡 원거리 선명',
                    near_broadcast: '🎙️ 근거리 방송',
                    noise_suppress: '🔇 소음 억제',
                    raw: '🎧 원음',
                };
                if (typeof toast === 'function') {
                    toast(`🎙️ 스마트폰 음성 보정: ${labelMap[data.profile.preset] || data.profile.preset}`);
                }
            }
        } catch (e) {}
    }

    // =========================================================================
    // 🔑 YouTube Data API v3 (Google OAuth 2.0) 공식 채팅 직송 설정 UI
    // =========================================================================
    function renderYouTubeOAuthStatus(cfg) {
        if (!cfg || typeof cfg !== 'object') return;
        const badge = document.getElementById('ytOAuthStatusBadge');
        const cidEl = document.getElementById('ytOAuthClientIdInput');
        const csecEl = document.getElementById('ytOAuthClientSecretInput');
        const redirEl = document.getElementById('ytOAuthRedirectUri');
        const btnDis = document.getElementById('btnYtOAuthDisconnect');
        const chInfo = document.getElementById('ytOAuthChannelInfo');
        if (cidEl && document.activeElement !== cidEl && cfg.client_id !== undefined) {
            cidEl.value = cfg.client_id || '';
        }
        if (csecEl && cfg.has_client_secret && !csecEl.value) {
            csecEl.placeholder = '저장됨 (변경 시에만 새 값 입력)';
        }
        if (redirEl && cfg.redirect_uri) {
            redirEl.value = cfg.redirect_uri;
        }
        if (badge) {
            if (cfg.connected) {
                badge.innerText = 'API 연동됨';
                badge.style.background = '#dcfce7';
                badge.style.color = '#166534';
            } else if (cfg.configured) {
                badge.innerText = '인증 대기';
                badge.style.background = '#fef3c7';
                badge.style.color = '#92400e';
            } else {
                badge.innerText = '미연동';
                badge.style.background = '';
                badge.style.color = '';
            }
        }
        if (btnDis) btnDis.style.display = cfg.connected ? 'inline-flex' : 'none';
        if (chInfo) {
            if (cfg.connected) {
                chInfo.style.display = 'block';
                chInfo.innerText = cfg.channel_title
                    ? `✅ 연동 채널: ${cfg.channel_title} (클라우드 직송 활성)`
                    : '✅ YouTube API 연동 완료 (클라우드 직송 활성)';
            } else {
                chInfo.style.display = 'none';
            }
        }
    }

    async function loadYouTubeOAuthConfig() {
        try {
            const { ok, data } = await safeFetchJson('/api/youtube/oauth/config');
            if (ok && data && data.status === 'ok') {
                renderYouTubeOAuthStatus(data);
            }
        } catch (e) {}
    }

    async function saveYouTubeOAuthConfig() {
        const cid = (document.getElementById('ytOAuthClientIdInput')?.value || '').trim();
        const csec = (document.getElementById('ytOAuthClientSecretInput')?.value || '').trim();
        const payload = { client_id: cid };
        if (csec) payload.client_secret = csec;
        try {
            const { ok, data } = await safeFetchJson('/api/youtube/oauth/config', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload),
            });
            if (ok && data && data.status === 'ok') {
                const csecEl = document.getElementById('ytOAuthClientSecretInput');
                if (csecEl) csecEl.value = '';
                renderYouTubeOAuthStatus(data);
                if (typeof toast === 'function') toast('✅ YouTube OAuth 설정이 저장되었습니다.');
            } else if (typeof toast === 'function') {
                toast((data && data.message) || 'YouTube OAuth 설정 저장 실패');
            }
        } catch (e) {}
    }

    async function startYouTubeOAuthFlow() {
        const cid = (document.getElementById('ytOAuthClientIdInput')?.value || '').trim();
        const csec = (document.getElementById('ytOAuthClientSecretInput')?.value || '').trim();
        if (cid || csec) {
            await saveYouTubeOAuthConfig();
        }
        const base = (window.StudioCommon && typeof window.StudioCommon.getObsBaseUrl === 'function')
            ? window.StudioCommon.getObsBaseUrl()
            : (window.__OBS_BASE_URL__ || '');
        const authUrl = `${base}/api/youtube/oauth/authorize`;
        global.open(authUrl, 'yt_oauth_popup', 'width=540,height=680,menubar=no,toolbar=no,location=no');
    }

    async function disconnectYouTubeOAuth() {
        try {
            const { ok, data } = await safeFetchJson('/api/youtube/oauth/config', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ disconnect: true }),
            });
            if (ok && data && data.status === 'ok') {
                renderYouTubeOAuthStatus(data);
                if (typeof toast === 'function') toast('YouTube OAuth 연동이 해제되었습니다.');
            }
        } catch (e) {}
    }

    function copyYouTubeOAuthRedirectUri() {
        const el = document.getElementById('ytOAuthRedirectUri');
        if (!el || !el.value) return;
        if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
            navigator.clipboard.writeText(el.value).then(() => {
                if (typeof toast === 'function') toast('📋 리디렉션 URI가 복사되었습니다.');
            }).catch(() => {});
        }
    }

    global.addEventListener('message', (evt) => {
        if (evt && evt.data && evt.data.type === 'YT_OAUTH_CONNECTED') {
            loadYouTubeOAuthConfig();
            if (typeof toast === 'function') toast('✅ YouTube 공식 채팅 API(OAuth) 연동이 완료되었습니다.');
        }
    });

    global.loadYouTubeOAuthConfig = loadYouTubeOAuthConfig;
    global.saveYouTubeOAuthConfig = saveYouTubeOAuthConfig;
    global.startYouTubeOAuthFlow = startYouTubeOAuthFlow;
    global.disconnectYouTubeOAuth = disconnectYouTubeOAuth;
    global.copyYouTubeOAuthRedirectUri = copyYouTubeOAuthRedirectUri;

    // =========================================================================
    // ✨ 프리즘(PRISM) 스타일 실시간 자동 화이트 보정 (PC 웹캠 적용 + 모바일 원격 동기화)
    // =========================================================================
    const studioColorProcessor = (global.PrismWhiteBalance && typeof global.PrismWhiteBalance.createProcessor === 'function')
        ? global.PrismWhiteBalance.createProcessor({ initialProfile: global.PrismWhiteBalance.DEFAULT_PROFILE })
        : null;

    function syncCameraColorProfileUI(profile) {
        if (!profile || !studioColorProcessor) return;
        studioColorProcessor.setProfile(profile);
        const eff = studioColorProcessor.getProfile();
        const isOn = studioColorProcessor.isActive();
        const toggleEl = document.getElementById('wbEnabledToggle');
        if (toggleEl) toggleEl.checked = isOn;
        document.querySelectorAll('[data-wb-preset]').forEach((btn) => {
            const p = btn.getAttribute('data-wb-preset');
            btn.classList.toggle('is-active', (!isOn && p === 'off') || (isOn && p === eff.preset));
        });
        const videoEl = document.getElementById('monitorVideo');
        if (videoEl) {
            if (webcamStream && webcamStream.active && isOn) {
                studioColorProcessor.applyPreviewFilter(videoEl);
            } else if (videoEl.style && videoEl.style.filter) {
                videoEl.style.filter = '';
            }
        }
    }

    async function loadCameraColorProfile() {
        if (!studioColorProcessor) return;
        try {
            const { ok, data } = await safeFetchJson('/api/camera/color-profile');
            if (ok && data && data.status === 'ok' && data.profile) {
                syncCameraColorProfileUI(data.profile);
            }
        } catch (e) {}
    }

    async function saveCameraColorProfile(updates) {
        if (!studioColorProcessor) return;
        try {
            const { ok, data } = await safeFetchJson('/api/camera/color-profile', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(updates || {}),
            });
            if (ok && data && data.status === 'ok' && data.profile) {
                syncCameraColorProfileUI(data.profile);
                const statusEl = document.getElementById('wbSyncStatusText');
                if (statusEl) statusEl.innerText = `적용됨 (rev ${data.profile.rev}) · 모바일 2초 내 반영`;
                const labels = { natural: '🌿 자연스럽게', bright: '✨ 화사하게', vivid: '💎 강하게', off: '원본(끔)' };
                if (typeof toast === 'function') {
                    toast(`✨ 자동 화이트 보정: ${data.profile.enabled ? (labels[data.profile.preset] || data.profile.preset) : '원본(끔)'}`);
                }
            }
        } catch (e) {}
    }

    function selectCameraColorPreset(preset) {
        const key = String(preset || 'bright').toLowerCase();
        saveCameraColorProfile({ preset: key, enabled: key !== 'off', auto_wb: true });
    }

    function toggleCameraColorEnabled(enabled) {
        const cur = studioColorProcessor ? studioColorProcessor.getProfile() : { preset: 'bright' };
        const nextPreset = enabled ? (cur.preset === 'off' ? 'bright' : cur.preset) : cur.preset;
        saveCameraColorProfile({ enabled: Boolean(enabled), preset: nextPreset, auto_wb: true });
    }

    // =========================================================================
    // 스튜디오 전용 초경량 30FPS GPU 뷰티 · 상품 광채 + 선택적 AI 보정 통합 필터 제어
    // =========================================================================
    let studioBeautyProfile = (global.StudioBeautyFilter && global.StudioBeautyFilter.DEFAULT_BEAUTY_PROFILE)
        ? Object.assign({}, global.StudioBeautyFilter.DEFAULT_BEAUTY_PROFILE)
        : {
            preset: 'off', enabled: false, aiEnabled: false, autoWb: false, rev: 1,
            productGlow: 0, colorPop: 0, brightness: 0, contrast: 0, warmth: 0, sharpen: 0,
            skinSmooth: 0, skinBright: 0, rosyTint: 0, oilControl: 0,
            jawSlim: 0, faceSlim: 0, eyeEnlarge: 0, noseSlim: 0, bodySlim: 0,
            denoise: 0, lutPreset: 'none', lutIntensity: 75
        };
    let studioBeautyPipeline = null;
    let studioBeautyPreviewOriginalHold = false;
    let studioBeautySaveTimer = null;
    let studioBeautyRafId = null;
    let studioBeautyRvfcId = null;
    let studioBeautyRvfcVideoEl = null;
    let lastBeautyFallbackRenderTs = 0;
    let lastCompositeBeautyRenderTs = 0;

    function isBeautySignedSliderKey(key) {
        const list = (global.StudioBeautyFilter && global.StudioBeautyFilter.SIGNED_SLIDER_KEYS)
            || ['brightness', 'contrast', 'warmth'];
        return list.indexOf(key) !== -1;
    }

    function syncStudioBeautyUI() {
        const p = studioBeautyProfile || {};
        const master = document.getElementById('beautyMasterToggle');
        if (master) master.checked = Boolean(p.enabled);

        const aiToggle = document.getElementById('beautyAiEnabledToggle');
        const aiOn = Boolean(p.aiEnabled);
        if (aiToggle) aiToggle.checked = aiOn;
        const aiWrap = document.getElementById('beautyAiSlidersWrap');
        if (aiWrap) {
            aiWrap.classList.toggle('is-disabled', !aiOn);
            aiWrap.querySelectorAll('input[type="range"]').forEach((inp) => {
                inp.disabled = !aiOn;
            });
        }

        const activePreset = p.enabled ? p.preset : 'off';
        document.querySelectorAll('[data-beauty-preset]').forEach((btn) => {
            btn.classList.toggle('is-active', btn.getAttribute('data-beauty-preset') === p.preset && (p.enabled || p.preset === 'off'));
        });
        document.querySelectorAll('[data-quick-beauty-preset]').forEach((btn) => {
            btn.classList.toggle('is-active', btn.getAttribute('data-quick-beauty-preset') === activePreset);
        });

        const autoWbChk = document.getElementById('beautyCheck_autoWb');
        if (autoWbChk) autoWbChk.checked = Boolean(p.autoWb);

        const keys = (global.StudioBeautyFilter && global.StudioBeautyFilter.BEAUTY_SLIDER_KEYS) || [
            'productGlow', 'colorPop', 'brightness', 'contrast', 'warmth', 'sharpen',
            'skinSmooth', 'skinBright', 'rosyTint', 'oilControl',
            'jawSlim', 'faceSlim', 'eyeEnlarge', 'noseSlim', 'bodySlim', 'denoise', 'lutIntensity'
        ];
        keys.forEach((k) => {
            const slider = document.getElementById('beautySlider_' + k);
            const valEl = document.getElementById('beautyVal_' + k);
            const signed = isBeautySignedSliderKey(k);
            const lo = signed ? -50 : 0;
            const hi = signed ? 50 : 100;
            const v = Math.max(lo, Math.min(hi, Math.round(Number(p[k] || 0))));
            if (slider && Number(slider.value) !== v) slider.value = String(v);
            if (valEl) valEl.innerText = (signed && v > 0) ? `+${v}` : String(v);
        });

        // Independent 3D LUT Tone Card & Quick Bar sync
        const lutKey = String(p.lutPreset || 'none').toLowerCase();
        const lutInt = Math.max(0, Math.min(100, Math.round(Number(p.lutIntensity !== undefined ? p.lutIntensity : 75))));
        document.querySelectorAll('[data-lut-preset]').forEach((btn) => {
            btn.classList.toggle('is-active', btn.getAttribute('data-lut-preset') === lutKey);
        });
        const quickLutSel = document.getElementById('quickBarLutSelect');
        if (quickLutSel && quickLutSel.value !== lutKey) quickLutSel.value = lutKey;
        const lutSlider = document.getElementById('studioLutIntensitySlider');
        const lutValEl = document.getElementById('studioLutIntensityVal');
        if (lutSlider && Number(lutSlider.value) !== lutInt) lutSlider.value = String(lutInt);
        if (lutValEl) lutValEl.innerText = `${lutInt}%`;
        const lutBadge = document.getElementById('studioLutActiveBadge');
        if (lutBadge) {
            const lutMap = (global.StudioBeautyFilter && global.StudioBeautyFilter.LUT_PRESETS) || {};
            const info = lutMap[lutKey] || { label: '원본 톤' };
            lutBadge.innerText = lutKey === 'none' ? '원본 톤' : `${info.label} · ${lutInt}%`;
        }

        const badge = document.getElementById('beautyFilterStatusBadge');
        if (badge) {
            if (!p.enabled || p.preset === 'off') {
                badge.innerText = lutKey !== 'none' ? `🎨 LUT ON` : '원본 OFF';
            } else {
                const presetLabels = { beauty: '✨ 뷰티 ON', fashion: '👗 패션 ON', prism: '🌟 프리즘 ON', custom: '🎛️ 맞춤 ON' };
                const baseLabel = presetLabels[p.preset] || '✨ 뷰티 ON';
                const statusSuffix = (studioBeautyPipeline && typeof studioBeautyPipeline.getStatusSummary === 'function')
                    ? ` · ${studioBeautyPipeline.getStatusSummary()}`
                    : '';
                badge.innerText = baseLabel + statusSuffix;
            }
        }
        ensureStudioBeautyPreviewLoop();
    }

    function selectStudioLutPreset(lutKey) {
        const key = String(lutKey || 'none').toLowerCase();
        studioBeautyProfile = Object.assign({}, studioBeautyProfile, { lutPreset: key });
        try { localStorage.setItem(tKey('studio_beauty_filter_v2'), JSON.stringify(studioBeautyProfile)); } catch (e) {}
        syncStudioBeautyUI();
        requestImmediateBeautyPreviewRender();
        const lutMap = (global.StudioBeautyFilter && global.StudioBeautyFilter.LUT_PRESETS) || {};
        const lutLabel = (lutMap[key] && lutMap[key].label) ? lutMap[key].label : (key === 'none' ? '원본 톤' : key);
        showStudioSwitchCompleteOsd(
            `${lutLabel} LUT 전환 완료`,
            key === 'none' ? '원본 색감 복귀' : `강도 ${studioBeautyProfile.lutIntensity !== undefined ? studioBeautyProfile.lutIntensity : 75}% 적용`,
            '🎨',
            1000
        );
        scheduleSaveStudioBeautyFilter();
    }

    function onStudioLutIntensityInput(val) {
        const clamped = Math.max(0, Math.min(100, Math.round(Number(val) || 0)));
        studioBeautyProfile = Object.assign({}, studioBeautyProfile, { lutIntensity: clamped });
        try { localStorage.setItem(tKey('studio_beauty_filter_v2'), JSON.stringify(studioBeautyProfile)); } catch (e) {}
        syncStudioBeautyUI();
        requestImmediateBeautyPreviewRender();
        scheduleSaveStudioBeautyFilter();
    }

    function scheduleSaveStudioBeautyFilter() {
        if (studioBeautySaveTimer) clearTimeout(studioBeautySaveTimer);
        studioBeautySaveTimer = setTimeout(async () => {
            try {
                const { ok, data } = await safeFetchJson('/api/studio/beauty-filter', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(studioBeautyProfile)
                });
                if (ok && data && data.status === 'ok' && data.profile) {
                    studioBeautyProfile = data.profile;
                    try { localStorage.setItem(tKey('studio_beauty_filter_v2'), JSON.stringify(studioBeautyProfile)); } catch (e) {}
                    const statusEl = document.getElementById('wbSyncStatusText');
                    if (statusEl) statusEl.innerText = `저장됨`;
                }
            } catch (e) {}
        }, 350);
    }

    function selectStudioBeautyPreset(presetKey) {
        const key = String(presetKey || 'beauty').toLowerCase();
        const presets = (global.StudioBeautyFilter && global.StudioBeautyFilter.BEAUTY_PRESETS) || {};
        const pDef = presets[key];
        if (pDef) {
            studioBeautyProfile = Object.assign({}, studioBeautyProfile, pDef, {
                preset: key,
                enabled: key !== 'off',
                aiEnabled: false
            });
        } else {
            studioBeautyProfile = Object.assign({}, studioBeautyProfile, { preset: key, enabled: key !== 'off' });
        }
        try { localStorage.setItem(tKey('studio_beauty_filter_v2'), JSON.stringify(studioBeautyProfile)); } catch (e) {}
        syncStudioBeautyUI();
        requestImmediateBeautyPreviewRender();
        const presetTitle = (pDef && pDef.label) ? pDef.label : (key === 'off' ? '원본(OFF)' : key);
        showStudioSwitchCompleteOsd(
            `${presetTitle} 필터 전환 완료`,
            key === 'off' ? '원본 영상 복귀' : '⚡ 30FPS GPU 적용',
            '✨',
            1000
        );
        scheduleSaveStudioBeautyFilter();
    }

    function toggleStudioBeautyEnabled(enabled) {
        const on = Boolean(enabled);
        studioBeautyProfile = Object.assign({}, studioBeautyProfile, {
            enabled: on,
            preset: on ? (studioBeautyProfile.preset === 'off' ? 'beauty' : studioBeautyProfile.preset) : studioBeautyProfile.preset
        });
        if (on && studioBeautyProfile.preset === 'beauty' && Number(studioBeautyProfile.productGlow || 0) === 0 && Number(studioBeautyProfile.skinSmooth || 0) === 0) {
            selectStudioBeautyPreset('beauty');
            return;
        }
        try { localStorage.setItem(tKey('studio_beauty_filter_v2'), JSON.stringify(studioBeautyProfile)); } catch (e) {}
        syncStudioBeautyUI();
        requestImmediateBeautyPreviewRender();
        showStudioSwitchCompleteOsd(
            on ? 'GPU 뷰티 필터 켜짐' : 'GPU 뷰티 필터 꺼짐',
            on ? '⚡ 30FPS GPU 적용' : '원본 영상 복귀',
            '✨',
            1000
        );
        scheduleSaveStudioBeautyFilter();
    }

    function toggleStudioBeautyAiEnabled(enabled) {
        const on = Boolean(enabled);
        studioBeautyProfile = Object.assign({}, studioBeautyProfile, {
            aiEnabled: on,
            enabled: on ? true : studioBeautyProfile.enabled,
            preset: (on && studioBeautyProfile.preset === 'off') ? 'custom' : studioBeautyProfile.preset
        });
        try { localStorage.setItem(tKey('studio_beauty_filter_v2'), JSON.stringify(studioBeautyProfile)); } catch (e) {}
        syncStudioBeautyUI();
        requestImmediateBeautyPreviewRender();
        scheduleSaveStudioBeautyFilter();
        if (on) {
            toast('💎 AI 얼굴·체형 보정이 켜졌습니다. (PC OBS 권장)');
        }
    }

    function onStudioBeautySliderInput(key, val) {
        const signed = isBeautySignedSliderKey(key);
        const lo = signed ? -50 : 0;
        const hi = signed ? 50 : 100;
        const clamped = Math.max(lo, Math.min(hi, Math.round(Number(val) || 0)));
        studioBeautyProfile = Object.assign({}, studioBeautyProfile, {
            [key]: clamped,
            preset: 'custom',
            enabled: true
        });
        syncStudioBeautyUI();
        requestImmediateBeautyPreviewRender();
        if (key === 'sharpen') {
            if (studioSharpenSliderOsdTimer) clearTimeout(studioSharpenSliderOsdTimer);
            studioSharpenSliderOsdTimer = setTimeout(() => {
                studioSharpenSliderOsdTimer = null;
                showStudioSwitchCompleteOsd('선명도 보정 완료', `선명도 ${clamped} 적용`, '✨', 1000);
            }, 350);
        }
        scheduleSaveStudioBeautyFilter();
    }

    function onStudioBeautyAutoWbChange(checked) {
        studioBeautyProfile = Object.assign({}, studioBeautyProfile, { autoWb: Boolean(checked) });
        syncStudioBeautyUI();
        requestImmediateBeautyPreviewRender();
        scheduleSaveStudioBeautyFilter();
    }

    function resetStudioBeautyPreset() {
        selectStudioBeautyPreset('beauty');
        toast('✨ 뷰티 · 상품 스튜디오 필터가 GPU 30FPS 기본값으로 초기화되었습니다.');
    }

    function openStudioBeautySettings() {
        try {
            if (typeof switchTab === 'function') switchTab('tab-screen');
            if (typeof switchYtSubTab === 'function') switchYtSubTab('yt-subtab-audio');
            const acc = document.getElementById('beautyAdvancedAccordion');
            if (acc) acc.open = true;
            setTimeout(() => {
                const card = document.getElementById('prismWhiteBalanceCard');
                if (card && typeof card.scrollIntoView === 'function') {
                    card.scrollIntoView({ behavior: 'smooth', block: 'center' });
                }
            }, 60);
        } catch (e) {}
    }

    function getBeautyPreviewSourceEl() {
        const videoEl = document.getElementById('monitorVideo');
        if (videoEl && videoEl.style.display !== 'none' && videoEl.readyState >= 2 && videoEl.videoWidth > 0) return videoEl;
        const imgEl = document.getElementById('monitorStreamImg');
        if (imgEl && imgEl.style.display !== 'none' && imgEl.complete && imgEl.naturalWidth > 0) return imgEl;
        return null;
    }

    function isStudioBeautyEffectActive() {
        return (global.StudioBeautyFilter && typeof global.StudioBeautyFilter.isEffectActive === 'function')
            ? Boolean(global.StudioBeautyFilter.isEffectActive(studioBeautyProfile))
            : Boolean(studioBeautyProfile && studioBeautyProfile.enabled);
    }

    function detachBeautyVideoFrameHook() {
        if (studioBeautyRvfcVideoEl && studioBeautyRvfcId !== null && typeof studioBeautyRvfcVideoEl.cancelVideoFrameCallback === 'function') {
            try { studioBeautyRvfcVideoEl.cancelVideoFrameCallback(studioBeautyRvfcId); } catch (e) {}
        }
        studioBeautyRvfcId = null;
        studioBeautyRvfcVideoEl = null;
    }

    function attachBeautyVideoFrameHook(videoEl) {
        if (!videoEl || typeof videoEl.requestVideoFrameCallback !== 'function') return false;
        if (studioBeautyRvfcVideoEl === videoEl && studioBeautyRvfcId !== null) return true;
        detachBeautyVideoFrameHook();
        studioBeautyRvfcVideoEl = videoEl;
        const onVideoFrame = () => {
            studioBeautyRvfcId = null;
            if (!isStudioBeautyEffectActive() || isSubWindowRole()) {
                detachBeautyVideoFrameHook();
                return;
            }
            videoEl.__beautyVideoFrameSeq = (Number(videoEl.__beautyVideoFrameSeq || 0) + 1);
            renderStudioBeautyPreviewFrame();
            if (studioBeautyRvfcVideoEl === videoEl && typeof videoEl.requestVideoFrameCallback === 'function') {
                studioBeautyRvfcId = videoEl.requestVideoFrameCallback(onVideoFrame);
            }
        };
        studioBeautyRvfcId = videoEl.requestVideoFrameCallback(onVideoFrame);
        return true;
    }

    function ensureStudioBeautyPreviewLoop() {
        const effectActive = isStudioBeautyEffectActive();
        // Always detach occluded <video>.requestVideoFrameCallback so Chromium never throttles preview canvas to ~6 FPS
        detachBeautyVideoFrameHook();
        if (!effectActive || isSubWindowRole() || typeof requestAnimationFrame !== 'function') {
            if (studioBeautyRafId && typeof cancelAnimationFrame === 'function') {
                cancelAnimationFrame(studioBeautyRafId);
            }
            studioBeautyRafId = null;
            _resetBeautyRenderedFps();
            const previewCanvas = document.getElementById('monitorBeautyPreviewCanvas');
            if (previewCanvas && previewCanvas.style.display !== 'none') {
                previewCanvas.style.display = 'none';
            }
            return;
        }
        if (!studioBeautyRafId) {
            studioBeautyRafId = requestAnimationFrame(tickStudioBeautyPreview);
        }
    }

    let lastBeautyBadgeSyncTs = 0;
    function renderStudioBeautyPreviewFrame() {
        const previewCanvas = document.getElementById('monitorBeautyPreviewCanvas');
        if (!previewCanvas) return;
        if (!isStudioBeautyEffectActive() || isSubWindowRole()) {
            _resetBeautyRenderedFps();
            if (previewCanvas.style.display !== 'none') previewCanvas.style.display = 'none';
            return;
        }
        const layoutMode = (camSwitcherState && camSwitcherState.layout_mode) || 'single';
        const srcEl = getBeautyPreviewSourceEl();
        const active = Boolean(
            srcEl
            && layoutMode === 'single'
            && !studioBeautyPreviewOriginalHold
            && studioBeautyPipeline
            && studioBeautyPipeline.isAvailable()
        );
        if (!active) {
            _resetBeautyRenderedFps();
            if (previewCanvas.style.display !== 'none') previewCanvas.style.display = 'none';
            return;
        }
        const isVert = (currentResW || 720) < (currentResH || 1280);
        const pw = isVert ? 540 : 960;
        const ph = isVert ? 960 : 540;
        const nowTs = Date.now();
        // Single-pass shared render: reuse composite GPU pass output when fresh (<60ms) to cut GPU load ~50%
        let filtered = null;
        if (
            (nowTs - lastCompositeBeautyRenderTs) < 60
            && typeof studioBeautyPipeline.getLastOutputCanvas === 'function'
        ) {
            filtered = studioBeautyPipeline.getLastOutputCanvas();
        }
        if (!filtered) {
            filtered = studioBeautyPipeline.processSource(srcEl, pw, ph, studioBeautyProfile, {
                mirror: isMirrored,
                sharpenStrength: studioSharpenEnabled ? 0.30 : 0
            });
        }
        if (!filtered) {
            _resetBeautyRenderedFps();
            if (previewCanvas.style.display !== 'none') previewCanvas.style.display = 'none';
            return;
        }
        if (filtered === previewCanvas) {
            // Direct WebGL output onto #monitorBeautyPreviewCanvas (zero 2D canvas copy!)
            if (previewCanvas.style.display !== 'block') previewCanvas.style.display = 'block';
            _recordBeautyRenderedFrame(nowTs);
        } else {
            if (previewCanvas.width !== pw || previewCanvas.height !== ph) {
                previewCanvas.width = pw;
                previewCanvas.height = ph;
            }
            const pCtx = previewCanvas.getContext('2d', { alpha: false });
            if (pCtx) {
                pCtx.imageSmoothingEnabled = true;
                pCtx.imageSmoothingQuality = 'high';
                pCtx.drawImage(filtered, 0, 0, pw, ph);
                if (previewCanvas.style.display !== 'block') previewCanvas.style.display = 'block';
                _recordBeautyRenderedFrame(nowTs);
            }
        }
        if (nowTs - lastBeautyBadgeSyncTs > 1500) {
            lastBeautyBadgeSyncTs = nowTs;
            syncStudioBeautyUI();
        }
    }

    function requestImmediateBeautyPreviewRender() {
        if (!isStudioBeautyEffectActive() || isSubWindowRole()) {
            _resetBeautyRenderedFps();
            const previewCanvas = document.getElementById('monitorBeautyPreviewCanvas');
            if (previewCanvas && previewCanvas.style.display !== 'none') previewCanvas.style.display = 'none';
            return;
        }
        renderStudioBeautyPreviewFrame();
    }

    function tickStudioBeautyPreview() {
        studioBeautyRafId = null;
        const previewCanvas = document.getElementById('monitorBeautyPreviewCanvas');
        if (!isStudioBeautyEffectActive() || isSubWindowRole()) {
            detachBeautyVideoFrameHook();
            _resetBeautyRenderedFps();
            if (previewCanvas && previewCanvas.style.display !== 'none') previewCanvas.style.display = 'none';
            return;
        }
        if (studioBeautyRvfcVideoEl) detachBeautyVideoFrameHook();
        studioBeautyRafId = requestAnimationFrame(tickStudioBeautyPreview);

        // Drive visible #monitorBeautyPreviewCanvas at ~30-33 FPS via rAF (never throttled behind occluded <video>)
        const nowTs = Date.now();
        if ((nowTs - lastBeautyFallbackRenderTs) < 30) return;
        lastBeautyFallbackRenderTs = nowTs;
        renderStudioBeautyPreviewFrame();
    }

    function bindBeautyBeforeAfterButton(btnEl) {
        if (!btnEl) return;
        const startHold = () => {
            studioBeautyPreviewOriginalHold = true;
            document.querySelectorAll('#btnBeautyBeforeAfter, #btnQuickBeautyBeforeAfter').forEach((b) => b.classList.add('is-active'));
            const previewCanvas = document.getElementById('monitorBeautyPreviewCanvas');
            if (previewCanvas) previewCanvas.style.display = 'none';
        };
        const endHold = () => {
            studioBeautyPreviewOriginalHold = false;
            document.querySelectorAll('#btnBeautyBeforeAfter, #btnQuickBeautyBeforeAfter').forEach((b) => b.classList.remove('is-active'));
            requestImmediateBeautyPreviewRender();
        };
        btnEl.addEventListener('pointerdown', startHold);
        btnEl.addEventListener('pointerup', endHold);
        btnEl.addEventListener('pointerleave', endHold);
        btnEl.addEventListener('pointercancel', endHold);
    }

    async function initStudioBeautyFilter() {
        if (global.StudioBeautyFilter && typeof global.StudioBeautyFilter.createBeautyPipeline === 'function') {
            const directPreviewCanvas = document.getElementById('monitorBeautyPreviewCanvas');
            studioBeautyPipeline = global.StudioBeautyFilter.createBeautyPipeline(
                directPreviewCanvas ? { outputCanvas: directPreviewCanvas } : undefined
            );
        }
        try {
            const localRaw = localStorage.getItem(tKey('studio_beauty_filter_v2'));
            if (localRaw && global.StudioBeautyFilter) {
                studioBeautyProfile = global.StudioBeautyFilter.normalizeProfile(JSON.parse(localRaw));
            }
        } catch (e) {}
        syncStudioBeautyUI();

        bindBeautyBeforeAfterButton(document.getElementById('btnBeautyBeforeAfter'));
        bindBeautyBeforeAfterButton(document.getElementById('btnQuickBeautyBeforeAfter'));

        try {
            const { ok, data } = await safeFetchJson('/api/studio/beauty-filter', { timeoutMs: 5000 });
            if (ok && data && data.status === 'ok' && data.profile) {
                studioBeautyProfile = global.StudioBeautyFilter
                    ? global.StudioBeautyFilter.normalizeProfile(data.profile)
                    : data.profile;
                try { localStorage.setItem(tKey('studio_beauty_filter_v2'), JSON.stringify(studioBeautyProfile)); } catch (e) {}
                syncStudioBeautyUI();
            }
        } catch (e) {}

        ensureStudioBeautyPreviewLoop();
    }

    global.selectStudioBeautyPreset = selectStudioBeautyPreset;
    global.toggleStudioBeautyEnabled = toggleStudioBeautyEnabled;
    global.toggleStudioBeautyAiEnabled = toggleStudioBeautyAiEnabled;
    global.onStudioBeautySliderInput = onStudioBeautySliderInput;
    global.onStudioBeautyAutoWbChange = onStudioBeautyAutoWbChange;
    global.resetStudioBeautyPreset = resetStudioBeautyPreset;
    global.selectStudioLutPreset = selectStudioLutPreset;
    global.onStudioLutIntensityInput = onStudioLutIntensityInput;
    global.openStudioBeautySettings = openStudioBeautySettings;

    global.onStudioQualityProfileChange = onStudioQualityProfileChange;
    global.onStudioSharpenToggle = onStudioSharpenToggle;
    global.loadCameraColorProfile = loadCameraColorProfile;
    global.saveCameraColorProfile = saveCameraColorProfile;
    global.selectCameraColorPreset = selectCameraColorPreset;
    global.toggleCameraColorEnabled = toggleCameraColorEnabled;

    // 초기 구동 (다중모니터 ?mode=window broadcast 보조 창에서는 오디오·카메라·RTMP 자동 기동 방지)
    global.addEventListener('DOMContentLoaded', () => {
        try { initAudioScope(); } catch (e) {}
        try {
            const savedSubTab = localStorage.getItem(tKey('obs_studio_yt_subtab'));
            if (savedSubTab && document.getElementById(savedSubTab)) switchYtSubTab(savedSubTab);
        } catch (e) {}

        initDualCameraMultiview();
        initStudioAdaptiveEncoder();
        initStudioBeautyFilter();
        initStudioTelemetryMeters();
        initPhoneAudioMonitor();
        loadCameraColorProfile();
        loadMobileVoiceProfile();
        loadProductList();
        loadInitialSettings();
        setupMonitorObserver();
        resizeMonitorViewport();
        refreshHistoryBadgeCount();
        initCloudMallHeaderLink();
        syncYouTubeDirectStatus();
        loadVdoNinjaConfig();
        loadYouTubeOAuthConfig();
        syncStudioHostViewMode();

        if (!isSubWindowRole()) {
            syncMobileCameraAutoConnect();
            setInterval(syncMobileCameraAutoConnect, 1500);
        }
        setInterval(syncYouTubeDirectStatus, 1500);
        setInterval(loadVdoNinjaConfig, 4000);
        setInterval(syncStudioHostViewMode, 3000);
    });
})(window);
