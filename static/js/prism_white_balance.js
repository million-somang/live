(function (global) {
    'use strict';

    if (global.PrismWhiteBalance) return;

    const SAMPLE_SIZE = 48;
    const ANALYZE_INTERVAL_MS = 500;
    const MIN_GAIN = 0.84;
    const MAX_GAIN = 1.22;
    const EMA_ALPHA = 0.14;
    const EMA_ALPHA_INIT = 0.35;
    const SVG_HOST_ID = 'prismWbSvgFilterHost';
    const SVG_FILTER_ID = 'prismWbSvgFilter';
    const SVG_MATRIX_ID = 'prismWbSvgMatrix';

    const PRESETS = {
        natural: {
            label: '자연스럽게',
            wbStrength: 0.65,
            gamma: 0.94,
            lift: 0.03,
            contrast: 1.03,
            targetLuma: 132,
            maxLift: 0.05,
        },
        bright: {
            label: '화사하게',
            wbStrength: 0.85,
            gamma: 0.87,
            lift: 0.06,
            contrast: 1.05,
            targetLuma: 146,
            maxLift: 0.08,
        },
        vivid: {
            label: '강하게',
            wbStrength: 1.0,
            gamma: 0.81,
            lift: 0.09,
            contrast: 1.08,
            targetLuma: 158,
            maxLift: 0.11,
        },
        off: {
            label: '원본',
            wbStrength: 0,
            gamma: 1.0,
            lift: 0,
            contrast: 1.0,
            targetLuma: 128,
            maxLift: 0,
        },
    };

    const DEFAULT_PROFILE = {
        enabled: true,
        preset: 'bright',
        auto_wb: true,
        rev: 1,
    };

    function clamp(val, lo, hi) {
        if (val < lo) return lo;
        if (val > hi) return hi;
        return val;
    }

    function normalizeProfile(raw, base) {
        const src = (raw && typeof raw === 'object') ? raw : {};
        const b = (base && typeof base === 'object') ? base : DEFAULT_PROFILE;
        const presetRaw = String(src.preset !== undefined ? src.preset : (b.preset || 'bright')).trim().toLowerCase();
        const preset = PRESETS[presetRaw] ? presetRaw : 'bright';
        const enabled = src.enabled !== undefined ? Boolean(src.enabled) : (preset === 'off' ? false : Boolean(b.enabled !== undefined ? b.enabled : true));
        const autoWb = src.auto_wb !== undefined ? Boolean(src.auto_wb) : Boolean(b.auto_wb !== undefined ? b.auto_wb : true);
        const revNum = Number(src.rev !== undefined ? src.rev : (b.rev || 1));
        return {
            enabled: preset === 'off' ? false : enabled,
            preset: preset,
            auto_wb: autoWb,
            rev: Number.isFinite(revNum) && revNum > 0 ? Math.floor(revNum) : 1,
        };
    }

    function createEstimatorState() {
        return {
            initialized: false,
            gainR: 1.0,
            gainG: 1.0,
            gainB: 1.0,
            autoLift: 0.0,
            avgLuma: 128.0,
            lastAnalyzeTs: 0,
        };
    }

    function analyzePixels(rgba, pixelCount, state, presetCfg) {
        const st = state || createEstimatorState();
        const cfg = presetCfg || PRESETS.bright;
        const count = Math.max(0, Math.min(pixelCount || 0, Math.floor((rgba ? rgba.length : 0) / 4)));
        if (count <= 0) return st;

        let nSumR = 0, nSumG = 0, nSumB = 0, nCnt = 0;
        let mSumR = 0, mSumG = 0, mSumB = 0, mCnt = 0;
        let lumaSum = 0, lumaCnt = 0;

        for (let i = 0; i < count; i++) {
            const idx = i * 4;
            const r = rgba[idx];
            const g = rgba[idx + 1];
            const b = rgba[idx + 2];
            const luma = 0.299 * r + 0.587 * g + 0.114 * b;

            // 극단적 하이라이트 클리핑 및 암부 제외
            if (r > 248 && g > 248 && b > 248) continue;
            if (luma < 25) continue;

            lumaSum += luma;
            lumaCnt++;

            mSumR += r;
            mSumG += g;
            mSumB += b;
            mCnt++;

            const mx = r > g ? (r > b ? r : b) : (g > b ? g : b);
            const mn = r < g ? (r < b ? r : b) : (g < b ? g : b);
            // 고채도 원색 상품/의류 픽셀 제외 (조명 색온도 왜곡 방지)
            if ((mx - mn) <= 70) {
                nSumR += r;
                nSumG += g;
                nSumB += b;
                nCnt++;
            }
        }

        if (lumaCnt < 16) return st;

        const useNeutral = nCnt >= 32;
        const avgR = useNeutral ? (nSumR / nCnt) : (mSumR / Math.max(1, mCnt));
        const avgG = useNeutral ? (nSumG / nCnt) : (mSumG / Math.max(1, mCnt));
        const avgB = useNeutral ? (nSumB / nCnt) : (mSumB / Math.max(1, mCnt));
        const avgLuma = lumaSum / lumaCnt;

        const gray = (avgR + avgG + avgB) / 3.0;
        let rawR = clamp(gray / Math.max(1, avgR), MIN_GAIN, MAX_GAIN);
        let rawG = clamp(gray / Math.max(1, avgG), MIN_GAIN, MAX_GAIN);
        let rawB = clamp(gray / Math.max(1, avgB), MIN_GAIN, MAX_GAIN);

        // 녹색(평균 기준)으로 정규화하고 클램핑 유지해 밝기 급변 방지
        const gAnchor = rawG > 0.01 ? rawG : 1.0;
        if (Math.abs(gAnchor - 1.0) > 0.06) {
            rawR = clamp(rawR / gAnchor, MIN_GAIN, MAX_GAIN);
            rawG = 1.0;
            rawB = clamp(rawB / gAnchor, MIN_GAIN, MAX_GAIN);
        }

        const targetLift = clamp(((cfg.targetLuma - avgLuma) / 255.0) * 0.55, 0.0, cfg.maxLift);
        const alpha = st.initialized ? EMA_ALPHA : EMA_ALPHA_INIT;

        st.gainR = st.gainR + (rawR - st.gainR) * alpha;
        st.gainG = st.gainG + (rawG - st.gainG) * alpha;
        st.gainB = st.gainB + (rawB - st.gainB) * alpha;
        st.autoLift = st.autoLift + (targetLift - st.autoLift) * alpha;
        st.avgLuma = avgLuma;
        st.initialized = true;
        return st;
    }

    function softHighlightRolloff(v) {
        if (v <= 0.85) return v < 0 ? 0 : v;
        const over = v - 0.85;
        return 0.85 + 0.15 * (1.0 - Math.exp(-over / 0.18));
    }

    function buildSingleLut(effGain, liftTotal, gamma, contrast) {
        const lut = new Uint8Array(256);
        for (let i = 0; i < 256; i++) {
            let v = softHighlightRolloff((i / 255.0) * effGain);
            v = clamp(v + liftTotal * (1.0 - v) * 0.75, 0.0, 1.0);
            if (gamma !== 1.0) {
                v = Math.pow(v, gamma);
            }
            if (contrast !== 1.0) {
                v = clamp((v - 0.5) * contrast + 0.5, 0.0, 1.0);
            }
            lut[i] = Math.round(v * 255.0);
        }
        return lut;
    }

    function buildChannelLuts(profile, state) {
        const prof = normalizeProfile(profile);
        const cfg = (!prof.enabled || prof.preset === 'off') ? PRESETS.off : (PRESETS[prof.preset] || PRESETS.bright);
        const st = state || createEstimatorState();

        if (!prof.enabled || prof.preset === 'off') {
            const id = new Uint8Array(256);
            for (let i = 0; i < 256; i++) id[i] = i;
            return { lutR: id, lutG: id, lutB: id, effR: 1, effG: 1, effB: 1, liftTotal: 0, cfg: cfg };
        }

        const wbStr = prof.auto_wb !== false ? cfg.wbStrength : 0.0;
        const effR = 1.0 + (st.gainR - 1.0) * wbStr;
        const effG = 1.0 + (st.gainG - 1.0) * wbStr;
        const effB = 1.0 + (st.gainB - 1.0) * wbStr;
        const liftTotal = clamp(cfg.lift + (st.autoLift || 0), 0.0, 0.16);

        return {
            lutR: buildSingleLut(effR, liftTotal, cfg.gamma, cfg.contrast),
            lutG: buildSingleLut(effG, liftTotal, cfg.gamma, cfg.contrast),
            lutB: buildSingleLut(effB, liftTotal, cfg.gamma, cfg.contrast),
            effR: effR,
            effG: effG,
            effB: effB,
            liftTotal: liftTotal,
            cfg: cfg,
        };
    }

    function ensureSvgFilterMatrixElement() {
        if (typeof document === 'undefined' || !document.body || typeof document.createElementNS !== 'function') {
            return null;
        }
        let matrix = document.getElementById(SVG_MATRIX_ID);
        if (matrix) return matrix;
        try {
            const svgNS = 'http://www.w3.org/2000/svg';
            let host = document.getElementById(SVG_HOST_ID);
            if (!host) {
                host = document.createElementNS(svgNS, 'svg');
                host.setAttribute('id', SVG_HOST_ID);
                host.setAttribute('width', '0');
                host.setAttribute('height', '0');
                host.setAttribute('aria-hidden', 'true');
                host.style.cssText = 'position:fixed;top:0;left:0;width:0;height:0;pointer-events:none;overflow:hidden;';
                document.body.appendChild(host);
            }
            const defs = document.createElementNS(svgNS, 'defs');
            const filter = document.createElementNS(svgNS, 'filter');
            filter.setAttribute('id', SVG_FILTER_ID);
            filter.setAttribute('color-interpolation-filters', 'sRGB');
            matrix = document.createElementNS(svgNS, 'feColorMatrix');
            matrix.setAttribute('id', SVG_MATRIX_ID);
            matrix.setAttribute('type', 'matrix');
            matrix.setAttribute('values', '1 0 0 0 0  0 1 0 0 0  0 0 1 0 0  0 0 0 1 0');
            filter.appendChild(matrix);
            defs.appendChild(filter);
            host.appendChild(defs);
            return matrix;
        } catch (e) {
            return null;
        }
    }

    function createProcessor(options) {
        const opts = options || {};
        let profile = normalizeProfile(opts.initialProfile || DEFAULT_PROFILE);
        const state = createEstimatorState();
        let luts = buildChannelLuts(profile, state);
        let sampleCanvas = null;
        let sampleCtx = null;

        function isActive() {
            return Boolean(profile.enabled && profile.preset !== 'off');
        }

        function setProfile(nextProf) {
            profile = normalizeProfile(nextProf, profile);
            luts = buildChannelLuts(profile, state);
            return Object.assign({}, profile);
        }

        function getProfile() {
            return Object.assign({}, profile);
        }

        function ensureSampleCtx() {
            if (sampleCtx) return sampleCtx;
            if (typeof document === 'undefined') return null;
            try {
                sampleCanvas = document.createElement('canvas');
                sampleCanvas.width = SAMPLE_SIZE;
                sampleCanvas.height = SAMPLE_SIZE;
                sampleCtx = sampleCanvas.getContext('2d', { willReadFrequently: true, alpha: false });
                return sampleCtx;
            } catch (e) {
                return null;
            }
        }

        function analyzeSource(sourceEl, force) {
            if (!isActive() || !sourceEl) return false;
            const now = Date.now();
            if (!force && state.lastAnalyzeTs > 0 && (now - state.lastAnalyzeTs) < ANALYZE_INTERVAL_MS) {
                return false;
            }
            const sw = sourceEl.videoWidth || sourceEl.naturalWidth || sourceEl.width || 0;
            const sh = sourceEl.videoHeight || sourceEl.naturalHeight || sourceEl.height || 0;
            if (sw <= 0 || sh <= 0) return false;
            const sCtx = ensureSampleCtx();
            if (!sCtx) return false;
            try {
                sCtx.drawImage(sourceEl, 0, 0, SAMPLE_SIZE, SAMPLE_SIZE);
                const img = sCtx.getImageData(0, 0, SAMPLE_SIZE, SAMPLE_SIZE);
                const cfg = PRESETS[profile.preset] || PRESETS.bright;
                analyzePixels(img.data, SAMPLE_SIZE * SAMPLE_SIZE, state, cfg);
                state.lastAnalyzeTs = now;
                luts = buildChannelLuts(profile, state);
                return true;
            } catch (e) {
                return false;
            }
        }

        function applyToCanvas(ctx, width, height, sourceEl) {
            if (!isActive() || !ctx || width <= 0 || height <= 0) return false;
            try {
                analyzeSource(sourceEl || ctx.canvas, false);
                const imgData = ctx.getImageData(0, 0, width, height);
                const data = imgData.data;
                const lr = luts.lutR;
                const lg = luts.lutG;
                const lb = luts.lutB;
                const len = data.length;
                for (let i = 0; i < len; i += 4) {
                    data[i] = lr[data[i]];
                    data[i + 1] = lg[data[i + 1]];
                    data[i + 2] = lb[data[i + 2]];
                }
                ctx.putImageData(imgData, 0, 0);
                return true;
            } catch (e) {
                return false;
            }
        }

        function applyPreviewFilter(videoEl) {
            if (!videoEl || !videoEl.style) return;
            if (!isActive()) {
                if (videoEl.style.filter) videoEl.style.filter = '';
                return;
            }
            const cfg = luts.cfg || PRESETS.bright;
            const brightBoost = 1.0 + (luts.liftTotal * 0.9) + ((1.0 - cfg.gamma) * 0.35);
            const mat = ensureSvgFilterMatrixElement();
            if (mat) {
                const offset = clamp(luts.liftTotal * 0.42, 0, 0.08).toFixed(4);
                const rGain = (luts.effR * (1.0 + (1.0 - cfg.gamma) * 0.28)).toFixed(4);
                const gGain = (luts.effG * (1.0 + (1.0 - cfg.gamma) * 0.28)).toFixed(4);
                const bGain = (luts.effB * (1.0 + (1.0 - cfg.gamma) * 0.28)).toFixed(4);
                const valStr = `${rGain} 0 0 0 ${offset}  0 ${gGain} 0 0 ${offset}  0 0 ${bGain} 0 ${offset}  0 0 0 1 0`;
                mat.setAttribute('values', valStr);
                videoEl.style.filter = `url(#${SVG_FILTER_ID}) contrast(${cfg.contrast.toFixed(2)}) saturate(1.04)`;
            } else {
                videoEl.style.filter = `brightness(${brightBoost.toFixed(2)}) contrast(${cfg.contrast.toFixed(2)}) saturate(1.04)`;
            }
        }

        function getTelemetry() {
            return {
                active: isActive(),
                preset: profile.preset,
                enabled: profile.enabled,
                gainR: Number(state.gainR.toFixed(4)),
                gainG: Number(state.gainG.toFixed(4)),
                gainB: Number(state.gainB.toFixed(4)),
                effR: Number(luts.effR.toFixed(4)),
                effG: Number(luts.effG.toFixed(4)),
                effB: Number(luts.effB.toFixed(4)),
                autoLift: Number(state.autoLift.toFixed(4)),
                avgLuma: Number(state.avgLuma.toFixed(1)),
            };
        }

        return {
            setProfile: setProfile,
            getProfile: getProfile,
            isActive: isActive,
            analyzeSource: analyzeSource,
            applyToCanvas: applyToCanvas,
            applyPreviewFilter: applyPreviewFilter,
            getTelemetry: getTelemetry,
        };
    }

    function createRemoteProfileSync(config) {
        const cfg = config || {};
        const url = String(cfg.url || '');
        const intervalMs = Math.max(1000, Number(cfg.intervalMs || 2500));
        const onProfile = typeof cfg.onProfile === 'function' ? cfg.onProfile : null;
        let lastProf = normalizeProfile(cfg.initialProfile || DEFAULT_PROFILE);
        let timer = null;
        let running = false;
        let inFlight = false;

        async function pollOnce() {
            if (!url || inFlight) return;
            if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return;
            if (typeof fetch !== 'function') return;
            inFlight = true;
            try {
                const res = await fetch(url, { cache: 'no-store', credentials: 'same-origin' });
                if (!res || !res.ok) return;
                const data = await res.json();
                if (!data || data.status !== 'ok' || !data.profile) return;
                const next = normalizeProfile(data.profile, lastProf);
                const changed = (
                    next.rev !== lastProf.rev ||
                    next.enabled !== lastProf.enabled ||
                    next.preset !== lastProf.preset ||
                    next.auto_wb !== lastProf.auto_wb
                );
                if (changed) {
                    lastProf = next;
                    if (onProfile) onProfile(Object.assign({}, next));
                }
            } catch (e) {
            } finally {
                inFlight = false;
            }
        }

        function start() {
            if (running) return;
            running = true;
            pollOnce();
            timer = setInterval(pollOnce, intervalMs);
        }

        function stop() {
            running = false;
            if (timer !== null) {
                clearInterval(timer);
                timer = null;
            }
        }

        return {
            start: start,
            stop: stop,
            pollOnce: pollOnce,
        };
    }

    global.PrismWhiteBalance = {
        PRESETS: PRESETS,
        DEFAULT_PROFILE: DEFAULT_PROFILE,
        normalizeProfile: normalizeProfile,
        createEstimatorState: createEstimatorState,
        analyzePixels: analyzePixels,
        buildChannelLuts: buildChannelLuts,
        createProcessor: createProcessor,
        createRemoteProfileSync: createRemoteProfileSync,
    };
})(typeof window !== 'undefined' ? window : globalThis);
