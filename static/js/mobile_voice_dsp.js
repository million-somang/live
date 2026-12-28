/* ============================================================================
 * Live Bridge — 공통 스마트폰 마이크 32-bit Float 음성 최적화 DSP 모듈
 * (static/js/mobile_voice_dsp.js)
 * - 모바일 송출 3종(/mobile-cam, /host/mobile, /remote-cam) 공용
 * - 1단 32-bit Float Web Audio 체인:
 *     HPF -> De-Mud(300Hz) -> Presence(3.2kHz) -> De-Ess(6.8kHz)
 *     -> Air Shelf(10kHz) -> Clean Preamp -> DynamicsCompressor
 *     -> Tanh Soft Limiter(-1dBFS) -> AnalyserNode(실시간 dB 미터)
 * - 원격 프로파일(/api/audio/voice-profile) rev 변경 시 setTargetAtTime() 무중단 반영
 * - 핸드폰 UI는 읽기 전용 실시간 레벨 미터 HUD만 제공 (조작 버튼 없음)
 * ============================================================================ */
(function (global) {
    'use strict';

    const VOICE_PRESETS = {
        far_clear: {
            id: 'far_clear',
            label: '📡 원거리 선명',
            desc: '삼각대 1~2m · 실내 울림 컷 + 한국어 자음 명료도 부스트',
            hpfHz: 95,
            hpfQ: 0.71,
            mudHz: 300,
            mudDb: -4.0,
            mudQ: 1.4,
            presHz: 3200,
            presDb: 4.5,
            presQ: 1.1,
            deessHz: 6800,
            deessDb: -1.5,
            deessQ: 2.5,
            airHz: 10000,
            airDb: 1.5,
            preampGain: 2.2,
            compThreshold: -26,
            compRatio: 3.5,
            compKnee: 12,
            compAttack: 0.008,
            compRelease: 0.14,
            browserNS: false,
            browserAGC: false,
        },
        near_broadcast: {
            id: 'near_broadcast',
            label: '🎙️ 근거리 방송',
            desc: '30~60cm 근거리 · 자연스러운 방송 톤 + 치찰음 완화',
            hpfHz: 80,
            hpfQ: 0.71,
            mudHz: 260,
            mudDb: -2.0,
            mudQ: 1.4,
            presHz: 3000,
            presDb: 2.5,
            presQ: 1.1,
            deessHz: 6800,
            deessDb: -2.5,
            deessQ: 2.5,
            airHz: 10000,
            airDb: 1.0,
            preampGain: 1.35,
            compThreshold: -22,
            compRatio: 2.8,
            compKnee: 12,
            compAttack: 0.010,
            compRelease: 0.15,
            browserNS: false,
            browserAGC: false,
        },
        noise_suppress: {
            id: 'noise_suppress',
            label: '🔇 소음 억제',
            desc: '에어컨·생활소음 환경 · 브라우저 NS + 저역 강력 컷',
            hpfHz: 120,
            hpfQ: 0.8,
            mudHz: 320,
            mudDb: -4.5,
            mudQ: 1.5,
            presHz: 3300,
            presDb: 4.0,
            presQ: 1.1,
            deessHz: 6500,
            deessDb: -2.0,
            deessQ: 2.5,
            airHz: 10000,
            airDb: 0.0,
            preampGain: 1.8,
            compThreshold: -24,
            compRatio: 3.2,
            compKnee: 10,
            compAttack: 0.006,
            compRelease: 0.12,
            browserNS: true,
            browserAGC: true,
        },
        raw: {
            id: 'raw',
            label: '🎧 원음',
            desc: 'A/B 비교용 바이패스 (필터·컴프레서 미적용)',
            hpfHz: 20,
            hpfQ: 0.71,
            mudHz: 300,
            mudDb: 0.0,
            mudQ: 1.4,
            presHz: 3200,
            presDb: 0.0,
            presQ: 1.1,
            deessHz: 6800,
            deessDb: 0.0,
            deessQ: 2.5,
            airHz: 10000,
            airDb: 0.0,
            preampGain: 1.0,
            compThreshold: 0,
            compRatio: 1.0,
            compKnee: 0,
            compAttack: 0.01,
            compRelease: 0.1,
            browserNS: false,
            browserAGC: false,
        },
    };

    const DEFAULT_PROFILE = {
        preset: 'far_clear',
        clarity_db: 0.0,
        noise_reduction: 35,
        preamp_gain_pct: 100,
        aec_enabled: false,
        bypass: false,
        rev: 1,
    };

    function clamp(val, min, max, fallback) {
        const n = Number(val);
        if (!Number.isFinite(n)) return fallback;
        return Math.max(min, Math.min(max, n));
    }

    function normalizeProfile(raw) {
        const src = raw && typeof raw === 'object' ? raw : {};
        const presetId = String(src.preset || DEFAULT_PROFILE.preset).trim().toLowerCase();
        const preset = VOICE_PRESETS[presetId] ? presetId : DEFAULT_PROFILE.preset;
        return {
            preset,
            clarity_db: clamp(src.clarity_db, -3.0, 6.0, DEFAULT_PROFILE.clarity_db),
            noise_reduction: Math.round(clamp(src.noise_reduction, 0, 100, DEFAULT_PROFILE.noise_reduction)),
            preamp_gain_pct: Math.round(clamp(src.preamp_gain_pct, 50, 300, DEFAULT_PROFILE.preamp_gain_pct)),
            aec_enabled: !!src.aec_enabled,
            bypass: !!src.bypass,
            rev: Math.max(0, Math.round(clamp(src.rev, 0, 1e9, 0))),
        };
    }

    function buildSoftLimiterCurve(ceiling) {
        const samples = 1024;
        const curve = new Float32Array(samples);
        const ceil = clamp(ceiling, 0.5, 1.0, 0.89);
        for (let i = 0; i < samples; i++) {
            const x = (i * 2) / (samples - 1) - 1;
            curve[i] = Math.tanh(x * 1.15) * ceil;
        }
        return curve;
    }

    function buildBypassCurve() {
        const samples = 2;
        const curve = new Float32Array(samples);
        curve[0] = -1;
        curve[1] = 1;
        return curve;
    }

    function safeSetParam(param, value, now, tc) {
        if (!param) return;
        try {
            if (typeof param.setTargetAtTime === 'function') {
                param.setTargetAtTime(value, now, tc || 0.04);
            } else {
                param.value = value;
            }
        } catch (e) {
            try { param.value = value; } catch (_) {}
        }
    }

    function createVoiceChain(audioCtx, sourceNode, initialProfile) {
        let profile = normalizeProfile(initialProfile);
        const nodes = [];
        let tail = sourceNode;

        function tryAttach(factory) {
            try {
                const node = factory();
                if (node) {
                    tail.connect(node);
                    tail = node;
                    nodes.push(node);
                    return node;
                }
            } catch (e) {}
            return null;
        }

        const hpfNode = tryAttach(() => {
            const n = audioCtx.createBiquadFilter();
            n.type = 'highpass';
            return n;
        });
        const mudNode = tryAttach(() => {
            const n = audioCtx.createBiquadFilter();
            n.type = 'peaking';
            return n;
        });
        const presNode = tryAttach(() => {
            const n = audioCtx.createBiquadFilter();
            n.type = 'peaking';
            return n;
        });
        const deessNode = tryAttach(() => {
            const n = audioCtx.createBiquadFilter();
            n.type = 'peaking';
            return n;
        });
        const airNode = tryAttach(() => {
            const n = audioCtx.createBiquadFilter();
            n.type = 'highshelf';
            return n;
        });
        const preampNode = tryAttach(() => audioCtx.createGain());
        const compNode = tryAttach(() => (
            typeof audioCtx.createDynamicsCompressor === 'function'
                ? audioCtx.createDynamicsCompressor()
                : null
        ));
        const limiterNode = tryAttach(() => {
            if (typeof audioCtx.createWaveShaper !== 'function') return null;
            const n = audioCtx.createWaveShaper();
            n.oversample = 'none';
            return n;
        });
        const analyserNode = tryAttach(() => {
            if (typeof audioCtx.createAnalyser !== 'function') return null;
            const n = audioCtx.createAnalyser();
            n.fftSize = 1024;
            n.smoothingTimeConstant = 0.25;
            return n;
        });

        const limiterCurveOn = buildSoftLimiterCurve(0.89); // -1 dBFS ceiling
        const limiterCurveOff = buildBypassCurve();
        const timeBuf = analyserNode ? new Float32Array(analyserNode.fftSize) : null;

        function applyProfile(nextProfile) {
            profile = normalizeProfile(nextProfile || profile);
            const isOff = profile.bypass || profile.preset === 'raw';
            const spec = isOff ? VOICE_PRESETS.raw : (VOICE_PRESETS[profile.preset] || VOICE_PRESETS.far_clear);
            const now = audioCtx.currentTime || 0;
            const tc = 0.04;

            if (hpfNode) {
                const effHpf = isOff ? 20 : clamp(spec.hpfHz + (profile.noise_reduction - 35) * 0.35, 65, 140, spec.hpfHz);
                safeSetParam(hpfNode.frequency, effHpf, now, tc);
                safeSetParam(hpfNode.Q, spec.hpfQ, now, tc);
            }
            if (mudNode) {
                safeSetParam(mudNode.frequency, spec.mudHz, now, tc);
                safeSetParam(mudNode.gain, isOff ? 0 : spec.mudDb, now, tc);
                safeSetParam(mudNode.Q, spec.mudQ, now, tc);
            }
            if (presNode) {
                const effPresDb = isOff ? 0 : clamp(spec.presDb + profile.clarity_db, -3.0, 8.0, spec.presDb);
                safeSetParam(presNode.frequency, spec.presHz, now, tc);
                safeSetParam(presNode.gain, effPresDb, now, tc);
                safeSetParam(presNode.Q, spec.presQ, now, tc);
            }
            if (deessNode) {
                safeSetParam(deessNode.frequency, spec.deessHz, now, tc);
                safeSetParam(deessNode.gain, isOff ? 0 : spec.deessDb, now, tc);
                safeSetParam(deessNode.Q, spec.deessQ, now, tc);
            }
            if (airNode) {
                safeSetParam(airNode.frequency, spec.airHz, now, tc);
                safeSetParam(airNode.gain, isOff ? 0 : spec.airDb, now, tc);
            }
            if (preampNode) {
                const effGain = isOff ? 1.0 : clamp(spec.preampGain * (profile.preamp_gain_pct / 100.0), 0.5, 3.5, spec.preampGain);
                safeSetParam(preampNode.gain, effGain, now, tc);
            }
            if (compNode) {
                safeSetParam(compNode.threshold, spec.compThreshold, now, tc);
                safeSetParam(compNode.ratio, spec.compRatio, now, tc);
                safeSetParam(compNode.knee, spec.compKnee, now, tc);
                safeSetParam(compNode.attack, spec.compAttack, now, tc);
                safeSetParam(compNode.release, spec.compRelease, now, tc);
            }
            if (limiterNode) {
                try {
                    limiterNode.curve = isOff ? limiterCurveOff : limiterCurveOn;
                } catch (e) {}
            }
            return profile;
        }

        function isDspActive() {
            return !(profile.bypass || profile.preset === 'raw');
        }

        function getProfile() {
            return Object.assign({}, profile);
        }

        function getOutputNode() {
            return tail;
        }

        function getMetrics() {
            if (!analyserNode || !timeBuf) {
                return { rmsDb: -60, peakDb: -60, levelPct: 0, status: 'low' };
            }
            try {
                analyserNode.getFloatTimeDomainData(timeBuf);
            } catch (e) {
                return { rmsDb: -60, peakDb: -60, levelPct: 0, status: 'low' };
            }
            let sumSq = 0;
            let peak = 0;
            const len = timeBuf.length;
            for (let i = 0; i < len; i++) {
                const v = timeBuf[i];
                const av = v < 0 ? -v : v;
                if (av > peak) peak = av;
                sumSq += v * v;
            }
            const rms = Math.sqrt(sumSq / Math.max(1, len));
            const rmsDb = rms > 1e-6 ? Math.max(-60, Math.min(0, 20 * Math.log10(rms))) : -60;
            const peakDb = peak > 1e-6 ? Math.max(-60, Math.min(0, 20 * Math.log10(peak))) : -60;
            const levelPct = Math.round(Math.max(0, Math.min(100, ((rmsDb + 60) / 60) * 100)));
            let status = 'ok';
            if (peakDb >= -1.0 || rmsDb >= -6.0) status = 'clip';
            else if (rmsDb < -32.0) status = 'low';
            return {
                rmsDb: Math.round(rmsDb * 10) / 10,
                peakDb: Math.round(peakDb * 10) / 10,
                levelPct,
                status,
            };
        }

        function dispose() {
            nodes.forEach((n) => {
                try { n.disconnect(); } catch (e) {}
            });
        }

        applyProfile(profile);

        return {
            applyProfile,
            getProfile,
            isDspActive,
            getOutputNode,
            getMetrics,
            dispose,
        };
    }

    const _lastConstraintMap = new WeakMap();
    async function applyTrackConstraints(audioTrack, rawProfile) {
        if (!audioTrack || typeof audioTrack.applyConstraints !== 'function') return false;
        const profile = normalizeProfile(rawProfile);
        const spec = (profile.bypass || profile.preset === 'raw')
            ? VOICE_PRESETS.raw
            : (VOICE_PRESETS[profile.preset] || VOICE_PRESETS.far_clear);
        const useNs = !profile.bypass && (spec.browserNS || profile.noise_reduction >= 65);
        const useAgc = !profile.bypass && spec.browserAGC;
        const useAec = !!profile.aec_enabled;
        const key = `${useAec ? 1 : 0}|${useNs ? 1 : 0}|${useAgc ? 1 : 0}`;
        if (_lastConstraintMap.get(audioTrack) === key) return true;
        _lastConstraintMap.set(audioTrack, key);
        try {
            await audioTrack.applyConstraints({
                echoCancellation: useAec,
                noiseSuppression: useNs,
                autoGainControl: useAgc,
            });
            return true;
        } catch (e) {
            return false;
        }
    }

    function createRemoteProfileSync(opts) {
        const options = opts || {};
        const url = String(options.url || '/api/audio/voice-profile');
        const intervalMs = Math.max(1000, Number(options.intervalMs || 2500));
        const onProfile = typeof options.onProfile === 'function' ? options.onProfile : function () {};
        let timer = null;
        let lastRev = -1;
        let currentProfile = normalizeProfile(options.initialProfile);
        let inFlight = false;

        async function fetchNow(forceNotify) {
            if (inFlight) return currentProfile;
            inFlight = true;
            try {
                const sep = url.includes('?') ? '&' : '?';
                const res = await fetch(`${url}${sep}_=${Date.now()}`, { cache: 'no-store' });
                if (res && res.ok) {
                    const data = await res.json();
                    if (data && data.status === 'ok' && data.profile) {
                        const next = normalizeProfile(data.profile);
                        const changed = forceNotify || lastRev !== next.rev;
                        currentProfile = next;
                        lastRev = next.rev;
                        if (changed) {
                            onProfile(Object.assign({}, next));
                        }
                    }
                }
            } catch (e) {
            } finally {
                inFlight = false;
            }
            return currentProfile;
        }

        function start() {
            if (timer) return;
            fetchNow(true);
            timer = setInterval(() => fetchNow(false), intervalMs);
        }

        function stop() {
            if (timer) {
                clearInterval(timer);
                timer = null;
            }
        }

        return {
            start,
            stop,
            fetchNow,
            getProfile: () => Object.assign({}, currentProfile),
        };
    }

    function ensureMeterStyles() {
        if (document.getElementById('mobileVoiceDspHudStyles')) return;
        const style = document.createElement('style');
        style.id = 'mobileVoiceDspHudStyles';
        style.textContent = `
            .mv-meter-hud {
                display: inline-flex;
                align-items: center;
                gap: 7px;
                background: rgba(15, 23, 42, 0.82);
                border: 1px solid rgba(255, 255, 255, 0.22);
                color: #f8fafc;
                border-radius: 999px;
                padding: 4px 10px;
                font-size: 0.7rem;
                font-weight: 800;
                backdrop-filter: blur(8px);
                pointer-events: none;
                max-width: min(360px, calc(100vw - 24px));
                box-shadow: 0 4px 14px rgba(2, 6, 23, 0.35);
            }
            .mv-meter-preset {
                white-space: nowrap;
                color: #93c5fd;
                flex-shrink: 0;
            }
            .mv-meter-track {
                position: relative;
                width: 68px;
                height: 7px;
                background: rgba(255, 255, 255, 0.16);
                border-radius: 999px;
                overflow: hidden;
                flex-shrink: 0;
            }
            .mv-meter-fill {
                height: 100%;
                width: 0%;
                background: #10b981;
                border-radius: 999px;
                transition: width 0.06s linear, background-color 0.12s ease;
            }
            .mv-meter-fill.is-low { background: #f59e0b; }
            .mv-meter-fill.is-ok { background: #10b981; }
            .mv-meter-fill.is-clip { background: #ef4444; }
            .mv-meter-db {
                min-width: 42px;
                text-align: right;
                font-variant-numeric: tabular-nums;
                color: #e2e8f0;
                white-space: nowrap;
            }
            .mv-meter-state {
                white-space: nowrap;
                font-size: 0.66rem;
                padding: 1px 6px;
                border-radius: 999px;
                background: rgba(16, 185, 129, 0.22);
                color: #6ee7b7;
            }
            .mv-meter-state.is-low {
                background: rgba(245, 158, 11, 0.22);
                color: #fcd34d;
            }
            .mv-meter-state.is-clip {
                background: rgba(239, 68, 68, 0.28);
                color: #fca5a5;
            }
        `;
        document.head.appendChild(style);
    }

    function createMeterHud(containerEl) {
        if (!containerEl) return { update: function () {} };
        ensureMeterStyles();
        containerEl.classList.add('mv-meter-hud');
        containerEl.setAttribute('aria-label', '실시간 마이크 레벨 모니터');
        containerEl.innerHTML = `
            <span class="mv-meter-preset" data-role="preset">📡 원거리 선명</span>
            <span class="mv-meter-track"><span class="mv-meter-fill is-low" data-role="fill"></span></span>
            <span class="mv-meter-db" data-role="db">-60 dB</span>
            <span class="mv-meter-state is-low" data-role="state">🟡 작음</span>
        `;
        const presetEl = containerEl.querySelector('[data-role="preset"]');
        const fillEl = containerEl.querySelector('[data-role="fill"]');
        const dbEl = containerEl.querySelector('[data-role="db"]');
        const stateEl = containerEl.querySelector('[data-role="state"]');

        function update(metrics, rawProfile) {
            const m = metrics || { rmsDb: -60, levelPct: 0, status: 'low' };
            const p = normalizeProfile(rawProfile);
            const isOff = p.bypass || p.preset === 'raw';
            const spec = isOff ? VOICE_PRESETS.raw : (VOICE_PRESETS[p.preset] || VOICE_PRESETS.far_clear);
            if (presetEl) presetEl.textContent = spec.label;
            if (fillEl) {
                fillEl.style.width = `${Math.max(0, Math.min(100, m.levelPct || 0))}%`;
                fillEl.className = `mv-meter-fill is-${m.status || 'low'}`;
            }
            if (dbEl) dbEl.textContent = `${Math.round(m.rmsDb)} dB`;
            if (stateEl) {
                stateEl.className = `mv-meter-state is-${m.status || 'low'}`;
                stateEl.textContent = m.status === 'clip'
                    ? '🔴 과입력'
                    : (m.status === 'ok' ? '🟢 적정' : '🟡 작음');
            }
        }

        return { update };
    }

    global.MobileVoiceDsp = {
        VOICE_PRESETS,
        DEFAULT_PROFILE,
        normalizeProfile,
        createVoiceChain,
        applyTrackConstraints,
        createRemoteProfileSync,
        createMeterHud,
    };
})(window);
