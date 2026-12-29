(function () {
    'use strict';

    if (window.MobileScreenWakeLock) return;

    const REACQUIRE_DELAY_MS = 400;
    const WATCHDOG_INTERVAL_MS = 20000;
    const CANVAS_TICK_INTERVAL_MS = 10000;
    const FALLBACK_VIDEO_ID = 'mobileKeepAwakeVideo';
    const GESTURE_EVENTS = ['touchstart', 'pointerdown', 'click', 'keydown'];

    let enabled = false;
    let isDisposed = false;
    let listenersBound = false;
    let acquireInFlight = false;
    let wakeLockSentinel = null;
    let reacquireTimer = null;
    let watchdogTimer = null;

    let fallbackVideo = null;
    let fallbackCanvas = null;
    let fallbackStream = null;
    let fallbackTickTimer = null;
    let fallbackTickFlag = false;

    function isWakeLockSupported() {
        return !!(
            typeof navigator !== 'undefined' &&
            navigator.wakeLock &&
            typeof navigator.wakeLock.request === 'function'
        );
    }

    function isWakeLockActive() {
        return !!(wakeLockSentinel && !wakeLockSentinel.released);
    }

    function isFallbackVideoPlaying() {
        return !!(fallbackVideo && fallbackVideo.isConnected && !fallbackVideo.paused && !fallbackVideo.ended);
    }

    function isDocumentVisible() {
        return typeof document === 'undefined' || document.visibilityState === 'visible';
    }

    function clearReacquireTimer() {
        if (reacquireTimer !== null) {
            clearTimeout(reacquireTimer);
            reacquireTimer = null;
        }
    }

    function stopFallbackVideo() {
        if (fallbackTickTimer !== null) {
            clearInterval(fallbackTickTimer);
            fallbackTickTimer = null;
        }
        if (fallbackVideo) {
            try {
                fallbackVideo.pause();
            } catch (e) {}
            try {
                fallbackVideo.srcObject = null;
            } catch (e) {}
            if (fallbackVideo.parentNode) {
                try {
                    fallbackVideo.parentNode.removeChild(fallbackVideo);
                } catch (e) {}
            }
            fallbackVideo = null;
        }
        if (fallbackStream) {
            try {
                const tracks = fallbackStream.getTracks();
                for (let i = 0; i < tracks.length; i++) {
                    try { tracks[i].stop(); } catch (e) {}
                }
            } catch (e) {}
            fallbackStream = null;
        }
        fallbackCanvas = null;
    }

    function drawFallbackTick() {
        if (!fallbackCanvas) return;
        try {
            const ctx = fallbackCanvas.getContext('2d');
            if (!ctx) return;
            fallbackTickFlag = !fallbackTickFlag;
            ctx.fillStyle = fallbackTickFlag ? '#010101' : '#020202';
            ctx.fillRect(0, 0, fallbackCanvas.width, fallbackCanvas.height);
        } catch (e) {}
    }

    function ensureFallbackVideo() {
        if (!enabled || isDisposed || !isDocumentVisible() || !document.body) return false;
        if (isFallbackVideoPlaying()) return true;

        try {
            if (!fallbackVideo || !fallbackVideo.isConnected) {
                const existing = document.getElementById(FALLBACK_VIDEO_ID);
                if (existing && existing.tagName === 'VIDEO') {
                    fallbackVideo = existing;
                } else {
                    fallbackVideo = document.createElement('video');
                    fallbackVideo.id = FALLBACK_VIDEO_ID;
                    fallbackVideo.setAttribute('playsinline', '');
                    fallbackVideo.setAttribute('webkit-playsinline', '');
                    fallbackVideo.setAttribute('muted', '');
                    fallbackVideo.setAttribute('loop', '');
                    fallbackVideo.setAttribute('aria-hidden', 'true');
                    fallbackVideo.setAttribute('tabindex', '-1');
                    fallbackVideo.muted = true;
                    fallbackVideo.defaultMuted = true;
                    fallbackVideo.playsInline = true;
                    fallbackVideo.loop = true;
                    try {
                        fallbackVideo.disablePictureInPicture = true;
                    } catch (e) {}
                    fallbackVideo.style.cssText =
                        'position:fixed;top:0;left:0;width:1px;height:1px;opacity:0.001;' +
                        'pointer-events:none;z-index:-1;border:0;margin:0;padding:0;overflow:hidden;';
                    document.body.appendChild(fallbackVideo);
                }
            }

            if (!fallbackStream) {
                fallbackCanvas = document.createElement('canvas');
                fallbackCanvas.width = 16;
                fallbackCanvas.height = 16;
                drawFallbackTick();

                if (typeof fallbackCanvas.captureStream === 'function') {
                    fallbackStream = fallbackCanvas.captureStream(1);
                }
                if (fallbackStream) {
                    try {
                        fallbackVideo.srcObject = fallbackStream;
                    } catch (e) {}
                }
            }

            if (fallbackTickTimer === null && fallbackCanvas) {
                fallbackTickTimer = setInterval(() => {
                    if (!enabled || isDisposed || !isDocumentVisible()) return;
                    drawFallbackTick();
                }, CANVAS_TICK_INTERVAL_MS);
            }

            if (fallbackVideo && typeof fallbackVideo.play === 'function') {
                const playPromise = fallbackVideo.play();
                if (playPromise && typeof playPromise.catch === 'function') {
                    playPromise.catch(() => {});
                }
            }
            return true;
        } catch (e) {
            return false;
        }
    }

    function scheduleReacquire() {
        clearReacquireTimer();
        if (!enabled || isDisposed || !isDocumentVisible()) return;
        reacquireTimer = setTimeout(() => {
            reacquireTimer = null;
            if (!enabled || isDisposed || !isDocumentVisible()) return;
            request();
        }, REACQUIRE_DELAY_MS);
    }

    function attachSentinelListener(sentinel) {
        if (!sentinel || typeof sentinel.addEventListener !== 'function') return;
        try {
            sentinel.addEventListener('release', () => {
                if (wakeLockSentinel === sentinel) {
                    wakeLockSentinel = null;
                }
                if (enabled && !isDisposed && isDocumentVisible()) {
                    scheduleReacquire();
                }
            });
        } catch (e) {}
    }

    async function request() {
        if (!enabled || isDisposed || !isDocumentVisible()) return false;
        if (isWakeLockActive()) {
            stopFallbackVideo();
            return true;
        }
        if (acquireInFlight) return false;

        if (!isWakeLockSupported()) {
            return ensureFallbackVideo();
        }

        acquireInFlight = true;
        try {
            const sentinel = await navigator.wakeLock.request('screen');
            if (!enabled || isDisposed || !isDocumentVisible()) {
                if (sentinel && typeof sentinel.release === 'function') {
                    try { await sentinel.release(); } catch (e) {}
                }
                return false;
            }
            wakeLockSentinel = sentinel;
            attachSentinelListener(sentinel);
            stopFallbackVideo();
            return true;
        } catch (e) {
            if (enabled && !isDisposed && isDocumentVisible()) {
                ensureFallbackVideo();
            }
            return false;
        } finally {
            acquireInFlight = false;
        }
    }

    function handleVisibilityChange() {
        if (!enabled || isDisposed) return;
        if (isDocumentVisible()) {
            request();
        }
    }

    function handleWindowFocusOrShow() {
        if (!enabled || isDisposed || !isDocumentVisible()) return;
        request();
    }

    function handleUserGesture() {
        if (!enabled || isDisposed || !isDocumentVisible()) return;
        if (isWakeLockActive() || isFallbackVideoPlaying()) return;
        request();
    }

    function handlePageUnload() {
        disable();
    }

    function bindListeners() {
        if (listenersBound) return;
        listenersBound = true;
        document.addEventListener('visibilitychange', handleVisibilityChange);
        window.addEventListener('focus', handleWindowFocusOrShow);
        window.addEventListener('pageshow', handleWindowFocusOrShow);
        window.addEventListener('pagehide', handlePageUnload);
        window.addEventListener('beforeunload', handlePageUnload);
        for (let i = 0; i < GESTURE_EVENTS.length; i++) {
            window.addEventListener(GESTURE_EVENTS[i], handleUserGesture, { passive: true });
        }
    }

    function unbindListeners() {
        if (!listenersBound) return;
        listenersBound = false;
        document.removeEventListener('visibilitychange', handleVisibilityChange);
        window.removeEventListener('focus', handleWindowFocusOrShow);
        window.removeEventListener('pageshow', handleWindowFocusOrShow);
        window.removeEventListener('pagehide', handlePageUnload);
        window.removeEventListener('beforeunload', handlePageUnload);
        for (let i = 0; i < GESTURE_EVENTS.length; i++) {
            window.removeEventListener(GESTURE_EVENTS[i], handleUserGesture);
        }
    }

    function startWatchdog() {
        if (watchdogTimer !== null) return;
        watchdogTimer = setInterval(() => {
            if (!enabled || isDisposed || !isDocumentVisible()) return;
            if (!isWakeLockActive() && !isFallbackVideoPlaying()) {
                request();
            }
        }, WATCHDOG_INTERVAL_MS);
    }

    function stopWatchdog() {
        if (watchdogTimer !== null) {
            clearInterval(watchdogTimer);
            watchdogTimer = null;
        }
    }

    function enable() {
        if (isDisposed) {
            isDisposed = false;
        }
        enabled = true;
        bindListeners();
        startWatchdog();
        return request();
    }

    function disable() {
        enabled = false;
        isDisposed = true;
        clearReacquireTimer();
        stopWatchdog();
        unbindListeners();
        stopFallbackVideo();
        if (wakeLockSentinel) {
            const sentinel = wakeLockSentinel;
            wakeLockSentinel = null;
            if (typeof sentinel.release === 'function') {
                try {
                    const p = sentinel.release();
                    if (p && typeof p.catch === 'function') {
                        p.catch(() => {});
                    }
                } catch (e) {}
            }
        }
    }

    function getStatus() {
        const wakeActive = isWakeLockActive();
        const fallbackActive = isFallbackVideoPlaying();
        return {
            enabled: enabled,
            active: wakeActive || fallbackActive,
            wakeLockActive: wakeActive,
            fallbackVideoActive: fallbackActive,
            wakeLockSupported: isWakeLockSupported()
        };
    }

    window.MobileScreenWakeLock = {
        enable: enable,
        request: request,
        disable: disable,
        getStatus: getStatus
    };
})();
