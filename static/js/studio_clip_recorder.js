/**
 * 골라방 LIVE — R4 리허설 10초 테스트 녹화 & 9:16 숏폼 하이라이트 클립 녹화 엔진
 * - 독립적인 30fps 720x1280 오프스크린 캔버스(#clipVerticalCanvas) 합성 루프
 * - 방송 전 10초 리허설 녹화 + 즉시 재생/다운로드/재촬영
 * - 30초/60초 스태거드 이중 MediaRecorder(recA / recB) 링 버퍼 (EBML 헤더 무결성 보장)
 * - 브라우저 즉시 다운로드(golabang_clip_<ts>.webm) + 테넌트별 클립 보관함 업로드/조회/삭제
 */
(function (global) {
    'use strict';

    const CLIP_WIDTH = 720;
    const CLIP_HEIGHT = 1280;
    const VIDEO_BITRATE = 1800000;
    const REHEARSAL_DURATION_MS = 10000;

    const toast = (msg) => {
        if (typeof global.showToast === 'function') global.showToast(msg);
    };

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
        if (videoEl.readyState < 2 || !(videoEl.videoWidth > 0) || !(videoEl.videoHeight > 0)) return false;
        const stream = videoEl.srcObject;
        if (!stream || typeof stream.getVideoTracks !== 'function') return false;
        return stream.getVideoTracks().some((t) => t && t.readyState === 'live');
    }

    function isSubWindowRole() {
        return Boolean(global.UnifiedStudio && global.UnifiedStudio.isWindowSubRole);
    }

    // ------------------------------------------------------------------
    // 1. 720x1280 9:16 오프스크린 캔버스 및 독립 30fps 드로우 루프
    // ------------------------------------------------------------------
    let clipCanvas = null;
    let clipCtx = null;
    let drawLoopTimer = null;

    function ensureVerticalCanvas() {
        if (clipCanvas && clipCtx) return clipCanvas;
        let el = document.getElementById('clipVerticalCanvas');
        if (!el) {
            el = document.createElement('canvas');
            el.id = 'clipVerticalCanvas';
            el.style.display = 'none';
            if (document.body) {
                document.body.appendChild(el);
            }
        }
        el.width = CLIP_WIDTH;
        el.height = CLIP_HEIGHT;
        clipCanvas = el;
        clipCtx = el.getContext('2d');
        return clipCanvas;
    }

    function getPinnedProductTitleForCanvas() {
        const nameEl = document.getElementById('stockCardName');
        if (nameEl && nameEl.innerText && nameEl.innerText.trim() && nameEl.innerText.trim() !== '-') {
            return nameEl.innerText.trim();
        }
        const sel = document.getElementById('productSelect');
        if (sel && sel.value && sel.options && sel.selectedIndex >= 0) {
            const optText = (sel.options[sel.selectedIndex].text || '').trim();
            if (optText && !optText.includes('--')) return optText;
        }
        return '';
    }

    function pickActiveVideoOrImageSource() {
        const monVid = document.getElementById('monitorVideo');
        if (hasLiveVideoElement(monVid)) {
            return { el: monVid, w: monVid.videoWidth, h: monVid.videoHeight };
        }
        const mv1Vid = document.getElementById('cam1MultiviewVideo');
        if (hasLiveVideoElement(mv1Vid)) {
            return { el: mv1Vid, w: mv1Vid.videoWidth, h: mv1Vid.videoHeight };
        }
        const mv2Vid = document.getElementById('cam2MultiviewVideo');
        if (hasLiveVideoElement(mv2Vid)) {
            return { el: mv2Vid, w: mv2Vid.videoWidth, h: mv2Vid.videoHeight };
        }
        const tel = typeof global.getStudioTelemetryState === 'function' ? global.getStudioTelemetryState() : null;
        if (tel && tel.isCameraConnected) {
            const monImg = document.getElementById('monitorStreamImg');
            if (monImg && monImg.style.display !== 'none' && monImg.complete && monImg.naturalWidth > 0 && monImg.naturalHeight > 0) {
                return { el: monImg, w: monImg.naturalWidth, h: monImg.naturalHeight };
            }
            const mv1Img = document.getElementById('cam1MultiviewImg');
            if (mv1Img && mv1Img.style.display !== 'none' && mv1Img.complete && mv1Img.naturalWidth > 0 && mv1Img.naturalHeight > 0) {
                return { el: mv1Img, w: mv1Img.naturalWidth, h: mv1Img.naturalHeight };
            }
        }
        return null;
    }

    function drawAstryxFallbackFrame(ctx) {
        const grad = ctx.createLinearGradient(0, 0, 0, CLIP_HEIGHT);
        grad.addColorStop(0, '#0f172a');
        grad.addColorStop(0.55, '#1e1b4b');
        grad.addColorStop(1, '#0f172a');
        ctx.fillStyle = grad;
        ctx.fillRect(0, 0, CLIP_WIDTH, CLIP_HEIGHT);

        // 테두리 포인트 라인
        ctx.strokeStyle = 'rgba(79, 70, 229, 0.55)';
        ctx.lineWidth = 4;
        ctx.strokeRect(24, 24, CLIP_WIDTH - 48, CLIP_HEIGHT - 48);

        // 상단 브랜드 배지
        ctx.fillStyle = '#4f46e5';
        ctx.beginPath();
        if (typeof ctx.roundRect === 'function') {
            ctx.roundRect(220, 440, 280, 56, 28);
        } else {
            ctx.rect(220, 440, 280, 56);
        }
        ctx.fill();

        ctx.fillStyle = '#ffffff';
        ctx.font = '800 24px Pretendard, sans-serif';
        ctx.textAlign = 'center';
        ctx.textBaseline = 'middle';
        ctx.fillText('골라방 LIVE', CLIP_WIDTH / 2, 469);

        // 메인 안내 문구
        ctx.fillStyle = '#f8fafc';
        ctx.font = '900 34px Pretendard, sans-serif';
        ctx.fillText('골라방 LIVE — 방송 준비 화면', CLIP_WIDTH / 2, 565);

        // 현재 시각
        const now = new Date();
        const timeStr = `${String(now.getHours()).padStart(2, '0')}:${String(now.getMinutes()).padStart(2, '0')}:${String(now.getSeconds()).padStart(2, '0')}`;
        ctx.fillStyle = '#cbd5e1';
        ctx.font = '700 28px monospace';
        ctx.fillText(timeStr, CLIP_WIDTH / 2, 635);

        // 선택된 상품명 표시
        const productTitle = getPinnedProductTitleForCanvas();
        if (productTitle) {
            ctx.fillStyle = 'rgba(255, 255, 255, 0.1)';
            ctx.fillRect(72, 705, CLIP_WIDTH - 144, 72);
            ctx.fillStyle = '#a5b4fc';
            ctx.font = '700 22px Pretendard, sans-serif';
            const clipped = productTitle.length > 24 ? productTitle.slice(0, 23) + '…' : productTitle;
            ctx.fillText(`📌 ${clipped}`, CLIP_WIDTH / 2, 742);
        }

        ctx.textAlign = 'left';
        ctx.textBaseline = 'alphabetic';
    }

    function drawClipVerticalFrame() {
        const canvas = ensureVerticalCanvas();
        const ctx = clipCtx;
        if (!canvas || !ctx) return;

        let drewSource = false;
        const src = pickActiveVideoOrImageSource();
        if (src) {
            try {
                const srcRatio = src.w / src.h;
                const dstRatio = CLIP_WIDTH / CLIP_HEIGHT;
                let sx = 0, sy = 0, sw = src.w, sh = src.h;
                if (srcRatio > dstRatio) {
                    sw = src.h * dstRatio;
                    sx = (src.w - sw) / 2;
                } else {
                    sh = src.w / dstRatio;
                    sy = (src.h - sh) / 2;
                }
                ctx.drawImage(src.el, sx, sy, sw, sh, 0, 0, CLIP_WIDTH, CLIP_HEIGHT);
                drewSource = true;
            } catch (e) {
                drewSource = false;
            }
        }

        if (!drewSource) {
            drawAstryxFallbackFrame(ctx);
        }
    }

    function startVerticalCanvasLoop() {
        ensureVerticalCanvas();
        if (drawLoopTimer) return;
        drawClipVerticalFrame();
        drawLoopTimer = setInterval(drawClipVerticalFrame, 33);
    }

    function stopVerticalCanvasLoop() {
        if (ringBufferActive) return false;
        if (drawLoopTimer) {
            clearInterval(drawLoopTimer);
            drawLoopTimer = null;
        }
        return true;
    }

    // ------------------------------------------------------------------
    // 2. 캡처 스트림 & MediaRecorder 유틸리티
    // ------------------------------------------------------------------
    function pickSupportedMimeType(hasAudio = false) {
        if (typeof global.MediaRecorder !== 'function' || typeof global.MediaRecorder.isTypeSupported !== 'function') {
            return '';
        }
        const candidates = hasAudio
            ? [
                'video/webm;codecs=vp9,opus',
                'video/webm;codecs=vp8,opus',
                'video/webm;codecs=vp9',
                'video/webm;codecs=vp8',
                'video/webm'
            ]
            : [
                'video/webm;codecs=vp9',
                'video/webm;codecs=vp8',
                'video/webm'
            ];
        for (const mt of candidates) {
            try {
                if (global.MediaRecorder.isTypeSupported(mt)) return mt;
            } catch (e) {}
        }
        return '';
    }

    function buildCombinedCaptureStream() {
        const canvas = ensureVerticalCanvas();
        drawClipVerticalFrame();
        if (typeof canvas.captureStream !== 'function') {
            throw new Error('현재 브라우저에서 캔버스 영상 캡처를 지원하지 않습니다.');
        }
        const videoStream = canvas.captureStream(30);
        const tracks = [...videoStream.getVideoTracks()];

        let audioStream = null;
        if (global.StudioAudioMixer && typeof global.StudioAudioMixer.getMixedAudioStream === 'function') {
            audioStream = global.StudioAudioMixer.getMixedAudioStream(false);
        }
        if ((!audioStream || audioStream.getAudioTracks().length === 0) && typeof global.getStudioMicStream === 'function') {
            audioStream = global.getStudioMicStream();
        }
        if (audioStream && typeof audioStream.getAudioTracks === 'function') {
            audioStream.getAudioTracks().forEach((t) => {
                if (t && t.readyState === 'live') tracks.push(t);
            });
        }
        return new MediaStream(tracks);
    }

    function createConfiguredRecorder(stream) {
        const hasAudio = Boolean(stream && typeof stream.getAudioTracks === 'function' && stream.getAudioTracks().length > 0);
        const mimeType = pickSupportedMimeType(hasAudio);
        const opts = { videoBitsPerSecond: VIDEO_BITRATE };
        if (mimeType) opts.mimeType = mimeType;
        try {
            return { recorder: new MediaRecorder(stream, opts), mimeType: mimeType || 'video/webm' };
        } catch (e) {
            return { recorder: new MediaRecorder(stream), mimeType: 'video/webm' };
        }
    }

    function triggerBlobDownload(blob, filename) {
        const url = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url;
        a.download = filename;
        a.style.display = 'none';
        document.body.appendChild(a);
        a.click();
        setTimeout(() => {
            a.remove();
            URL.revokeObjectURL(url);
        }, 4000);
    }

    function formatTimestampTag() {
        const d = new Date();
        const pad = (n) => String(n).padStart(2, '0');
        return `${d.getFullYear()}${pad(d.getMonth() + 1)}${pad(d.getDate())}_${pad(d.getHours())}${pad(d.getMinutes())}${pad(d.getSeconds())}`;
    }

    // ------------------------------------------------------------------
    // 3. 방송 전 10초 리허설 테스트 녹화 (마법사 5단계 임베디드 엔진)
    // ------------------------------------------------------------------
    let rehearsalRecorder = null;
    let rehearsalStream = null;
    let rehearsalChunks = [];
    let rehearsalBlob = null;
    let rehearsalBlobUrl = '';
    let rehearsalStartTs = 0;
    let rehearsalLastElapsedMs = 0;
    let rehearsalTickTimer = null;
    let rehearsalAutoStopTimer = null;
    let rehearsalMime = 'video/webm';
    let rehearsalActive = false;
    let rehearsalStarting = false;
    let rehearsalSessionToken = 0;
    let activeRehearsalToken = 0;
    const cancelledRehearsalTokens = new Set();

    function markTokenCancelled(token) {
        if (!token) return;
        if (cancelledRehearsalTokens.size >= 32) {
            const first = cancelledRehearsalTokens.values().next().value;
            if (first !== undefined) cancelledRehearsalTokens.delete(first);
        }
        cancelledRehearsalTokens.add(token);
    }

    function isRehearsalRecording() {
        const tokenAlive = activeRehearsalToken !== 0 && !cancelledRehearsalTokens.has(activeRehearsalToken);
        if (!tokenAlive) return false;
        return Boolean(
            rehearsalStarting
            || rehearsalActive
            || (rehearsalRecorder && rehearsalRecorder.state === 'recording')
        );
    }

    function hasRehearsalRecording() {
        return Boolean(rehearsalBlob && rehearsalBlobUrl);
    }

    function notifyRehearsalState(recording, hasResult) {
        if (global.StudioAssist && typeof global.StudioAssist.onRehearsalStateChange === 'function') {
            try {
                global.StudioAssist.onRehearsalStateChange({
                    recording: Boolean(recording),
                    hasResult: Boolean(hasResult)
                });
            } catch (e) {}
        }
    }

    function updateRehearsalCountdownUI(elapsedMs) {
        const el = document.getElementById('rehearsalCountdownText');
        if (!el) return;
        const clampedSec = Math.min(10, Math.floor(Math.max(0, elapsedMs) / 1000));
        el.innerText = `00:${String(clampedSec).padStart(2, '0')} / 00:10`;
    }

    function setRehearsalButtonsState(recording, hasResult) {
        const btnStart = document.getElementById('btnStartRehearsal');
        const btnStop = document.getElementById('btnStopRehearsal');
        const btnDl = document.getElementById('btnDownloadRehearsal');
        if (btnStart) {
            btnStart.disabled = !!recording;
            btnStart.innerText = recording ? '⏺️ 녹화 중...' : (hasResult ? '🔄 다시 촬영' : '🔴 10초 녹화 시작');
        }
        if (btnStop) {
            btnStop.disabled = !recording;
        }
        if (btnDl) {
            btnDl.disabled = !!recording || !hasResult;
        }
    }

    function prepareRehearsalStepUI() {
        hasUserGesture = true;
        startVerticalCanvasLoop();
        const recording = isRehearsalRecording();
        const hasResult = hasRehearsalRecording();
        if (!recording) {
            updateRehearsalCountdownUI(hasResult ? rehearsalLastElapsedMs : 0);
            setRehearsalButtonsState(false, hasResult);
            const playVid = document.getElementById('rehearsalPlaybackVideo');
            if (playVid && !hasResult) {
                playVid.pause();
                playVid.removeAttribute('src');
                try { playVid.load(); } catch (e) {}
            }
        }
        notifyRehearsalState(recording, hasResult);
    }

    async function startRehearsalRecording() {
        hasUserGesture = true;
        if (typeof global.MediaRecorder !== 'function') {
            toast('현재 브라우저에서 녹화 기능을 지원하지 않습니다.');
            return;
        }
        if (isRehearsalRecording()) {
            return;
        }

        const myToken = ++rehearsalSessionToken;
        activeRehearsalToken = myToken;
        rehearsalStarting = true;

        const hadActiveSlots = Boolean(
            (slots.A.recorder && slots.A.recorder.state === 'recording')
            || (slots.B.recorder && slots.B.recorder.state === 'recording')
        );
        if (ringBufferActive || hadActiveSlots) {
            stopRollingClipRingBuffer();
            if (hadActiveSlots) {
                await new Promise((r) => setTimeout(r, 160));
            }
        }

        if (myToken !== activeRehearsalToken || cancelledRehearsalTokens.has(myToken)) {
            cancelledRehearsalTokens.delete(myToken);
            if (activeRehearsalToken === 0) {
                rehearsalStarting = false;
                rehearsalActive = false;
                stopVerticalCanvasLoop();
                setRehearsalButtonsState(false, hasRehearsalRecording());
                notifyRehearsalState(false, hasRehearsalRecording());
            }
            return;
        }

        rehearsalStarting = false;

        // 방송 시작 전에도 30fps 캔버스 합성 루프가 반드시 동작해야 정지 프레임 1장만 녹화되지 않음
        startVerticalCanvasLoop();
        rehearsalActive = true;

        if (rehearsalBlobUrl) {
            try { URL.revokeObjectURL(rehearsalBlobUrl); } catch (e) {}
            rehearsalBlobUrl = '';
        }
        rehearsalBlob = null;
        rehearsalChunks = [];
        rehearsalLastElapsedMs = 0;

        const vid = document.getElementById('rehearsalPlaybackVideo');
        if (vid) {
            vid.pause();
            vid.removeAttribute('src');
            try { vid.load(); } catch (e) {}
        }

        let localStream = null;
        let localRecorder = null;
        const localChunks = [];
        let localMime = 'video/webm';

        try {
            localStream = buildCombinedCaptureStream();
            const created = createConfiguredRecorder(localStream);
            localRecorder = created.recorder;
            localMime = created.mimeType;

            rehearsalStream = localStream;
            rehearsalRecorder = localRecorder;
            rehearsalChunks = localChunks;
            rehearsalMime = localMime;

            localRecorder.ondataavailable = (ev) => {
                if (ev && ev.data && ev.data.size > 0 && myToken === activeRehearsalToken && !cancelledRehearsalTokens.has(myToken)) {
                    localChunks.push(ev.data);
                }
            };

            localRecorder.onstop = () => {
                if (localStream) {
                    localStream.getVideoTracks().forEach((t) => { try { t.stop(); } catch (e) {} });
                }

                const wasCancelled = cancelledRehearsalTokens.has(myToken);
                cancelledRehearsalTokens.delete(myToken);
                const isCurrentRun = (myToken === activeRehearsalToken) && !wasCancelled;

                if (!isCurrentRun) {
                    // 다른 새 녹화(rec2)가 이미 시작되었으면 현재 전역 상태/타이머/스트림을 건드리지 않음
                    if (activeRehearsalToken === 0) {
                        rehearsalActive = false;
                        rehearsalStarting = false;
                        if (rehearsalTickTimer) {
                            clearInterval(rehearsalTickTimer);
                            rehearsalTickTimer = null;
                        }
                        if (rehearsalAutoStopTimer) {
                            clearTimeout(rehearsalAutoStopTimer);
                            rehearsalAutoStopTimer = null;
                        }
                        rehearsalStream = null;
                        rehearsalRecorder = null;
                        rehearsalChunks = [];
                        rehearsalLastElapsedMs = 0;
                        updateRehearsalCountdownUI(0);
                        setRehearsalButtonsState(false, hasRehearsalRecording());
                        stopVerticalCanvasLoop();
                        notifyRehearsalState(false, hasRehearsalRecording());
                    }
                    return;
                }

                rehearsalActive = false;
                rehearsalStarting = false;
                activeRehearsalToken = 0;
                if (rehearsalTickTimer) {
                    clearInterval(rehearsalTickTimer);
                    rehearsalTickTimer = null;
                }
                if (rehearsalAutoStopTimer) {
                    clearTimeout(rehearsalAutoStopTimer);
                    rehearsalAutoStopTimer = null;
                }
                rehearsalStream = null;
                rehearsalRecorder = null;

                const elapsed = Date.now() - rehearsalStartTs;
                rehearsalLastElapsedMs = Math.min(REHEARSAL_DURATION_MS, Math.max(elapsed, 1000));
                updateRehearsalCountdownUI(rehearsalLastElapsedMs);

                rehearsalBlob = new Blob(localChunks, { type: localMime || 'video/webm' });
                rehearsalBlobUrl = URL.createObjectURL(rehearsalBlob);
                const playVid = document.getElementById('rehearsalPlaybackVideo');
                if (playVid) {
                    playVid.src = rehearsalBlobUrl;
                    playVid.controls = true;
                    playVid.playsInline = true;
                }
                setRehearsalButtonsState(false, true);
                notifyRehearsalState(false, true);
                toast('✅ 10초 리허설 녹화가 완료되었습니다. 아래에서 화면과 목소리를 확인하세요.');
            };

            rehearsalStartTs = Date.now();
            updateRehearsalCountdownUI(0);
            setRehearsalButtonsState(true, false);
            notifyRehearsalState(true, false);
            localRecorder.start(250);

            rehearsalTickTimer = setInterval(() => {
                if (myToken !== activeRehearsalToken) return;
                updateRehearsalCountdownUI(Date.now() - rehearsalStartTs);
            }, 200);

            rehearsalAutoStopTimer = setTimeout(() => {
                if (myToken !== activeRehearsalToken) return;
                stopRehearsalRecording();
            }, REHEARSAL_DURATION_MS);
        } catch (err) {
            if (localStream) {
                localStream.getVideoTracks().forEach((t) => { try { t.stop(); } catch (e) {} });
            }
            if (myToken === activeRehearsalToken) {
                rehearsalActive = false;
                rehearsalStarting = false;
                activeRehearsalToken = 0;
                rehearsalStream = null;
                rehearsalRecorder = null;
                setRehearsalButtonsState(false, hasRehearsalRecording());
                stopVerticalCanvasLoop();
                notifyRehearsalState(false, hasRehearsalRecording());
            }
            toast('리허설 녹화를 시작할 수 없습니다: ' + (err && err.message ? err.message : '오류'));
        }
    }

    function stopRehearsalRecording(options = {}) {
        const isCancel = Boolean(options && (options.cancel || options.silent));
        if (rehearsalTickTimer) {
            clearInterval(rehearsalTickTimer);
            rehearsalTickTimer = null;
        }
        if (rehearsalAutoStopTimer) {
            clearTimeout(rehearsalAutoStopTimer);
            rehearsalAutoStopTimer = null;
        }

        if (isCancel) {
            const tokenToCancel = activeRehearsalToken;
            markTokenCancelled(tokenToCancel);
            activeRehearsalToken = 0;
            rehearsalStarting = false;
            rehearsalActive = false;

            const recToStop = rehearsalRecorder;
            const streamToStop = rehearsalStream;
            rehearsalRecorder = null;
            rehearsalStream = null;
            rehearsalChunks = [];

            if (recToStop && recToStop.state === 'recording') {
                try {
                    recToStop.stop();
                } catch (e) {}
            } else if (streamToStop) {
                streamToStop.getVideoTracks().forEach((t) => { try { t.stop(); } catch (e) {} });
            }

            if (!hasRehearsalRecording()) {
                rehearsalLastElapsedMs = 0;
                updateRehearsalCountdownUI(0);
            }
            setRehearsalButtonsState(false, hasRehearsalRecording());
            stopVerticalCanvasLoop();
            notifyRehearsalState(false, hasRehearsalRecording());
            return;
        }

        if (rehearsalRecorder && rehearsalRecorder.state === 'recording') {
            try {
                rehearsalRecorder.stop();
            } catch (e) {}
        }
    }

    function downloadRehearsalRecording() {
        if (!rehearsalBlob) {
            toast('저장할 리허설 녹화 영상이 아직 없습니다.');
            return;
        }
        triggerBlobDownload(rehearsalBlob, `golabang_rehearsal_${formatTimestampTag()}.webm`);
        toast('💾 리허설 영상이 다운로드되었습니다.');
    }

    // ------------------------------------------------------------------
    // 4. 스태거드 이중 MediaRecorder(recA / recB) 링 버퍼 & 9:16 클립 저장
    // ------------------------------------------------------------------
    const slots = {
        A: { recorder: null, stream: null, chunks: [], startedAt: 0, mimeType: 'video/webm', stoppingForSave: false },
        B: { recorder: null, stream: null, chunks: [], startedAt: 0, mimeType: 'video/webm', stoppingForSave: false }
    };
    let staggerStartTimer = null;
    let rotationMonitorTimer = null;
    let isSavingClip = false;
    let ringBufferActive = false;
    let hasUserGesture = false;
    let liveAutoStartPollTimer = null;

    function updateClipBufferStatusBadge(active) {
        const bufBadge = document.getElementById('clipBufferStatusBadge');
        if (!bufBadge) return;
        bufBadge.innerText = active
            ? '9:16 링버퍼 녹화 중'
            : '대기 중 (방송 시작 또는 클립 클릭 시 자동 가동)';
    }

    function getClipWindowSec() {
        const sel = document.getElementById('clipWindowSecSelect');
        const val = parseInt(sel ? sel.value : '30', 10);
        return val === 60 ? 60 : 30;
    }

    function startRecorderSlot(slotName) {
        if (typeof global.MediaRecorder !== 'function') return false;
        const slot = slots[slotName];
        if (!slot) return false;
        stopRecorderSlotDiscard(slotName);

        try {
            const stream = buildCombinedCaptureStream();
            const created = createConfiguredRecorder(stream);
            slot.stream = stream;
            slot.recorder = created.recorder;
            slot.mimeType = created.mimeType;
            slot.chunks = [];
            slot.startedAt = Date.now();
            slot.stoppingForSave = false;

            slot.recorder.ondataavailable = (ev) => {
                if (ev && ev.data && ev.data.size > 0) {
                    slot.chunks.push(ev.data);
                }
            };

            slot.recorder.onstop = () => {
                if (slot.stream) {
                    slot.stream.getVideoTracks().forEach((t) => { try { t.stop(); } catch (e) {} });
                    slot.stream = null;
                }
            };

            slot.recorder.start(250);
            return true;
        } catch (e) {
            slot.recorder = null;
            return false;
        }
    }

    function stopRecorderSlotDiscard(slotName) {
        const slot = slots[slotName];
        if (!slot) return;
        const streamToStop = slot.stream;
        slot.stream = null;
        if (slot.recorder && slot.recorder.state === 'recording') {
            slot.recorder.onstop = () => {
                if (streamToStop) {
                    streamToStop.getVideoTracks().forEach((t) => { try { t.stop(); } catch (e) {} });
                }
            };
            try { slot.recorder.stop(); } catch (e) {}
        } else if (streamToStop) {
            streamToStop.getVideoTracks().forEach((t) => { try { t.stop(); } catch (e) {} });
        }
        slot.recorder = null;
        slot.chunks = [];
        slot.startedAt = 0;
        slot.stoppingForSave = false;
    }

    function stopRollingClipRingBuffer() {
        ringBufferActive = false;
        if (staggerStartTimer) {
            clearTimeout(staggerStartTimer);
            staggerStartTimer = null;
        }
        if (rotationMonitorTimer) {
            clearInterval(rotationMonitorTimer);
            rotationMonitorTimer = null;
        }
        stopRecorderSlotDiscard('A');
        stopRecorderSlotDiscard('B');
        updateClipBufferStatusBadge(false);
    }

    function startRollingClipRingBuffer() {
        if (typeof global.MediaRecorder !== 'function') return false;
        hasUserGesture = true;
        startVerticalCanvasLoop();

        if (staggerStartTimer) {
            clearTimeout(staggerStartTimer);
            staggerStartTimer = null;
        }
        if (rotationMonitorTimer) {
            clearInterval(rotationMonitorTimer);
            rotationMonitorTimer = null;
        }

        const windowMs = getClipWindowSec() * 1000;
        const okA = startRecorderSlot('A');
        ringBufferActive = !!okA;
        updateClipBufferStatusBadge(ringBufferActive);

        staggerStartTimer = setTimeout(() => {
            startRecorderSlot('B');
        }, Math.round(windowMs / 2));

        rotationMonitorTimer = setInterval(() => {
            if (!ringBufferActive || rehearsalActive) return;
            const wMs = getClipWindowSec() * 1000;
            const now = Date.now();
            const aActive = slots.A.recorder && slots.A.recorder.state === 'recording' && !slots.A.stoppingForSave;
            const bActive = slots.B.recorder && slots.B.recorder.state === 'recording' && !slots.B.stoppingForSave;
            const ageA = aActive ? (now - slots.A.startedAt) : 0;
            const ageB = bActive ? (now - slots.B.startedAt) : 0;

            if (aActive && ageA >= wMs * 2 && bActive && ageB >= wMs) {
                stopRecorderSlotDiscard('A');
                setTimeout(() => { if (ringBufferActive && !rehearsalActive) startRecorderSlot('A'); }, 350);
            } else if (bActive && ageB >= wMs * 2 && aActive && ageA >= wMs) {
                stopRecorderSlotDiscard('B');
                setTimeout(() => { if (ringBufferActive && !rehearsalActive) startRecorderSlot('B'); }, 350);
            } else if (!aActive && !slots.A.stoppingForSave && bActive && ageB >= wMs / 2) {
                startRecorderSlot('A');
            } else if (!bActive && !slots.B.stoppingForSave && aActive && ageA >= wMs / 2) {
                startRecorderSlot('B');
            }
        }, 1000);
        return ringBufferActive;
    }

    function chooseRecorderSlotForSave(windowMs) {
        const now = Date.now();
        const candidates = ['A', 'B'].map((name) => {
            const s = slots[name];
            const active = Boolean(s.recorder && s.recorder.state === 'recording' && !s.stoppingForSave);
            return {
                name,
                active,
                elapsed: active ? (now - s.startedAt) : 0
            };
        }).filter((c) => c.active);

        if (candidates.length === 0) return null;

        // 1순위: [windowSec, 2 * windowSec] 구간에 들어온 레코더 중 windowSec에 가장 가까운 것
        const inWindow = candidates.filter((c) => c.elapsed >= windowMs && c.elapsed <= windowMs * 2.15);
        if (inWindow.length > 0) {
            inWindow.sort((x, y) => Math.abs(x.elapsed - windowMs) - Math.abs(y.elapsed - windowMs));
            return inWindow[0].name;
        }

        // 2순위: 아직 windowSec에 도달하지 않았으면 가장 오래 녹화된 레코더
        candidates.sort((x, y) => y.elapsed - x.elapsed);
        return candidates[0].name;
    }

    function finalizeSlotToBlob(slotName) {
        return new Promise((resolve, reject) => {
            const slot = slots[slotName];
            if (!slot || !slot.recorder || slot.recorder.state !== 'recording') {
                return reject(new Error('활성 녹화 버퍼가 없습니다.'));
            }
            slot.stoppingForSave = true;
            const rec = slot.recorder;
            const mimeType = slot.mimeType || 'video/webm';
            const startedAt = slot.startedAt;
            const chunksRef = slot.chunks;

            rec.onstop = () => {
                if (slot.stream) {
                    slot.stream.getVideoTracks().forEach((t) => { try { t.stop(); } catch (e) {} });
                    slot.stream = null;
                }
                const blob = new Blob(chunksRef, { type: mimeType });
                const durationSec = Math.max(1.0, Number(((Date.now() - startedAt) / 1000).toFixed(1)));
                slot.recorder = null;
                slot.chunks = [];
                slot.startedAt = 0;
                slot.stoppingForSave = false;
                resolve({ blob, durationSec, mimeType });
            };

            try {
                rec.stop();
            } catch (e) {
                slot.stoppingForSave = false;
                reject(e);
            }
        });
    }

    async function saveHighlightClip() {
        if (isSavingClip) {
            toast('하이라이트 클립을 이미 저장 중입니다...');
            return null;
        }
        if (typeof global.MediaRecorder !== 'function') {
            toast('현재 브라우저에서 하이라이트 클립 녹화를 지원하지 않습니다.');
            return null;
        }

        isSavingClip = true;
        const btnCard = document.getElementById('btnSaveHighlightClip');
        const btnQuick = document.getElementById('btnQuickSaveClip');
        const setSavingBtn = (saving) => {
            if (btnCard) {
                btnCard.disabled = saving;
                btnCard.innerText = saving ? '⏳ 9:16 클립 생성 중...' : '✂️ 9:16 클립 저장';
            }
            if (btnQuick) {
                btnQuick.disabled = saving;
                btnQuick.innerText = saving ? '⏳ 저장 중...' : '✂️ 9:16 클립 저장';
            }
        };
        setSavingBtn(true);

        try {
            hasUserGesture = true;
            startVerticalCanvasLoop();
            const windowSec = getClipWindowSec();
            const windowMs = windowSec * 1000;

            let chosenSlot = chooseRecorderSlotForSave(windowMs);
            if (!chosenSlot) {
                startRollingClipRingBuffer();
                await new Promise((r) => setTimeout(r, 550));
                chosenSlot = chooseRecorderSlotForSave(windowMs);
            } else {
                const elapsed = Date.now() - slots[chosenSlot].startedAt;
                if (elapsed < 450) {
                    await new Promise((r) => setTimeout(r, 450 - elapsed));
                }
            }

            if (!chosenSlot) {
                throw new Error('클립 녹화 버퍼를 초기화하지 못했습니다.');
            }

            const { blob, durationSec } = await finalizeSlotToBlob(chosenSlot);
            setTimeout(() => {
                if (ringBufferActive && !rehearsalActive) {
                    startRecorderSlot(chosenSlot);
                }
            }, 350);

            if (!blob || blob.size === 0) {
                throw new Error('생성된 영상 클립이 비어 있습니다.');
            }

            const tsTag = formatTimestampTag();
            const filename = `golabang_clip_${tsTag}.webm`;
            triggerBlobDownload(blob, filename);

            const productName = getPinnedProductTitleForCanvas();
            const sessionTitle = document.getElementById('simulcastUnifiedTitleInput')?.value.trim() || '라이브 방송';
            const clipTitle = productName
                ? `${productName} 하이라이트 (${tsTag})`
                : `골라방 하이라이트 (${tsTag})`;

            const fd = new FormData();
            fd.append('file', blob, filename);
            fd.append('title', clipTitle);
            fd.append('duration_sec', String(durationSec));
            fd.append('clip_window_sec', String(windowSec));
            fd.append('aspect_ratio', '9:16');
            fd.append('width', String(CLIP_WIDTH));
            fd.append('height', String(CLIP_HEIGHT));
            fd.append('product_name', productName);
            fd.append('session_title', sessionTitle);

            const headers = {};
            const csrfTok = getCsrfToken();
            if (csrfTok) headers['X-CSRF-Token'] = csrfTok;

            const res = await fetch('/api/studio/clips', {
                method: 'POST',
                headers,
                body: fd
            });
            const data = await res.json();
            if (!res.ok || data.status === 'error') {
                toast(data.message || '클립이 다운로드되었으나 서버 보관함 저장에 실패했습니다.');
                return null;
            }

            await refreshClipArchiveList();
            toast(`✂️ 9:16 하이라이트 클립이 다운로드 및 보관함에 저장되었습니다!`);
            return data.clip || data;
        } catch (err) {
            toast('하이라이트 클립 저장 오류: ' + (err && err.message ? err.message : '알 수 없는 오류'));
            return null;
        } finally {
            isSavingClip = false;
            setSavingBtn(false);
        }
    }

    // ------------------------------------------------------------------
    // 5. 테넌트별 클립 보관함 모달 (#clipArchiveModal)
    // ------------------------------------------------------------------
    function openClipArchiveModal() {
        const modal = document.getElementById('clipArchiveModal');
        if (modal) modal.style.display = 'flex';
        refreshClipArchiveList();
    }

    function closeClipArchiveModal() {
        const previewVid = document.getElementById('clipPreviewVideo');
        if (previewVid) {
            previewVid.pause();
            previewVid.removeAttribute('src');
        }
        const modal = document.getElementById('clipArchiveModal');
        if (modal) modal.style.display = 'none';
    }

    function previewClipInModal(downloadUrl) {
        const previewVid = document.getElementById('clipPreviewVideo');
        if (!previewVid || !downloadUrl) return;
        const inlineUrl = downloadUrl.includes('?') ? `${downloadUrl}&inline=1` : `${downloadUrl}?inline=1`;
        previewVid.src = inlineUrl;
        previewVid.controls = true;
        previewVid.playsInline = true;
        previewVid.style.display = 'block';
        previewVid.play().catch(() => {});
    }

    async function deleteClipById(clipId) {
        if (!confirm('이 하이라이트 클립을 보관함에서 삭제하시겠습니까?')) return;
        const headers = {};
        const csrfTok = getCsrfToken();
        if (csrfTok) headers['X-CSRF-Token'] = csrfTok;
        try {
            const res = await fetch(`/api/studio/clips/${clipId}`, {
                method: 'DELETE',
                headers
            });
            const data = await res.json();
            if (!res.ok || data.status === 'error') {
                toast(data.message || '클립 삭제 실패');
                return;
            }
            await refreshClipArchiveList();
            toast('🗑️ 클립이 삭제되었습니다.');
        } catch (e) {
            toast('클립 삭제 오류: ' + e.message);
        }
    }

    function bindClipArchiveDelegation(listEl) {
        if (!listEl || listEl.dataset.clipArchiveDelegated) return;
        listEl.dataset.clipArchiveDelegated = '1';
        listEl.addEventListener('click', (ev) => {
            const btn = ev.target && ev.target.closest ? ev.target.closest('[data-clip-action]') : null;
            if (!btn) return;
            const action = btn.getAttribute('data-clip-action');
            if (action === 'preview') {
                previewClipInModal(btn.getAttribute('data-clip-url') || '');
            } else if (action === 'delete') {
                const rawId = Number(btn.getAttribute('data-clip-id'));
                if (Number.isFinite(rawId) && rawId > 0) deleteClipById(rawId);
            }
        });
    }

    async function refreshClipArchiveList() {
        const listEl = document.getElementById('clipArchiveList');
        if (!listEl) return;
        bindClipArchiveDelegation(listEl);
        try {
            const res = await fetch('/api/studio/clips');
            if (!res.ok) return;
            const data = await res.json();
            const clips = Array.isArray(data.clips) ? data.clips : [];
            if (clips.length === 0) {
                listEl.innerHTML = '<div style="padding:18px; text-align:center; color:#64748b; font-size:0.82rem;">저장된 9:16 하이라이트 클립이 아직 없습니다.</div>';
                return;
            }
            listEl.innerHTML = clips.map((c) => {
                const dlUrl = c.download_url || `/api/studio/clips/${c.id}/download`;
                const sizeMb = ((c.file_size || 0) / (1024 * 1024)).toFixed(2);
                const durStr = `${Number(c.duration_sec || 0).toFixed(1)}초`;
                return `
                    <div class="ax-clip-archive-row" style="display:flex; justify-content:space-between; align-items:center; gap:10px; padding:10px 12px; border:1px solid #e2e8f0; border-radius:10px; background:#f8fafc;">
                        <div style="min-width:0; flex:1;">
                            <div style="font-size:0.84rem; font-weight:800; color:#0f172a; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">${escapeHtml(c.title || '하이라이트 클립')}</div>
                            <div style="font-size:0.72rem; color:#64748b; margin-top:2px;">
                                ${escapeHtml(c.aspect_ratio || '9:16')} (${c.width || 720}×${c.height || 1280}) · ${durStr} · ${sizeMb}MB · ${escapeHtml(c.created_at || '')}
                            </div>
                        </div>
                        <div style="display:flex; align-items:center; gap:4px; flex-shrink:0;">
                            <button type="button" class="btn-guide-mini" data-clip-action="preview" data-clip-url="${escapeHtml(dlUrl)}">▶ 재생</button>
                            <a href="${escapeHtml(dlUrl)}" download class="btn-guide-mini" style="text-decoration:none;">⬇️ 저장</a>
                            <button type="button" class="btn-guide-mini" style="color:#b91c1c; border-color:#fecaca;" data-clip-action="delete" data-clip-id="${Number(c.id)}">🗑️ 삭제</button>
                        </div>
                    </div>
                `;
            }).join('');
        } catch (e) {
            listEl.innerHTML = '<div style="padding:14px; text-align:center; color:#dc2626; font-size:0.8rem;">클립 목록을 불러오지 못했습니다.</div>';
        }
    }

    const StudioClipRecorder = {
        startVerticalCanvasLoop,
        stopVerticalCanvasLoop,
        prepareRehearsalStepUI,
        startRehearsalRecording,
        stopRehearsalRecording,
        downloadRehearsalRecording,
        isRehearsalRecording,
        hasRehearsalRecording,
        startRollingClipRingBuffer,
        stopRollingClipRingBuffer,
        saveHighlightClip,
        openClipArchiveModal,
        closeClipArchiveModal,
        refreshClipArchiveList,
        previewClipInModal,
        deleteClipById
    };

    global.StudioClipRecorder = StudioClipRecorder;
    Object.assign(global, {
        startVerticalCanvasLoop,
        stopVerticalCanvasLoop,
        startRehearsalRecording,
        stopRehearsalRecording,
        downloadRehearsalRecording,
        saveHighlightClip,
        openClipArchiveModal,
        closeClipArchiveModal,
        refreshClipArchiveList
    });

    document.addEventListener('DOMContentLoaded', () => {
        if (isSubWindowRole()) return;
        ensureVerticalCanvas();
        updateClipBufferStatusBadge(false);

        const markGesture = () => { hasUserGesture = true; };
        ['pointerdown', 'keydown', 'click'].forEach((evt) => {
            document.addEventListener(evt, markGesture, { once: true, capture: true, passive: true });
        });

        const winSel = document.getElementById('clipWindowSecSelect');
        if (winSel && !winSel.dataset.clipBound) {
            winSel.dataset.clipBound = '1';
            winSel.addEventListener('change', () => {
                if (ringBufferActive) startRollingClipRingBuffer();
            });
        }

        // 방송 송출이 실제로 시작되고 사용자 제스처가 발생한 뒤에만 링 버퍼 자동 가동
        if (!liveAutoStartPollTimer) {
            liveAutoStartPollTimer = setInterval(() => {
                if (ringBufferActive || !hasUserGesture) return;
                const tel = typeof global.getStudioTelemetryState === 'function' ? global.getStudioTelemetryState() : null;
                if (tel && (tel.isBroadcastLive || tel.isYouTubeRtmpActive)) {
                    startRollingClipRingBuffer();
                }
            }, 1500);
        }
    });
})(window);
