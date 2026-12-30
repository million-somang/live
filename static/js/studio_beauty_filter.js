/**
 * Live Bridge Studio Beauty & Product Filter Engine (Phase A + B + C)
 * - Phase A: Highlight-protected Product Glow, Auto WB, Selective Color Pop, YCbCr Skin Bilateral Smoothing,
 *            Skin Brightening, Rosy Tint, Integrated Subtle Unsharp (all 30fps GPU, zero extra server cost)
 * - Phase B: Lazy-loaded MediaPipe Face Landmarker (478 pts) -> Product-Safe V-Line Jaw, Face Slim, Eye Enlarge, Nose Slim
 * - Phase C: Lazy-loaded MediaPipe Pose + Selfie Segmenter -> Background-Locked Upper Body Slim (max 6%)
 */
(function (global) {
    'use strict';

    const BEAUTY_SLIDER_KEYS = [
        'productGlow',
        'colorPop',
        'skinSmooth',
        'skinBright',
        'rosyTint',
        'jawSlim',
        'faceSlim',
        'eyeEnlarge',
        'noseSlim',
        'bodySlim',
        'denoise',
        'lutIntensity'
    ];

    const LUT_PRESETS = {
        none: { label: '원본 톤', mode: 0 },
        dept_beauty: { label: '🏬 백화점 뷰티', mode: 1 },
        daylight_fashion: { label: '☀️ 자연광 패션', mode: 2 },
        warm_food: { label: '🍊 웜 푸드/리빙', mode: 3 }
    };

    const isLowEndPc = (typeof navigator !== 'undefined' && (Number(navigator.hardwareConcurrency) || 4) < 4);

    const BEAUTY_PRESETS = {
        off: {
            label: '원본(OFF)',
            enabled: false,
            productGlow: 0,
            colorPop: 0,
            autoWb: false,
            skinSmooth: 0,
            skinBright: 0,
            rosyTint: 0,
            jawSlim: 0,
            faceSlim: 0,
            eyeEnlarge: 0,
            noseSlim: 0,
            bodySlim: 0,
            denoise: 0
        },
        beauty: {
            label: '✨ 뷰티·화장품',
            enabled: true,
            productGlow: 35,
            colorPop: 22,
            autoWb: true,
            skinSmooth: 45,
            skinBright: 25,
            rosyTint: 20,
            jawSlim: 30,
            faceSlim: 20,
            eyeEnlarge: 12,
            noseSlim: 10,
            bodySlim: 10,
            denoise: 25
        },
        fashion: {
            label: '👗 패션·의류',
            enabled: true,
            productGlow: 20,
            colorPop: 10,
            autoWb: true,
            skinSmooth: 35,
            skinBright: 15,
            rosyTint: 15,
            jawSlim: 25,
            faceSlim: 20,
            eyeEnlarge: 10,
            noseSlim: 8,
            bodySlim: 25,
            denoise: 25
        },
        prism: {
            label: '🌟 프리즘 글로우',
            enabled: true,
            productGlow: 45,
            colorPop: 30,
            autoWb: true,
            skinSmooth: 60,
            skinBright: 35,
            rosyTint: 28,
            jawSlim: 45,
            faceSlim: 35,
            eyeEnlarge: 20,
            noseSlim: 15,
            bodySlim: 25,
            denoise: 25
        }
    };

    const DEFAULT_BEAUTY_PROFILE = Object.assign(
        { preset: 'off', rev: 1, lutPreset: 'none', lutIntensity: 75 },
        BEAUTY_PRESETS.off
    );

    const MEDIAPIPE_CDN = 'https://cdn.jsdelivr.net/npm/@mediapipe/tasks-vision@0.10.14/vision_bundle.mjs';
    const MEDIAPIPE_WASM = 'https://cdn.jsdelivr.net/npm/@mediapipe/tasks-vision@0.10.14/wasm';
    const FACE_MODEL_URL = 'https://storage.googleapis.com/mediapipe-models/face_landmarker/face_landmarker/float16/1/face_landmarker.task';
    const POSE_MODEL_URL = 'https://storage.googleapis.com/mediapipe-models/pose_landmarker/pose_landmarker_lite/float16/1/pose_landmarker_lite.task';
    const SEGMENTER_MODEL_URL = 'https://storage.googleapis.com/mediapipe-models/image_segmenter/selfie_segmenter/float16/1/selfie_segmenter.tflite';

    function clampInt(val, lo, hi, fallback) {
        const n = Number(val);
        if (!Number.isFinite(n)) return fallback;
        return Math.max(lo, Math.min(hi, Math.round(n)));
    }

    function normalizeProfile(raw, base) {
        const src = (raw && typeof raw === 'object') ? raw : {};
        const b = (base && typeof base === 'object') ? base : DEFAULT_BEAUTY_PROFILE;
        const rawPreset = String(src.preset !== undefined ? src.preset : (b.preset || 'beauty')).trim().toLowerCase();
        const preset = (BEAUTY_PRESETS[rawPreset] || rawPreset === 'custom') ? rawPreset : 'beauty';
        const presetVals = BEAUTY_PRESETS[preset] || b;

        const rawLut = String(
            src.lutPreset !== undefined ? src.lutPreset
                : (src.lut_preset !== undefined ? src.lut_preset : (b.lutPreset || 'none'))
        ).trim().toLowerCase();
        const lutPreset = LUT_PRESETS[rawLut] ? rawLut : 'none';

        const out = {
            preset: preset,
            enabled: src.enabled !== undefined ? Boolean(src.enabled) : (preset === 'off' ? false : Boolean(presetVals.enabled !== undefined ? presetVals.enabled : true)),
            autoWb: src.autoWb !== undefined ? Boolean(src.autoWb) : Boolean(src.auto_wb !== undefined ? src.auto_wb : (presetVals.autoWb !== undefined ? presetVals.autoWb : true)),
            lutPreset: lutPreset,
            rev: clampInt(src.rev !== undefined ? src.rev : (b.rev || 1), 1, 9999999, 1)
        };
        if (preset === 'off') {
            out.enabled = false;
        }
        for (let i = 0; i < BEAUTY_SLIDER_KEYS.length; i++) {
            const k = BEAUTY_SLIDER_KEYS[i];
            if (k === 'lutIntensity') {
                const rawVal = src.lutIntensity !== undefined ? src.lutIntensity : src.lut_intensity;
                const fb = b.lutIntensity !== undefined ? b.lutIntensity : 75;
                out.lutIntensity = clampInt(rawVal !== undefined ? rawVal : fb, 0, 100, fb);
                continue;
            }
            const fb = presetVals[k] !== undefined ? presetVals[k] : (DEFAULT_BEAUTY_PROFILE[k] || 0);
            out[k] = clampInt(src[k] !== undefined ? src[k] : fb, 0, 100, fb);
        }
        return out;
    }

    function isEffectActive(profile) {
        if (!profile) return false;
        if (profile.enabled) return true;
        if (profile.lutPreset && profile.lutPreset !== 'none' && Number(profile.lutIntensity || 0) > 0) return true;
        if (Number(profile.denoise || 0) > 0 && !isLowEndPc) return true;
        return false;
    }

    function hasFaceWarp(profile) {
        if (!profile || !profile.enabled) return false;
        return (profile.jawSlim > 0 || profile.faceSlim > 0 || profile.eyeEnlarge > 0 || profile.noseSlim > 0);
    }

    function hasBodyWarp(profile) {
        if (!profile || !profile.enabled) return false;
        return profile.bodySlim > 0;
    }

    function lerpPoint(prev, next, alpha) {
        if (!prev) return { x: next.x, y: next.y };
        return {
            x: prev.x + (next.x - prev.x) * alpha,
            y: prev.y + (next.y - prev.y) * alpha
        };
    }

    function createAiTracker() {
        let visionModPromise = null;
        let visionFilesetPromise = null;
        let faceLandmarker = null;
        let faceInitStarted = false;
        let poseLandmarker = null;
        let poseInitStarted = false;
        let segmenter = null;
        let segInitStarted = false;
        let offlineFallback = false;
        let aiAutoPaused = false;
        let slowInferStreak = 0;
        let faceIntervalMs = 100;
        let bodyIntervalMs = 260;
        let lastFaceInferTs = 0;
        let lastBodyInferTs = 0;
        let lastVideoTs = 0;
        let aiCanvas = null;
        let aiCtx = null;
        let smoothedFace = null;
        let smoothedBody = null;
        let personMaskBytes = null;
        let personMaskW = 0;
        let personMaskH = 0;
        let personMaskVersion = 0;
        let status = 'idle'; // 'idle' | 'loading' | 'active_face' | 'active_all' | 'gpu_light_mode' | 'offline_fallback'

        async function loadVisionModule() {
            if (offlineFallback) return null;
            if (!visionModPromise) {
                visionModPromise = import(MEDIAPIPE_CDN).catch(() => {
                    offlineFallback = true;
                    status = 'offline_fallback';
                    return null;
                });
            }
            return visionModPromise;
        }

        async function loadFileset(mod) {
            if (!mod || !mod.FilesetResolver) return null;
            if (!visionFilesetPromise) {
                visionFilesetPromise = mod.FilesetResolver.forVisionTasks(MEDIAPIPE_WASM).catch(() => {
                    offlineFallback = true;
                    status = 'offline_fallback';
                    return null;
                });
            }
            return visionFilesetPromise;
        }

        async function ensureFaceLoaded() {
            if (faceLandmarker || faceInitStarted || offlineFallback) return;
            faceInitStarted = true;
            status = 'loading';
            try {
                const mod = await loadVisionModule();
                const fileset = await loadFileset(mod);
                if (!mod || !fileset || !mod.FaceLandmarker) {
                    offlineFallback = true;
                    status = 'offline_fallback';
                    return;
                }
                faceLandmarker = await mod.FaceLandmarker.createFromOptions(fileset, {
                    baseOptions: { modelAssetPath: FACE_MODEL_URL, delegate: 'GPU' },
                    runningMode: 'VIDEO',
                    numFaces: 1,
                    outputFaceBlendshapes: false
                }).catch(() => mod.FaceLandmarker.createFromOptions(fileset, {
                    baseOptions: { modelAssetPath: FACE_MODEL_URL, delegate: 'CPU' },
                    runningMode: 'VIDEO',
                    numFaces: 1,
                    outputFaceBlendshapes: false
                }));
                if (faceLandmarker) {
                    status = (poseLandmarker || segmenter) ? 'active_all' : 'active_face';
                }
            } catch (e) {
                offlineFallback = true;
                status = 'offline_fallback';
            }
        }

        async function ensureBodyLoaded() {
            if ((poseLandmarker && segmenter) || (poseInitStarted && segInitStarted) || offlineFallback) return;
            try {
                const mod = await loadVisionModule();
                const fileset = await loadFileset(mod);
                if (!mod || !fileset) return;

                if (!poseInitStarted && mod.PoseLandmarker) {
                    poseInitStarted = true;
                    mod.PoseLandmarker.createFromOptions(fileset, {
                        baseOptions: { modelAssetPath: POSE_MODEL_URL, delegate: 'GPU' },
                        runningMode: 'VIDEO',
                        numPoses: 1
                    }).catch(() => mod.PoseLandmarker.createFromOptions(fileset, {
                        baseOptions: { modelAssetPath: POSE_MODEL_URL, delegate: 'CPU' },
                        runningMode: 'VIDEO',
                        numPoses: 1
                    })).then((inst) => {
                        poseLandmarker = inst;
                        if (faceLandmarker) status = 'active_all';
                    }).catch(() => {});
                }

                if (!segInitStarted && mod.ImageSegmenter) {
                    segInitStarted = true;
                    mod.ImageSegmenter.createFromOptions(fileset, {
                        baseOptions: { modelAssetPath: SEGMENTER_MODEL_URL, delegate: 'GPU' },
                        runningMode: 'VIDEO',
                        outputCategoryMask: false,
                        outputConfidenceMasks: true
                    }).catch(() => mod.ImageSegmenter.createFromOptions(fileset, {
                        baseOptions: { modelAssetPath: SEGMENTER_MODEL_URL, delegate: 'CPU' },
                        runningMode: 'VIDEO',
                        outputCategoryMask: false,
                        outputConfidenceMasks: true
                    })).then((inst) => {
                        segmenter = inst;
                        if (faceLandmarker) status = 'active_all';
                    }).catch(() => {});
                }
            } catch (e) {
                // Keep Phase A + B working silently
            }
        }

        function updateFromSource(sourceEl, profile, nowMs) {
            const wantFace = hasFaceWarp(profile);
            const wantBody = hasBodyWarp(profile);
            if (!wantFace && !wantBody) return;
            if (offlineFallback || aiAutoPaused) return;
            if (wantFace && !faceLandmarker && !faceInitStarted && !offlineFallback) ensureFaceLoaded();
            if (wantBody && (!poseLandmarker || !segmenter) && !offlineFallback) ensureBodyLoaded();
            if (!sourceEl) return;
            const sw = sourceEl.videoWidth || sourceEl.naturalWidth || sourceEl.width || 0;
            const sh = sourceEl.videoHeight || sourceEl.naturalHeight || sourceEl.height || 0;
            if (sw < 64 || sh < 64) return;

            const runFace = Boolean(wantFace && faceLandmarker && (nowMs - lastFaceInferTs) >= faceIntervalMs);
            const runBody = Boolean(!runFace && wantBody && (poseLandmarker || segmenter) && (nowMs - lastBodyInferTs) >= bodyIntervalMs);
            if (!runFace && !runBody) return;

            // Downsample to compact offscreen canvas (~12x fewer pixels than 540x960)
            const isPortrait = sh >= sw;
            const aw = isPortrait ? 160 : 284;
            const ah = isPortrait ? 284 : 160;
            if (!aiCanvas && typeof document !== 'undefined' && typeof document.createElement === 'function') {
                aiCanvas = document.createElement('canvas');
                aiCtx = aiCanvas.getContext('2d', { alpha: false });
            }
            let inferInput = sourceEl;
            if (aiCanvas && aiCtx) {
                if (aiCanvas.width !== aw || aiCanvas.height !== ah) {
                    aiCanvas.width = aw;
                    aiCanvas.height = ah;
                }
                aiCtx.drawImage(sourceEl, 0, 0, aw, ah);
                inferInput = aiCanvas;
            }

            const tsInt = Math.max(lastVideoTs + 1, Math.floor(nowMs));
            lastVideoTs = tsInt;
            if (runFace) lastFaceInferTs = nowMs;
            if (runBody) lastBodyInferTs = nowMs;

            const t0 = (typeof performance !== 'undefined' && performance.now) ? performance.now() : nowMs;
            const alpha = 0.42;

            try {
                if (runFace && faceLandmarker) {
                    const res = faceLandmarker.detectForVideo(inferInput, tsInt);
                    const lm = res && res.faceLandmarks && res.faceLandmarks[0];
                    if (lm && lm.length >= 460) {
                        const center = lm[4] || lm[1];
                        const jawL = lm[172] || lm[136];
                        const jawR = lm[397] || lm[365];
                        const chin = lm[152];
                        const cheekL = lm[234];
                        const cheekR = lm[454];
                        const eyeL = lm[468] || { x: (lm[33].x + lm[133].x) * 0.5, y: (lm[33].y + lm[133].y) * 0.5 };
                        const eyeR = lm[473] || { x: (lm[362].x + lm[263].x) * 0.5, y: (lm[362].y + lm[263].y) * 0.5 };
                        const noseL = lm[129] || lm[48];
                        const noseR = lm[358] || lm[278];
                        const radius = Math.max(0.05, Math.hypot(cheekR.x - cheekL.x, cheekR.y - cheekL.y) * 0.5);
                        if (!smoothedFace) {
                            smoothedFace = {
                                center: { x: center.x, y: center.y },
                                jawL: { x: jawL.x, y: jawL.y },
                                jawR: { x: jawR.x, y: jawR.y },
                                chin: { x: chin.x, y: chin.y },
                                cheekL: { x: cheekL.x, y: cheekL.y },
                                cheekR: { x: cheekR.x, y: cheekR.y },
                                eyeL: { x: eyeL.x, y: eyeL.y },
                                eyeR: { x: eyeR.x, y: eyeR.y },
                                noseL: { x: noseL.x, y: noseL.y },
                                noseR: { x: noseR.x, y: noseR.y },
                                radius: radius
                            };
                        } else {
                            smoothedFace.center = lerpPoint(smoothedFace.center, center, alpha);
                            smoothedFace.jawL = lerpPoint(smoothedFace.jawL, jawL, alpha);
                            smoothedFace.jawR = lerpPoint(smoothedFace.jawR, jawR, alpha);
                            smoothedFace.chin = lerpPoint(smoothedFace.chin, chin, alpha);
                            smoothedFace.cheekL = lerpPoint(smoothedFace.cheekL, cheekL, alpha);
                            smoothedFace.cheekR = lerpPoint(smoothedFace.cheekR, cheekR, alpha);
                            smoothedFace.eyeL = lerpPoint(smoothedFace.eyeL, eyeL, alpha);
                            smoothedFace.eyeR = lerpPoint(smoothedFace.eyeR, eyeR, alpha);
                            smoothedFace.noseL = lerpPoint(smoothedFace.noseL, noseL, alpha);
                            smoothedFace.noseR = lerpPoint(smoothedFace.noseR, noseR, alpha);
                            smoothedFace.radius += (radius - smoothedFace.radius) * alpha;
                        }
                        smoothedFace.lastSeenMs = nowMs;
                    }
                }

                if (runBody && poseLandmarker) {
                    const pRes = poseLandmarker.detectForVideo(inferInput, tsInt);
                    const plm = pRes && pRes.landmarks && pRes.landmarks[0];
                    if (plm && plm.length >= 25) {
                        const shL = plm[11], shR = plm[12], hpL = plm[23], hpR = plm[24];
                        const cx = (shL.x + shR.x) * 0.5;
                        const topY = Math.min(shL.y, shR.y);
                        const botY = Math.max(hpL.y, hpR.y);
                        const halfW = Math.max(0.08, Math.abs(shR.x - shL.x) * 0.65);
                        if (!smoothedBody) {
                            smoothedBody = { cx, topY, botY, halfW, lastSeenMs: nowMs };
                        } else {
                            smoothedBody.cx += (cx - smoothedBody.cx) * alpha;
                            smoothedBody.topY += (topY - smoothedBody.topY) * alpha;
                            smoothedBody.botY += (botY - smoothedBody.botY) * alpha;
                            smoothedBody.halfW += (halfW - smoothedBody.halfW) * alpha;
                            smoothedBody.lastSeenMs = nowMs;
                        }
                    }
                }

                if (runBody && segmenter) {
                    const sRes = segmenter.segmentForVideo(inferInput, tsInt);
                    const mask = sRes && sRes.confidenceMasks && sRes.confidenceMasks[0];
                    if (mask && typeof mask.getAsFloat32Array === 'function') {
                        const mw = mask.width || 0;
                        const mh = mask.height || 0;
                        const floats = mask.getAsFloat32Array();
                        if (mw > 0 && mh > 0 && floats && floats.length >= mw * mh) {
                            // Downsample mask to compact 64x64 luminance buffer for ultra-fast GPU upload
                            const dw = 64, dh = 64;
                            if (!personMaskBytes || personMaskBytes.length !== dw * dh) {
                                personMaskBytes = new Uint8Array(dw * dh);
                                personMaskW = dw;
                                personMaskH = dh;
                            }
                            for (let y = 0; y < dh; y++) {
                                const sy = Math.min(mh - 1, Math.floor((y / dh) * mh));
                                for (let x = 0; x < dw; x++) {
                                    const sx = Math.min(mw - 1, Math.floor((x / dw) * mw));
                                    const v = floats[sy * mw + sx];
                                    personMaskBytes[y * dw + x] = v <= 0 ? 0 : (v >= 1 ? 255 : Math.round(v * 255));
                                }
                            }
                            personMaskVersion += 1;
                        }
                        if (typeof mask.close === 'function') mask.close();
                    }
                }
            } catch (e) {
                // Non-fatal: keep last smoothed landmarks
            }

            const t1 = (typeof performance !== 'undefined' && performance.now) ? performance.now() : nowMs;
            const inferMs = t1 - t0;
            if (inferMs > 45) {
                slowInferStreak += 1;
                faceIntervalMs = 200;
                bodyIntervalMs = 500;
                if (slowInferStreak >= 3) {
                    aiAutoPaused = true;
                    status = 'gpu_light_mode';
                }
            } else {
                slowInferStreak = Math.max(0, slowInferStreak - 1);
                faceIntervalMs = inferMs > 25 ? 140 : 100;
                bodyIntervalMs = inferMs > 25 ? 360 : 260;
            }
        }

        function getFaceState(nowMs) {
            if (!smoothedFace || (nowMs - (smoothedFace.lastSeenMs || 0)) > 1500) return null;
            return smoothedFace;
        }

        function getBodyState(nowMs) {
            if (!smoothedBody || (nowMs - (smoothedBody.lastSeenMs || 0)) > 1800) return null;
            return smoothedBody;
        }

        function getPersonMask() {
            if (!personMaskBytes) return null;
            return { data: personMaskBytes, width: personMaskW, height: personMaskH, version: personMaskVersion };
        }

        function getStatus() {
            return status;
        }

        function dispose() {
            try { if (faceLandmarker && faceLandmarker.close) faceLandmarker.close(); } catch (e) {}
            try { if (poseLandmarker && poseLandmarker.close) poseLandmarker.close(); } catch (e) {}
            try { if (segmenter && segmenter.close) segmenter.close(); } catch (e) {}
            faceLandmarker = null;
            poseLandmarker = null;
            segmenter = null;
        }

        return {
            updateFromSource: updateFromSource,
            getFaceState: getFaceState,
            getBodyState: getBodyState,
            getPersonMask: getPersonMask,
            getStatus: getStatus,
            dispose: dispose
        };
    }

    function createAutoWbEstimator() {
        let sampleCanvas = null;
        let sampleCtx = null;
        let lastTs = 0;
        let gainR = 1.0, gainG = 1.0, gainB = 1.0;

        function update(srcCanvas, nowMs) {
            if (!srcCanvas || (nowMs - lastTs) < 500) return [gainR, gainG, gainB];
            lastTs = nowMs;
            try {
                if (!sampleCanvas) {
                    sampleCanvas = document.createElement('canvas');
                    sampleCanvas.width = 32;
                    sampleCanvas.height = 32;
                    sampleCtx = sampleCanvas.getContext('2d', { willReadFrequently: true });
                }
                if (!sampleCtx) return [gainR, gainG, gainB];
                sampleCtx.drawImage(srcCanvas, 0, 0, 32, 32);
                const img = sampleCtx.getImageData(0, 0, 32, 32).data;
                let sr = 0, sg = 0, sb = 0, cnt = 0;
                for (let i = 0; i < img.length; i += 4) {
                    const r = img[i], g = img[i + 1], b = img[i + 2];
                    const luma = 0.299 * r + 0.587 * g + 0.114 * b;
                    if (luma < 28 || luma > 240) continue;
                    sr += r; sg += g; sb += b; cnt++;
                }
                if (cnt > 40) {
                    const mr = sr / cnt, mg = sg / cnt, mb = sb / cnt;
                    const avg = (mr + mg + mb) / 3.0;
                    const tr = Math.max(0.86, Math.min(1.18, avg / Math.max(1, mr)));
                    const tg = Math.max(0.88, Math.min(1.12, avg / Math.max(1, mg)));
                    const tb = Math.max(0.86, Math.min(1.18, avg / Math.max(1, mb)));
                    gainR += (tr - gainR) * 0.18;
                    gainG += (tg - gainG) * 0.18;
                    gainB += (tb - gainB) * 0.18;
                }
            } catch (e) {}
            return [gainR, gainG, gainB];
        }

        return { update: update };
    }

    function createBeautyPipeline() {
        let glCanvas = null;
        let gl = null;
        let stageCanvas = null;
        let stageCtx = null;
        let progDenoise = null;
        let progWarp = null;
        let progGrade = null;
        let texSrc = null;
        let texMid = null;
        let texMask = null;
        let texDenoise = [null, null];
        let fboDenoise = [null, null];
        let prevDenoiseIdx = 0;
        let prevFrameValid = false;
        let prevSrcEl = null;
        let prevMirror = false;
        let fboMid = null;
        let posBuf = null;
        let contextLost = false;
        let initialized = false;
        let lastUploadedMaskVer = -1;
        let lastRenderMeta = null;
        const aiTracker = createAiTracker();
        const wbEstimator = createAutoWbEstimator();

        function compileProgram(vsSrc, fsSrc) {
            const comp = (type, src) => {
                const s = gl.createShader(type);
                gl.shaderSource(s, src);
                gl.compileShader(s);
                if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) {
                    gl.deleteShader(s);
                    return null;
                }
                return s;
            };
            const vs = comp(gl.VERTEX_SHADER, vsSrc);
            const fs = comp(gl.FRAGMENT_SHADER, fsSrc);
            if (!vs || !fs) return null;
            const p = gl.createProgram();
            gl.attachShader(p, vs);
            gl.attachShader(p, fs);
            gl.linkProgram(p);
            if (!gl.getProgramParameter(p, gl.LINK_STATUS)) {
                gl.deleteProgram(p);
                return null;
            }
            return p;
        }

        function init() {
            if (initialized || contextLost) return Boolean(gl && progWarp && progGrade);
            initialized = true;
            try {
                if (typeof document === 'undefined' || typeof document.createElement !== 'function') return false;
                glCanvas = document.createElement('canvas');
                gl = glCanvas.getContext('webgl', {
                    alpha: false,
                    antialias: false,
                    depth: false,
                    stencil: false,
                    premultipliedAlpha: false,
                    preserveDrawingBuffer: true
                }) || glCanvas.getContext('experimental-webgl');
                if (!gl) return false;

                glCanvas.addEventListener('webglcontextlost', (ev) => {
                    try { ev.preventDefault(); } catch (e) {}
                    contextLost = true;
                }, false);

                stageCanvas = document.createElement('canvas');
                stageCtx = stageCanvas.getContext('2d', { alpha: false });
                if (stageCtx) {
                    stageCtx.imageSmoothingEnabled = true;
                    stageCtx.imageSmoothingQuality = 'high';
                }

                const vsSrc = [
                    'attribute vec2 aPos;',
                    'varying vec2 vUv;',
                    'void main() {',
                    '  vUv = aPos * 0.5 + 0.5;',
                    '  gl_Position = vec4(aPos, 0.0, 1.0);',
                    '}'
                ].join('\n');

                // Pass 0: Motion-Aware Temporal Denoise (0% blend on moving pixels = zero afterimage)
                const fsDenoise = [
                    'precision mediump float;',
                    'varying vec2 vUv;',
                    'uniform sampler2D uCurr;',
                    'uniform sampler2D uPrev;',
                    'uniform float uHasPrev;',
                    'uniform float uDenoise;',
                    'void main() {',
                    '  vec3 curr = texture2D(uCurr, vUv).rgb;',
                    '  if (uHasPrev < 0.5 || uDenoise <= 0.001) {',
                    '    gl_FragColor = vec4(curr, 1.0);',
                    '    return;',
                    '  }',
                    '  vec3 prev = texture2D(uPrev, vUv).rgb;',
                    '  float motion = length(curr - prev);',
                    '  float motionMask = 1.0 - smoothstep(0.032, 0.105, motion);',
                    '  float alpha = clamp(uDenoise * 0.28 * motionMask, 0.0, 0.28);',
                    '  gl_FragColor = vec4(mix(curr, prev, alpha), 1.0);',
                    '}'
                ].join('\n');

                // Pass 1: Product-Safe Face Warp (V-Line Jaw / Face Slim / Eye Enlarge / Nose Slim) + Mask-Locked Body Slim
                const fsWarp = [
                    'precision mediump float;',
                    'varying vec2 vUv;',
                    'uniform sampler2D uTex;',
                    'uniform sampler2D uPersonMask;',
                    'uniform float uHasFace;',
                    'uniform float uHasBody;',
                    'uniform float uHasMask;',
                    'uniform float uJawSlim;',
                    'uniform float uFaceSlim;',
                    'uniform float uEyeEnlarge;',
                    'uniform float uNoseSlim;',
                    'uniform float uBodySlim;',
                    'uniform vec2 uFaceCenter;',
                    'uniform vec2 uJawL;',
                    'uniform vec2 uJawR;',
                    'uniform vec2 uChin;',
                    'uniform vec2 uCheekL;',
                    'uniform vec2 uCheekR;',
                    'uniform vec2 uEyeL;',
                    'uniform vec2 uEyeR;',
                    'uniform vec2 uNoseL;',
                    'uniform vec2 uNoseR;',
                    'uniform float uFaceRadius;',
                    'uniform vec4 uBodyRect;', // x=cx, y=topY, z=botY, w=halfW
                    'vec2 curvePull(vec2 uv, vec2 origin, vec2 target, float radius, float strength) {',
                    '  vec2 d = uv - origin;',
                    '  float dist = length(d);',
                    '  if (dist < radius && radius > 0.001) {',
                    '    float k = 1.0 - dist / radius;',
                    '    k = k * k;',
                    '    return uv - (target - origin) * (k * strength);',
                    '  }',
                    '  return uv;',
                    '}',
                    'vec2 eyeScale(vec2 uv, vec2 center, float radius, float strength) {',
                    '  vec2 d = uv - center;',
                    '  float dist = length(d);',
                    '  if (dist < radius && radius > 0.001) {',
                    '    float k = (1.0 - (dist / radius) * (dist / radius)) * strength;',
                    '    return center + d * (1.0 - k);',
                    '  }',
                    '  return uv;',
                    '}',
                    'void main() {',
                    '  vec2 uv = vUv;',
                    '  if (uHasFace > 0.5) {',
                    '    float rJaw = uFaceRadius * 0.62;',
                    '    if (uJawSlim > 0.001) {',
                    '      uv = curvePull(uv, uJawL, uChin, rJaw, uJawSlim * 0.055);',
                    '      uv = curvePull(uv, uJawR, uChin, rJaw, uJawSlim * 0.055);',
                    '    }',
                    '    if (uFaceSlim > 0.001) {',
                    '      float rCheek = uFaceRadius * 0.68;',
                    '      uv = curvePull(uv, uCheekL, uFaceCenter, rCheek, uFaceSlim * 0.045);',
                    '      uv = curvePull(uv, uCheekR, uFaceCenter, rCheek, uFaceSlim * 0.045);',
                    '    }',
                    '    if (uNoseSlim > 0.001) {',
                    '      float rNose = uFaceRadius * 0.30;',
                    '      uv = curvePull(uv, uNoseL, uFaceCenter, rNose, uNoseSlim * 0.035);',
                    '      uv = curvePull(uv, uNoseR, uFaceCenter, rNose, uNoseSlim * 0.035);',
                    '    }',
                    '    if (uEyeEnlarge > 0.001) {',
                    '      float rEye = uFaceRadius * 0.28;',
                    '      uv = eyeScale(uv, uEyeL, rEye, uEyeEnlarge * 0.08);',
                    '      uv = eyeScale(uv, uEyeR, rEye, uEyeEnlarge * 0.08);',
                    '    }',
                    '  }',
                    '  if (uHasBody > 0.5 && uBodySlim > 0.001) {',
                    '    float topY = uBodyRect.y;',
                    '    float botY = uBodyRect.z;',
                    '    if (uv.y >= topY && uv.y <= botY) {',
                    '      float vBand = sin(3.14159 * (uv.y - topY) / max(0.05, botY - topY));',
                    '      float dx = uv.x - uBodyRect.x;',
                    '      float hBand = smoothstep(uBodyRect.w * 1.15, uBodyRect.w * 0.15, abs(dx));',
                    '      float maskW = uHasMask > 0.5 ? texture2D(uPersonMask, uv).r : 1.0;',
                    '      float squeeze = uBodySlim * 0.06 * vBand * hBand * maskW;',
                    '      uv.x = uBodyRect.x + dx / max(0.85, 1.0 - squeeze);',
                    '    }',
                    '  }',
                    '  uv = clamp(uv, vec2(0.0), vec2(1.0));',
                    '  gl_FragColor = texture2D(uTex, uv);',
                    '}'
                ].join('\n');

                // Pass 2: Skin-Masked Bilateral Smoothing + Brightening + Rosy Tint + Product Glow + Auto WB + Color Pop + 3D LUT Tone + Unsharp
                const fsGrade = [
                    'precision mediump float;',
                    'varying vec2 vUv;',
                    'uniform sampler2D uTex;',
                    'uniform vec2 uTexel;',
                    'uniform vec3 uWbGain;',
                    'uniform float uBeautyActive;',
                    'uniform float uProductGlow;',
                    'uniform float uColorPop;',
                    'uniform float uSkinSmooth;',
                    'uniform float uSkinBright;',
                    'uniform float uRosyTint;',
                    'uniform float uLutMode;',
                    'uniform float uLutIntensity;',
                    'uniform float uSharpen;',
                    'float skinWeight(vec3 c) {',
                    '  float cb = 0.5 - 0.168736 * c.r - 0.331264 * c.g + 0.5 * c.b;',
                    '  float cr = 0.5 + 0.5 * c.r - 0.418688 * c.g - 0.081312 * c.b;',
                    '  float wCb = smoothstep(0.28, 0.36, cb) * (1.0 - smoothstep(0.46, 0.53, cb));',
                    '  float wCr = smoothstep(0.50, 0.56, cr) * (1.0 - smoothstep(0.66, 0.73, cr));',
                    '  float luma = dot(c, vec3(0.299, 0.587, 0.114));',
                    '  float wLuma = smoothstep(0.10, 0.24, luma);',
                    '  return clamp(wCb * wCr * wLuma, 0.0, 1.0);',
                    '}',
                    'vec3 applyLutPreset(vec3 c, float mode) {',
                    '  vec3 outCol = c;',
                    '  float luma = dot(c, vec3(0.299, 0.587, 0.114));',
                    '  if (mode > 0.5 && mode < 1.5) {',
                    '    // 1: dept_beauty - cool-white highlight rolloff, subtle rosy midtone lift, crisp contrast',
                    '    outCol = pow(max(outCol, vec3(0.0001)), vec3(0.95));',
                    '    outCol += vec3(0.025, 0.008, 0.022) * sin(luma * 3.14159);',
                    '    outCol = mix(outCol, outCol * vec3(0.99, 1.00, 1.03), smoothstep(0.55, 0.98, luma) * 0.45);',
                    '    outCol = clamp((outCol - 0.5) * 1.06 + 0.5, 0.0, 1.0);',
                    '  } else if (mode > 1.5 && mode < 2.5) {',
                    '    // 2: daylight_fashion - neutral daylight WB, shadow lift preserving black/navy fabric detail',
                    '    float shLift = (1.0 - smoothstep(0.0, 0.38, luma)) * 0.06;',
                    '    outCol = outCol + shLift * (1.0 - outCol);',
                    '    outCol = outCol * vec3(0.99, 1.005, 1.015);',
                    '    float nl = dot(outCol, vec3(0.299, 0.587, 0.114));',
                    '    outCol = mix(vec3(nl), outCol, 1.06);',
                    '    outCol = clamp((outCol - 0.5) * 1.03 + 0.5, 0.0, 1.0);',
                    '  } else if (mode > 2.5) {',
                    '    // 3: warm_food - golden-amber midtone warmth, selective red/orange vibrancy',
                    '    float mid = sin(luma * 3.14159);',
                    '    outCol += vec3(0.048, 0.020, -0.026) * mid;',
                    '    float warmKey = clamp(c.r - c.b, 0.0, 1.0);',
                    '    float wl = dot(outCol, vec3(0.299, 0.587, 0.114));',
                    '    outCol = mix(vec3(wl), outCol, 1.10 + warmKey * 0.22);',
                    '    outCol = clamp((outCol - 0.5) * 1.05 + 0.5, 0.0, 1.0);',
                    '  }',
                    '  return clamp(outCol, 0.0, 1.0);',
                    '}',
                    'void main() {',
                    '  vec3 base = texture2D(uTex, vUv).rgb;',
                    '  float sw = skinWeight(base);',
                    '  vec3 col = base;',
                    '  if (uBeautyActive > 0.5) {',
                    '    if (uSkinSmooth > 0.001 && sw > 0.02) {',
                    '      float stepR = mix(1.0, 2.4, uSkinSmooth);',
                    '      vec3 acc = base * 2.0;',
                    '      float wsum = 2.0;',
                    '      vec2 offs[8];',
                    '      offs[0] = vec2(-1.0,  0.0); offs[1] = vec2(1.0,  0.0);',
                    '      offs[2] = vec2( 0.0, -1.0); offs[3] = vec2(0.0,  1.0);',
                    '      offs[4] = vec2(-0.7, -0.7); offs[5] = vec2(0.7, -0.7);',
                    '      offs[6] = vec2(-0.7,  0.7); offs[7] = vec2(0.7,  0.7);',
                    '      for (int i = 0; i < 8; i++) {',
                    '        vec3 s = texture2D(uTex, vUv + offs[i] * uTexel * stepR).rgb;',
                    '        float diff = length(s - base);',
                    '        float edgeW = exp(-(diff * diff) / 0.018);',
                    '        acc += s * edgeW;',
                    '        wsum += edgeW;',
                    '      }',
                    '      vec3 smoothed = acc / wsum;',
                    '      col = mix(base, smoothed, sw * uSkinSmooth * 0.85);',
                    '    }',
                    '    if (uSkinBright > 0.001 && sw > 0.02) {',
                    '      float bLift = uSkinBright * 0.14 * sw;',
                    '      col = mix(col, pow(max(col, vec3(0.0001)), vec3(1.0 - bLift * 1.4)) + bLift * 0.35, sw);',
                    '    }',
                    '    if (uRosyTint > 0.001 && sw > 0.02) {',
                    '      col.r += uRosyTint * 0.045 * sw;',
                    '      col.b += uRosyTint * 0.012 * sw;',
                    '    }',
                    '    col *= uWbGain;',
                    '    if (uProductGlow > 0.001) {',
                    '      float g = uProductGlow * 0.22;',
                    '      vec3 lifted = col + g * col * (1.0 - col) * 1.6;',
                    '      col = mix(col, lifted, 0.9);',
                    '    }',
                    '    if (uColorPop > 0.001) {',
                    '      float mx = max(col.r, max(col.g, col.b));',
                    '      float mn = min(col.r, min(col.g, col.b));',
                    '      float sat = mx - mn;',
                    '      float amt = uColorPop * 0.38 * (1.0 - sat * 0.7);',
                    '      float l = dot(col, vec3(0.299, 0.587, 0.114));',
                    '      col = mix(vec3(l), col, 1.0 + amt);',
                    '    }',
                    '  }',
                    '  if (uLutMode > 0.5 && uLutIntensity > 0.001) {',
                    '    col = mix(col, applyLutPreset(clamp(col, 0.0, 1.0), uLutMode), uLutIntensity);',
                    '  }',
                    '  if (uSharpen > 0.01) {',
                    '    vec3 blur = (',
                    '      texture2D(uTex, vUv + vec2(-uTexel.x, 0.0)).rgb +',
                    '      texture2D(uTex, vUv + vec2( uTexel.x, 0.0)).rgb +',
                    '      texture2D(uTex, vUv + vec2(0.0, -uTexel.y)).rgb +',
                    '      texture2D(uTex, vUv + vec2(0.0,  uTexel.y)).rgb',
                    '    ) * 0.25;',
                    '    vec3 detail = clamp(base - blur, -0.16, 0.16);',
                    '    float skinGuard = uBeautyActive > 0.5 ? (1.0 - sw * uSkinSmooth * 0.65) : 1.0;',
                    '    col += detail * uSharpen * skinGuard;',
                    '  }',
                    '  gl_FragColor = vec4(clamp(col, 0.0, 1.0), 1.0);',
                    '}'
                ].join('\n');

                progDenoise = compileProgram(vsSrc, fsDenoise);
                progWarp = compileProgram(vsSrc, fsWarp);
                progGrade = compileProgram(vsSrc, fsGrade);
                if (!progDenoise || !progWarp || !progGrade) return false;

                posBuf = gl.createBuffer();
                gl.bindBuffer(gl.ARRAY_BUFFER, posBuf);
                gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]), gl.STATIC_DRAW);

                const setupTex = () => {
                    const t = gl.createTexture();
                    gl.bindTexture(gl.TEXTURE_2D, t);
                    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
                    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
                    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
                    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
                    return t;
                };
                texSrc = setupTex();
                texMid = setupTex();
                texMask = setupTex();
                texDenoise = [setupTex(), setupTex()];
                gl.bindTexture(gl.TEXTURE_2D, texMask);
                gl.texImage2D(gl.TEXTURE_2D, 0, gl.LUMINANCE, 1, 1, 0, gl.LUMINANCE, gl.UNSIGNED_BYTE, new Uint8Array([255]));

                fboMid = gl.createFramebuffer();
                fboDenoise = [gl.createFramebuffer(), gl.createFramebuffer()];
                gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, true);
                return true;
            } catch (e) {
                contextLost = true;
                return false;
            }
        }

        function ensureRenderSize(w, h) {
            if (glCanvas.width === w && glCanvas.height === h) return;
            glCanvas.width = w;
            glCanvas.height = h;
            stageCanvas.width = w;
            stageCanvas.height = h;
            if (stageCtx) {
                stageCtx.imageSmoothingEnabled = true;
                stageCtx.imageSmoothingQuality = 'high';
            }
            gl.bindTexture(gl.TEXTURE_2D, texMid);
            gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, w, h, 0, gl.RGBA, gl.UNSIGNED_BYTE, null);
            gl.bindFramebuffer(gl.FRAMEBUFFER, fboMid);
            gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, texMid, 0);
            for (let i = 0; i < 2; i++) {
                gl.bindTexture(gl.TEXTURE_2D, texDenoise[i]);
                gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, w, h, 0, gl.RGBA, gl.UNSIGNED_BYTE, null);
                gl.bindFramebuffer(gl.FRAMEBUFFER, fboDenoise[i]);
                gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, texDenoise[i], 0);
            }
            prevFrameValid = false;
            gl.bindFramebuffer(gl.FRAMEBUFFER, null);
            gl.viewport(0, 0, w, h);
        }

        function bindQuad(prog) {
            const loc = gl.getAttribLocation(prog, 'aPos');
            gl.bindBuffer(gl.ARRAY_BUFFER, posBuf);
            gl.enableVertexAttribArray(loc);
            gl.vertexAttribPointer(loc, 2, gl.FLOAT, false, 0, 0);
        }

        function isAvailable() {
            if (contextLost) return false;
            if (!initialized) return init();
            return Boolean(gl && progDenoise && progWarp && progGrade);
        }

        function processSource(sourceEl, targetW, targetH, rawProfile, opts) {
            if (!sourceEl || !isAvailable()) return null;
            const sw = sourceEl.videoWidth || sourceEl.naturalWidth || sourceEl.width || 0;
            const sh = sourceEl.videoHeight || sourceEl.naturalHeight || sourceEl.height || 0;
            if (sw <= 0 || sh <= 0 || targetW <= 0 || targetH <= 0) return null;

            const profile = normalizeProfile(rawProfile);
            const o = opts && typeof opts === 'object' ? opts : {};
            const nowMs = (typeof performance !== 'undefined' && performance.now) ? performance.now() : Date.now();
            const mirror = Boolean(o.mirror);
            const sharpen = Number(o.sharpenStrength || 0);
            const bypass = Boolean(o.bypass);
            const videoTime = (typeof sourceEl.currentTime === 'number' && Number.isFinite(sourceEl.currentTime)) ? sourceEl.currentTime : -1;
            const rawImgSrc = (videoTime < 0 && typeof sourceEl.src === 'string') ? (sourceEl.currentSrc || sourceEl.src || '') : '';
            const isMjpegStreamImg = rawImgSrc.indexOf('/api/camera/stream') !== -1;
            const imgSrcKey = isMjpegStreamImg ? '' : rawImgSrc;

            // Single-pass frame cache: skip redundant GPU/AI re-render for same video or <img> frame
            const sameFrame = (videoTime >= 0 && lastRenderMeta && lastRenderMeta.videoTime === videoTime && (nowMs - lastRenderMeta.ts) < 40)
                || Boolean(imgSrcKey && lastRenderMeta && lastRenderMeta.imgSrcKey === imgSrcKey);
            if (
                !bypass
                && lastRenderMeta
                && lastRenderMeta.srcEl === sourceEl
                && sameFrame
                && lastRenderMeta.w === targetW
                && lastRenderMeta.h === targetH
                && lastRenderMeta.rev === profile.rev
                && lastRenderMeta.mirror === mirror
                && lastRenderMeta.sharpen === sharpen
                && lastRenderMeta.bypass === bypass
            ) {
                return glCanvas;
            }

            try {
                ensureRenderSize(targetW, targetH);

                if (prevSrcEl !== sourceEl || prevMirror !== mirror) {
                    prevFrameValid = false;
                    prevSrcEl = sourceEl;
                    prevMirror = mirror;
                }

                // Cover crop + optional mirror into stageCanvas
                stageCtx.save();
                stageCtx.imageSmoothingEnabled = true;
                stageCtx.imageSmoothingQuality = 'high';
                if (mirror) {
                    stageCtx.translate(targetW, 0);
                    stageCtx.scale(-1, 1);
                }
                const sc = Math.max(targetW / sw, targetH / sh);
                const rw = sw * sc, rh = sh * sc;
                stageCtx.drawImage(sourceEl, (targetW - rw) * 0.5, (targetH - rh) * 0.5, rw, rh);
                stageCtx.restore();

                const effectActive = isEffectActive(profile);
                if (!effectActive || bypass) {
                    prevFrameValid = false;
                    return stageCanvas;
                }

                const beautyActive = Boolean(profile.enabled);
                const effectiveDenoise = (!isLowEndPc && profile.denoise > 0) ? (profile.denoise / 100.0) : 0.0;
                const lutCfg = LUT_PRESETS[profile.lutPreset] || LUT_PRESETS.none;
                const lutMode = lutCfg.mode;
                const lutIntensity = lutMode > 0 ? (profile.lutIntensity / 100.0) : 0.0;

                if (beautyActive) {
                    aiTracker.updateFromSource(stageCanvas, profile, nowMs);
                }
                const face = beautyActive ? aiTracker.getFaceState(nowMs) : null;
                const body = beautyActive ? aiTracker.getBodyState(nowMs) : null;
                const maskInfo = beautyActive ? aiTracker.getPersonMask() : null;
                const wbGain = (beautyActive && profile.autoWb) ? wbEstimator.update(stageCanvas, nowMs) : [1.0, 1.0, 1.0];

                gl.activeTexture(gl.TEXTURE0);
                gl.bindTexture(gl.TEXTURE_2D, texSrc);
                gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, stageCanvas);

                // Pass 0: Motion-Aware Temporal Denoise (ping-pong FBO)
                let srcTexForNext = texSrc;
                if (effectiveDenoise > 0.001) {
                    const readIdx = prevDenoiseIdx;
                    const writeIdx = 1 - prevDenoiseIdx;
                    gl.bindFramebuffer(gl.FRAMEBUFFER, fboDenoise[writeIdx]);
                    gl.viewport(0, 0, targetW, targetH);
                    gl.useProgram(progDenoise);
                    bindQuad(progDenoise);
                    gl.activeTexture(gl.TEXTURE0);
                    gl.bindTexture(gl.TEXTURE_2D, texSrc);
                    gl.uniform1i(gl.getUniformLocation(progDenoise, 'uCurr'), 0);
                    gl.activeTexture(gl.TEXTURE1);
                    gl.bindTexture(gl.TEXTURE_2D, texDenoise[readIdx]);
                    gl.uniform1i(gl.getUniformLocation(progDenoise, 'uPrev'), 1);
                    gl.uniform1f(gl.getUniformLocation(progDenoise, 'uHasPrev'), prevFrameValid ? 1.0 : 0.0);
                    gl.uniform1f(gl.getUniformLocation(progDenoise, 'uDenoise'), effectiveDenoise);
                    gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
                    prevDenoiseIdx = writeIdx;
                    prevFrameValid = true;
                    srcTexForNext = texDenoise[writeIdx];
                } else {
                    prevFrameValid = false;
                }

                // Pass 1: Product-Safe Face/Body Warp (only when beauty is active and warp is needed)
                let texForGrade = srcTexForNext;
                if (beautyActive && (face || body)) {
                    if (maskInfo && maskInfo.version !== lastUploadedMaskVer) {
                        lastUploadedMaskVer = maskInfo.version;
                        gl.activeTexture(gl.TEXTURE1);
                        gl.bindTexture(gl.TEXTURE_2D, texMask);
                        gl.texImage2D(gl.TEXTURE_2D, 0, gl.LUMINANCE, maskInfo.width, maskInfo.height, 0, gl.LUMINANCE, gl.UNSIGNED_BYTE, maskInfo.data);
                    }
                    gl.bindFramebuffer(gl.FRAMEBUFFER, fboMid);
                    gl.viewport(0, 0, targetW, targetH);
                    gl.useProgram(progWarp);
                    bindQuad(progWarp);
                    gl.uniform1i(gl.getUniformLocation(progWarp, 'uTex'), 0);
                    gl.uniform1i(gl.getUniformLocation(progWarp, 'uPersonMask'), 1);
                    gl.activeTexture(gl.TEXTURE0);
                    gl.bindTexture(gl.TEXTURE_2D, srcTexForNext);
                    gl.activeTexture(gl.TEXTURE1);
                    gl.bindTexture(gl.TEXTURE_2D, texMask);

                    gl.uniform1f(gl.getUniformLocation(progWarp, 'uHasFace'), face ? 1.0 : 0.0);
                    gl.uniform1f(gl.getUniformLocation(progWarp, 'uHasBody'), body ? 1.0 : 0.0);
                    gl.uniform1f(gl.getUniformLocation(progWarp, 'uHasMask'), maskInfo ? 1.0 : 0.0);
                    gl.uniform1f(gl.getUniformLocation(progWarp, 'uJawSlim'), profile.jawSlim / 100.0);
                    gl.uniform1f(gl.getUniformLocation(progWarp, 'uFaceSlim'), profile.faceSlim / 100.0);
                    gl.uniform1f(gl.getUniformLocation(progWarp, 'uEyeEnlarge'), profile.eyeEnlarge / 100.0);
                    gl.uniform1f(gl.getUniformLocation(progWarp, 'uNoseSlim'), profile.noseSlim / 100.0);
                    gl.uniform1f(gl.getUniformLocation(progWarp, 'uBodySlim'), profile.bodySlim / 100.0);

                    if (face) {
                        gl.uniform2f(gl.getUniformLocation(progWarp, 'uFaceCenter'), face.center.x, 1.0 - face.center.y);
                        gl.uniform2f(gl.getUniformLocation(progWarp, 'uJawL'), face.jawL.x, 1.0 - face.jawL.y);
                        gl.uniform2f(gl.getUniformLocation(progWarp, 'uJawR'), face.jawR.x, 1.0 - face.jawR.y);
                        gl.uniform2f(gl.getUniformLocation(progWarp, 'uChin'), face.chin.x, 1.0 - face.chin.y);
                        gl.uniform2f(gl.getUniformLocation(progWarp, 'uCheekL'), face.cheekL.x, 1.0 - face.cheekL.y);
                        gl.uniform2f(gl.getUniformLocation(progWarp, 'uCheekR'), face.cheekR.x, 1.0 - face.cheekR.y);
                        gl.uniform2f(gl.getUniformLocation(progWarp, 'uEyeL'), face.eyeL.x, 1.0 - face.eyeL.y);
                        gl.uniform2f(gl.getUniformLocation(progWarp, 'uEyeR'), face.eyeR.x, 1.0 - face.eyeR.y);
                        gl.uniform2f(gl.getUniformLocation(progWarp, 'uNoseL'), face.noseL.x, 1.0 - face.noseL.y);
                        gl.uniform2f(gl.getUniformLocation(progWarp, 'uNoseR'), face.noseR.x, 1.0 - face.noseR.y);
                        gl.uniform1f(gl.getUniformLocation(progWarp, 'uFaceRadius'), face.radius);
                    }
                    if (body) {
                        gl.uniform4f(gl.getUniformLocation(progWarp, 'uBodyRect'), body.cx, 1.0 - body.botY, 1.0 - body.topY, body.halfW);
                    }
                    gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
                    texForGrade = texMid;
                }

                // Pass 2 -> glCanvas
                gl.bindFramebuffer(gl.FRAMEBUFFER, null);
                gl.viewport(0, 0, targetW, targetH);
                gl.useProgram(progGrade);
                bindQuad(progGrade);
                gl.activeTexture(gl.TEXTURE0);
                gl.bindTexture(gl.TEXTURE_2D, texForGrade);
                gl.uniform1i(gl.getUniformLocation(progGrade, 'uTex'), 0);
                gl.uniform2f(gl.getUniformLocation(progGrade, 'uTexel'), 1.0 / targetW, 1.0 / targetH);
                gl.uniform3f(gl.getUniformLocation(progGrade, 'uWbGain'), wbGain[0], wbGain[1], wbGain[2]);
                gl.uniform1f(gl.getUniformLocation(progGrade, 'uBeautyActive'), beautyActive ? 1.0 : 0.0);
                gl.uniform1f(gl.getUniformLocation(progGrade, 'uProductGlow'), profile.productGlow / 100.0);
                gl.uniform1f(gl.getUniformLocation(progGrade, 'uColorPop'), profile.colorPop / 100.0);
                gl.uniform1f(gl.getUniformLocation(progGrade, 'uSkinSmooth'), profile.skinSmooth / 100.0);
                gl.uniform1f(gl.getUniformLocation(progGrade, 'uSkinBright'), profile.skinBright / 100.0);
                gl.uniform1f(gl.getUniformLocation(progGrade, 'uRosyTint'), profile.rosyTint / 100.0);
                gl.uniform1f(gl.getUniformLocation(progGrade, 'uLutMode'), lutMode);
                gl.uniform1f(gl.getUniformLocation(progGrade, 'uLutIntensity'), lutIntensity);
                gl.uniform1f(gl.getUniformLocation(progGrade, 'uSharpen'), sharpen);
                gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);

                lastRenderMeta = {
                    srcEl: sourceEl,
                    videoTime: videoTime,
                    imgSrcKey: imgSrcKey,
                    w: targetW,
                    h: targetH,
                    rev: profile.rev,
                    mirror: mirror,
                    sharpen: sharpen,
                    bypass: bypass,
                    ts: nowMs
                };
                return glCanvas;
            } catch (e) {
                contextLost = true;
                return null;
            }
        }

        function getLastOutputCanvas() {
            return (lastRenderMeta && glCanvas) ? glCanvas : null;
        }

        function getLastRenderMeta() {
            return lastRenderMeta ? Object.assign({}, lastRenderMeta) : null;
        }

        function getStatusSummary() {
            if (!isAvailable()) return 'GPU 미지원 (기본 화면)';
            const ai = aiTracker.getStatus();
            if (ai === 'active_all') return 'AI 478점·슬림 활성';
            if (ai === 'active_face') return 'AI 478점 얼굴형 활성';
            if (ai === 'loading') return 'AI 모델 로딩 중...';
            if (ai === 'offline_fallback') return 'GPU 광채·피부 활성';
            return 'GPU 광채·피부 활성';
        }

        function dispose() {
            aiTracker.dispose();
            if (gl) {
                try {
                    if (texSrc) gl.deleteTexture(texSrc);
                    if (texMid) gl.deleteTexture(texMid);
                    if (texMask) gl.deleteTexture(texMask);
                    for (let i = 0; i < 2; i++) {
                        if (texDenoise[i]) gl.deleteTexture(texDenoise[i]);
                        if (fboDenoise[i]) gl.deleteFramebuffer(fboDenoise[i]);
                    }
                    if (fboMid) gl.deleteFramebuffer(fboMid);
                    if (posBuf) gl.deleteBuffer(posBuf);
                    if (progDenoise) gl.deleteProgram(progDenoise);
                    if (progWarp) gl.deleteProgram(progWarp);
                    if (progGrade) gl.deleteProgram(progGrade);
                } catch (e) {}
            }
            gl = null;
            lastRenderMeta = null;
            contextLost = true;
        }

        return {
            isAvailable: isAvailable,
            processSource: processSource,
            getLastOutputCanvas: getLastOutputCanvas,
            getLastRenderMeta: getLastRenderMeta,
            getStatusSummary: getStatusSummary,
            dispose: dispose
        };
    }

    global.StudioBeautyFilter = {
        BEAUTY_SLIDER_KEYS: BEAUTY_SLIDER_KEYS.slice(),
        BEAUTY_PRESETS: BEAUTY_PRESETS,
        LUT_PRESETS: LUT_PRESETS,
        DEFAULT_BEAUTY_PROFILE: Object.assign({}, DEFAULT_BEAUTY_PROFILE),
        normalizeProfile: normalizeProfile,
        isEffectActive: isEffectActive,
        createBeautyPipeline: createBeautyPipeline
    };
})(typeof window !== 'undefined' ? window : globalThis);
