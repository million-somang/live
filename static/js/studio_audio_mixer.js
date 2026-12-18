/**
 * 골라방 LIVE — R3 효과음 패드 · BGM 자동 덕킹(Auto-Ducking) · 음원 관리 엔진
 * - 순수 결정론적 AutoDuckingEngine 상태 머신 (IDLE <-> DUCKED)
 * - Web Audio API 믹서 그래프 (BGM/SFX/Master + MediaStreamAudioDestinationNode)
 * - 라이브 마이크 AnalyserNode + window.getStudioTelemetryState() 연동
 * - 테넌트별 커스텀 음원 업로드/교체/삭제/재생 및 내장 신디사이저 폴백
 */
(function (global) {
    'use strict';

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

    function parseStrictFiniteNumber(val, fallback) {
        if (typeof val === 'number') {
            return Number.isFinite(val) ? val : fallback;
        }
        if (typeof val === 'string') {
            const trimmed = val.trim();
            if (!trimmed) return fallback;
            const parsed = Number(trimmed);
            return Number.isFinite(parsed) ? parsed : fallback;
        }
        return fallback;
    }

    // ------------------------------------------------------------------
    // 1. 순수 결정론적 AutoDuckingEngine (IDLE <-> DUCKED)
    // ------------------------------------------------------------------
    class AutoDuckingEngine {
        constructor(options = {}) {
            this.attackMs = Number(options.attackMs ?? 120);
            this.holdMs = Number(options.holdMs ?? 650);
            this.releaseMs = Number(options.releaseMs ?? 600);
            this.duckRatio = Number(options.duckRatio ?? 0.25);
            this.speechThresholdDb = Number(options.speechThresholdDb ?? -34.0);
            this.baseVolume = Math.max(0, Math.min(1, Number(options.baseVolume ?? 0.35)));
            this.enabled = options.enabled !== undefined ? !!options.enabled : true;

            this.state = 'IDLE';
            this.currentGain = this.baseVolume;
            this.lastSpeechTs = 0;
            this.lastDb = -60.0;
            this.rampStartGain = this.baseVolume;
            this.rampTargetGain = this.baseVolume;
            this.rampStartTs = 0;
            this.rampDurationMs = 0;
        }

        _startRamp(targetGain, durationMs, nowMs) {
            const clampedTarget = Math.max(0, Math.min(1, Number(targetGain)));
            if (Math.abs(this.rampTargetGain - clampedTarget) < 0.0005 && this.rampDurationMs === durationMs) {
                return;
            }
            this.rampStartGain = this.currentGain;
            this.rampTargetGain = clampedTarget;
            this.rampStartTs = nowMs;
            this.rampDurationMs = Math.max(0, Number(durationMs) || 0);
        }

        _evalRamp(nowMs) {
            if (this.rampDurationMs <= 0) {
                this.currentGain = this.rampTargetGain;
                return this.currentGain;
            }
            const elapsed = Math.max(0, nowMs - this.rampStartTs);
            const t = Math.min(1, elapsed / this.rampDurationMs);
            this.currentGain = this.rampStartGain + (this.rampTargetGain - this.rampStartGain) * t;
            if (t >= 1) {
                this.rampDurationMs = 0;
                this.currentGain = this.rampTargetGain;
            }
            return this.currentGain;
        }

        setBaseVolume(v, nowMs = Date.now()) {
            const vol = Math.max(0, Math.min(1, Number(v)));
            if (!Number.isFinite(vol)) return this.currentGain;
            this.baseVolume = vol;
            if (!this.enabled || this.state === 'IDLE') {
                this.rampStartGain = vol;
                this.rampTargetGain = vol;
                this.rampDurationMs = 0;
                this.currentGain = vol;
            } else {
                const duckedTarget = vol * this.duckRatio;
                this._startRamp(duckedTarget, Math.min(80, this.attackMs), nowMs);
                this._evalRamp(nowMs);
            }
            return this.currentGain;
        }

        setEnabled(flag, nowMs = Date.now()) {
            this.enabled = !!flag;
            if (!this.enabled) {
                this.state = 'IDLE';
                this.rampStartGain = this.baseVolume;
                this.rampTargetGain = this.baseVolume;
                this.rampDurationMs = 0;
                this.currentGain = this.baseVolume;
            } else if (this.state === 'IDLE') {
                this._startRamp(this.baseVolume, 0, nowMs);
                this._evalRamp(nowMs);
            }
            return this.getState();
        }

        setConfig(cfg = {}) {
            if (cfg.attack_ms !== undefined || cfg.attackMs !== undefined) {
                this.attackMs = Math.max(10, Number(cfg.attack_ms ?? cfg.attackMs));
            }
            if (cfg.hold_ms !== undefined || cfg.holdMs !== undefined) {
                this.holdMs = Math.max(50, Number(cfg.hold_ms ?? cfg.holdMs));
            }
            if (cfg.release_ms !== undefined || cfg.releaseMs !== undefined) {
                this.releaseMs = Math.max(50, Number(cfg.release_ms ?? cfg.releaseMs));
            }
            if (cfg.duck_ratio !== undefined || cfg.duckRatio !== undefined) {
                this.duckRatio = Math.max(0.05, Math.min(1, Number(cfg.duck_ratio ?? cfg.duckRatio)));
            }
            if (cfg.speech_threshold_db !== undefined || cfg.speechThresholdDb !== undefined) {
                this.speechThresholdDb = Number(cfg.speech_threshold_db ?? cfg.speechThresholdDb);
            }
            if (cfg.bgm_volume !== undefined || cfg.baseVolume !== undefined) {
                this.setBaseVolume(cfg.bgm_volume ?? cfg.baseVolume);
            }
            if (cfg.ducking_enabled !== undefined || cfg.enabled !== undefined) {
                this.setEnabled(cfg.ducking_enabled ?? cfg.enabled);
            }
        }

        updateSpeechLevelDb(db, nowMs = Date.now()) {
            const levelDb = parseStrictFiniteNumber(db, -60.0);
            const ts = parseStrictFiniteNumber(nowMs, Date.now());
            this.lastDb = levelDb;

            if (!this.enabled) {
                this.state = 'IDLE';
                this.currentGain = this.baseVolume;
                this.rampTargetGain = this.baseVolume;
                this.rampDurationMs = 0;
                return this.getState();
            }

            const isSpeaking = levelDb >= this.speechThresholdDb;
            const duckedGain = this.baseVolume * this.duckRatio;

            if (this.state === 'IDLE') {
                if (isSpeaking) {
                    this.state = 'DUCKED';
                    this.lastSpeechTs = ts;
                    this._startRamp(duckedGain, this.attackMs, ts);
                } else if (Math.abs(this.rampTargetGain - this.baseVolume) > 0.0005) {
                    this._startRamp(this.baseVolume, this.releaseMs, ts);
                }
            } else {
                // DUCKED
                if (isSpeaking) {
                    this.lastSpeechTs = ts;
                    if (Math.abs(this.rampTargetGain - duckedGain) > 0.0005) {
                        this._startRamp(duckedGain, this.attackMs, ts);
                    }
                } else if ((ts - this.lastSpeechTs) >= this.holdMs) {
                    this.state = 'IDLE';
                    this._startRamp(this.baseVolume, this.releaseMs, ts);
                }
            }

            this._evalRamp(ts);
            return this.getState();
        }

        getState() {
            return {
                state: this.state,
                isDucked: this.state === 'DUCKED',
                enabled: this.enabled,
                gain: Number(this.currentGain.toFixed(5)),
                baseVolume: this.baseVolume,
                duckRatio: this.duckRatio,
                speechThresholdDb: this.speechThresholdDb,
                attackMs: this.attackMs,
                holdMs: this.holdMs,
                releaseMs: this.releaseMs,
                lastDb: this.lastDb
            };
        }
    }

    // ------------------------------------------------------------------
    // 2. Web Audio API 믹서 그래프 & 음원 라이브러리 상태
    // ------------------------------------------------------------------
    const DEFAULT_BUILTIN_SFX = [
        { id: 'sfx_clap', slot_key: 'sfx_clap', kind: 'SFX', label: '박수', emoji: '👏', is_builtin: true, is_custom: false, audio_url: '/api/studio/audio/builtin/sfx_clap' },
        { id: 'sfx_order_thanks', slot_key: 'sfx_order_thanks', kind: 'SFX', label: '주문 감사', emoji: '🔔', is_builtin: true, is_custom: false, audio_url: '/api/studio/audio/builtin/sfx_order_thanks' },
        { id: 'sfx_timesale', slot_key: 'sfx_timesale', kind: 'SFX', label: '타임세일 시작', emoji: '⚡', is_builtin: true, is_custom: false, audio_url: '/api/studio/audio/builtin/sfx_timesale' },
        { id: 'sfx_fanfare', slot_key: 'sfx_fanfare', kind: 'SFX', label: '당첨 팡파레', emoji: '🎉', is_builtin: true, is_custom: false, audio_url: '/api/studio/audio/builtin/sfx_fanfare' },
        { id: 'sfx_attention', slot_key: 'sfx_attention', kind: 'SFX', label: '주목 알람', emoji: '📣', is_builtin: true, is_custom: false, audio_url: '/api/studio/audio/builtin/sfx_attention' }
    ];

    const DEFAULT_BUILTIN_BGM = [
        { id: 'bgm_lounge', slot_key: 'bgm_lounge', kind: 'BGM', label: '잔잔한 라운지', emoji: '🎵', is_builtin: true, is_custom: false, audio_url: '/api/studio/audio/builtin/bgm_lounge' },
        { id: 'bgm_upbeat', slot_key: 'bgm_upbeat', kind: 'BGM', label: '경쾌한 라이브 팝', emoji: '🎶', is_builtin: true, is_custom: false, audio_url: '/api/studio/audio/builtin/bgm_upbeat' }
    ];

    const duckingEngine = new AutoDuckingEngine({
        attackMs: 120,
        holdMs: 650,
        releaseMs: 600,
        duckRatio: 0.25,
        speechThresholdDb: -34.0,
        baseVolume: 0.35,
        enabled: true
    });

    let audioCtx = null;
    let bgmGainNode = null;
    let sfxGainNode = null;
    let masterGainNode = null;
    let mixedDestNode = null;
    let micStreamRef = null;
    let micSourceNode = null;
    let micAnalyserNode = null;
    let micMixGainNode = null;
    let micTimeBuf = null;

    let sfxList = [...DEFAULT_BUILTIN_SFX];
    let bgmList = [...DEFAULT_BUILTIN_BGM];
    let sfxVolume = 0.85;
    let bgmPlaying = false;
    let activeBgmSlotOrId = '';
    let activeBgmSource = null;
    let activeBgmSynthTimer = null;
    let replacingTargetSlotKey = '';
    let replacingTargetId = '';
    let settingsSaveTimer = null;
    const decodedBufferCache = new Map();

    function ensureAudioGraph() {
        const AudioCtx = global.AudioContext || global.webkitAudioContext;
        if (!AudioCtx) return null;
        if (!audioCtx) {
            try {
                audioCtx = new AudioCtx({ sampleRate: 48000 });
            } catch (e) {
                audioCtx = new AudioCtx();
            }
            bgmGainNode = audioCtx.createGain();
            sfxGainNode = audioCtx.createGain();
            masterGainNode = audioCtx.createGain();

            bgmGainNode.gain.value = duckingEngine.getState().gain;
            sfxGainNode.gain.value = sfxVolume;
            masterGainNode.gain.value = 1.0;

            bgmGainNode.connect(masterGainNode);
            sfxGainNode.connect(masterGainNode);
            masterGainNode.connect(audioCtx.destination);

            if (typeof audioCtx.createMediaStreamDestination === 'function') {
                mixedDestNode = audioCtx.createMediaStreamDestination();
                masterGainNode.connect(mixedDestNode);
            }
        }
        if (audioCtx.state === 'suspended') {
            audioCtx.resume().catch(() => {});
        }
        syncMicStreamToMixer();
        return audioCtx;
    }

    function syncMicStreamToMixer() {
        if (!audioCtx) return;
        const stream = typeof global.getStudioMicStream === 'function' ? global.getStudioMicStream() : null;
        if (stream === micStreamRef) return;

        if (micSourceNode) {
            try { micSourceNode.disconnect(); } catch (e) {}
            micSourceNode = null;
        }
        if (micAnalyserNode) {
            try { micAnalyserNode.disconnect(); } catch (e) {}
            micAnalyserNode = null;
        }
        if (micMixGainNode) {
            try { micMixGainNode.disconnect(); } catch (e) {}
            micMixGainNode = null;
        }
        micStreamRef = stream;

        if (stream && typeof stream.getAudioTracks === 'function' && stream.getAudioTracks().length > 0) {
            try {
                micSourceNode = audioCtx.createMediaStreamSource(stream);
                micAnalyserNode = audioCtx.createAnalyser();
                micAnalyserNode.fftSize = 1024;
                micTimeBuf = new Float32Array(micAnalyserNode.fftSize);
                micSourceNode.connect(micAnalyserNode);
                if (mixedDestNode) {
                    micMixGainNode = audioCtx.createGain();
                    micMixGainNode.gain.value = 1.0;
                    micSourceNode.connect(micMixGainNode);
                    micMixGainNode.connect(mixedDestNode);
                }
            } catch (e) {}
        }
    }

    function getAnalyserMicDb() {
        if (!micAnalyserNode || !micTimeBuf) return -60.0;
        try {
            micAnalyserNode.getFloatTimeDomainData(micTimeBuf);
            let sum = 0;
            for (let i = 0; i < micTimeBuf.length; i++) {
                const s = micTimeBuf[i];
                sum += s * s;
            }
            const rms = Math.sqrt(sum / micTimeBuf.length);
            if (rms <= 1e-4) return -60.0;
            return Math.max(-60.0, Math.min(0.0, 20 * Math.log10(rms)));
        } catch (e) {
            return -60.0;
        }
    }

    function applyBgmGainToAudioNode(gainVal) {
        if (!bgmGainNode || !audioCtx) return;
        const safeVal = Math.max(0, Math.min(1, Number(gainVal)));
        try {
            if (typeof bgmGainNode.gain.setTargetAtTime === 'function') {
                bgmGainNode.gain.setTargetAtTime(safeVal, audioCtx.currentTime, 0.025);
            } else {
                bgmGainNode.gain.value = safeVal;
            }
        } catch (e) {
            bgmGainNode.gain.value = safeVal;
        }
    }

    // ------------------------------------------------------------------
    // 3. 오프라인 내장 신디사이저 폴백 + 버퍼 디코더
    // ------------------------------------------------------------------
    function playBuiltinSynthSfx(slotKey) {
        const ctx = ensureAudioGraph();
        if (!ctx || !sfxGainNode) return;
        const now = ctx.currentTime;
        const key = String(slotKey || '');

        const tone = (freq, startOff, dur, type = 'sine', peak = 0.4) => {
            const osc = ctx.createOscillator();
            const g = ctx.createGain();
            osc.type = type;
            osc.frequency.setValueAtTime(freq, now + startOff);
            g.gain.setValueAtTime(0.001, now + startOff);
            g.gain.linearRampToValueAtTime(peak, now + startOff + 0.02);
            g.gain.exponentialRampToValueAtTime(0.001, now + startOff + dur);
            osc.connect(g);
            g.connect(sfxGainNode);
            osc.start(now + startOff);
            osc.stop(now + startOff + dur + 0.02);
        };

        if (key === 'sfx_clap') {
            for (let i = 0; i < 6; i++) {
                tone(320 + (i % 3) * 140, i * 0.06, 0.09, 'triangle', 0.35);
            }
        } else if (key === 'sfx_order_thanks') {
            tone(880, 0, 0.18, 'sine', 0.45);
            tone(1318.5, 0.09, 0.35, 'triangle', 0.45);
        } else if (key === 'sfx_timesale') {
            tone(587.33, 0, 0.12, 'sawtooth', 0.28);
            tone(880, 0.1, 0.12, 'sawtooth', 0.32);
            tone(1174.66, 0.2, 0.28, 'triangle', 0.4);
        } else if (key === 'sfx_fanfare') {
            [523.25, 659.25, 783.99, 1046.5].forEach((f, idx) => {
                tone(f, idx * 0.08, 0.45, 'triangle', 0.42);
            });
        } else {
            tone(784, 0, 0.15, 'sine', 0.4);
            tone(1046.5, 0.14, 0.28, 'sine', 0.4);
        }
    }

    function startBuiltinSynthBgmLoop(slotKey) {
        stopActiveBgmSource();
        const ctx = ensureAudioGraph();
        if (!ctx || !bgmGainNode) return;
        const chords = String(slotKey) === 'bgm_upbeat'
            ? [[261.63, 329.63, 392.0], [293.66, 369.99, 440.0], [329.63, 415.30, 493.88], [392.0, 493.88, 587.33]]
            : [[220.0, 261.63, 329.63], [196.0, 246.94, 293.66], [174.61, 220.0, 261.63], [196.0, 246.94, 293.66]];
        let step = 0;
        const playStep = () => {
            if (!bgmPlaying || !audioCtx || !bgmGainNode) return;
            const now = audioCtx.currentTime;
            const chord = chords[step % chords.length];
            step++;
            chord.forEach((f) => {
                const osc = audioCtx.createOscillator();
                const g = audioCtx.createGain();
                osc.type = 'sine';
                osc.frequency.setValueAtTime(f, now);
                g.gain.setValueAtTime(0.001, now);
                g.gain.linearRampToValueAtTime(0.18, now + 0.15);
                g.gain.exponentialRampToValueAtTime(0.001, now + 1.45);
                osc.connect(g);
                g.connect(bgmGainNode);
                osc.start(now);
                osc.stop(now + 1.5);
            });
        };
        playStep();
        activeBgmSynthTimer = setInterval(playStep, 1500);
    }

    async function fetchDecodedAudioBuffer(url) {
        if (!url) return null;
        if (decodedBufferCache.has(url)) {
            return decodedBufferCache.get(url);
        }
        const ctx = ensureAudioGraph();
        if (!ctx || typeof ctx.decodeAudioData !== 'function') return null;
        const res = await fetch(url);
        if (!res.ok) throw new Error('음원 로드 실패: ' + res.status);
        const arrBuf = await res.arrayBuffer();
        const audioBuf = await ctx.decodeAudioData(arrBuf);
        decodedBufferCache.set(url, audioBuf);
        return audioBuf;
    }

    function findSoundItem(kind, slotOrId) {
        const list = kind === 'BGM' ? bgmList : sfxList;
        const key = String(slotOrId || '');
        if (!key) return list[0] || null;
        return list.find((item) => String(item.slot_key || '') === key || String(item.id || '') === key) || null;
    }

    function stopActiveBgmSource() {
        if (activeBgmSynthTimer) {
            clearInterval(activeBgmSynthTimer);
            activeBgmSynthTimer = null;
        }
        if (activeBgmSource) {
            try { activeBgmSource.stop(); } catch (e) {}
            try { activeBgmSource.disconnect(); } catch (e) {}
            activeBgmSource = null;
        }
    }

    // ------------------------------------------------------------------
    // 4. 공개 믹서 제어 API
    // ------------------------------------------------------------------
    async function playSfx(slotOrId) {
        const item = findSoundItem('SFX', slotOrId);
        const ctx = ensureAudioGraph();
        const slotKey = item ? item.slot_key : String(slotOrId || 'sfx_clap');

        if (!ctx || !sfxGainNode) {
            toast(`🔊 효과음 재생: ${item ? item.label : slotKey}`);
            return true;
        }

        const audioUrl = item && item.audio_url ? item.audio_url : `/api/studio/audio/builtin/${encodeURIComponent(slotKey)}`;
        try {
            const buf = await fetchDecodedAudioBuffer(audioUrl);
            if (buf) {
                const src = ctx.createBufferSource();
                src.buffer = buf;
                src.connect(sfxGainNode);
                src.start(0);
                return true;
            }
        } catch (e) {
            // 폴백: 오프라인 신디사이저 효과음
        }
        playBuiltinSynthSfx(slotKey);
        return true;
    }

    async function playBgm(slotOrId) {
        const selectEl = document.getElementById('bgmTrackSelect') || document.querySelector('[data-audio-sync-role="bgm-select"]');
        const requested = slotOrId || (selectEl ? selectEl.value : '') || (bgmList[0] ? bgmList[0].slot_key : 'bgm_lounge');
        const item = findSoundItem('BGM', requested);
        const targetId = item ? (item.slot_key || String(item.id)) : String(requested);

        const ctx = ensureAudioGraph();
        stopActiveBgmSource();
        bgmPlaying = true;
        activeBgmSlotOrId = targetId;
        syncBgmControlsUI();

        if (!ctx || !bgmGainNode) {
            toast(`🎵 BGM 재생 시작: ${item ? item.label : targetId}`);
            return true;
        }

        applyBgmGainToAudioNode(duckingEngine.getState().gain);
        const audioUrl = item && item.audio_url ? item.audio_url : `/api/studio/audio/builtin/${encodeURIComponent(targetId)}`;

        try {
            const buf = await fetchDecodedAudioBuffer(audioUrl);
            if (!bgmPlaying || activeBgmSlotOrId !== targetId) return false;
            if (buf) {
                const src = ctx.createBufferSource();
                src.buffer = buf;
                src.loop = true;
                src.connect(bgmGainNode);
                src.start(0);
                activeBgmSource = src;
                toast(`🎵 BGM 재생 중: ${item ? item.label : targetId}`);
                return true;
            }
        } catch (e) {}

        if (bgmPlaying) {
            startBuiltinSynthBgmLoop(targetId);
            toast(`🎵 BGM 재생 중: ${item ? item.label : targetId}`);
        }
        return true;
    }

    function stopBgm() {
        bgmPlaying = false;
        stopActiveBgmSource();
        syncBgmControlsUI();
        return true;
    }

    function toggleBgm() {
        if (bgmPlaying) {
            stopBgm();
            toast('⏹️ BGM 재생을 중지했습니다.');
            return false;
        }
        return playBgm();
    }

    function setBgmVolume(val, persist = true) {
        let num = Number(val);
        if (!Number.isFinite(num)) return duckingEngine.baseVolume;
        if (num > 1) num = num / 100;
        num = Math.max(0, Math.min(1, num));
        duckingEngine.setBaseVolume(num, Date.now());
        applyBgmGainToAudioNode(duckingEngine.getState().gain);
        syncVolumeControlsUI();
        if (persist) scheduleSaveSettings();
        return num;
    }

    function setSfxVolume(val, persist = true) {
        let num = Number(val);
        if (!Number.isFinite(num)) return sfxVolume;
        if (num > 1) num = num / 100;
        sfxVolume = Math.max(0, Math.min(1, num));
        if (sfxGainNode && audioCtx) {
            sfxGainNode.gain.value = sfxVolume;
        }
        syncVolumeControlsUI();
        if (persist) scheduleSaveSettings();
        return sfxVolume;
    }

    function setDuckingEnabled(enabled, persist = true) {
        const state = duckingEngine.setEnabled(!!enabled, Date.now());
        applyBgmGainToAudioNode(state.gain);
        syncDuckingUI(state);
        if (persist) scheduleSaveSettings();
        return state;
    }

    function updateSpeechLevelDb(db, nowMs = Date.now()) {
        const state = duckingEngine.updateSpeechLevelDb(db, nowMs);
        applyBgmGainToAudioNode(state.gain);
        syncDuckingUI(state);
        return state;
    }

    function getDuckingState() {
        return duckingEngine.getState();
    }

    function getMixedAudioStream(allowCreate = false) {
        if (!audioCtx && allowCreate) {
            ensureAudioGraph();
        }
        if (audioCtx && audioCtx.state === 'running' && mixedDestNode && mixedDestNode.stream) {
            const tracks = mixedDestNode.stream.getAudioTracks();
            if (tracks && tracks.some((t) => t && t.readyState === 'live')) {
                return mixedDestNode.stream;
            }
        }
        if (typeof global.getStudioMicStream === 'function') {
            const micStream = global.getStudioMicStream();
            if (micStream && typeof micStream.getAudioTracks === 'function') {
                const liveTracks = micStream.getAudioTracks().filter((t) => t && t.readyState === 'live');
                if (liveTracks.length > 0) return micStream;
            }
        }
        return null;
    }

    // ------------------------------------------------------------------
    // 5. DOM 바인딩 & 동기화 (Primary IDs + [data-audio-sync-role])
    // ------------------------------------------------------------------
    function syncBgmControlsUI() {
        const toggleBtns = new Set();
        const pBtn = document.getElementById('btnBgmPlayStop');
        if (pBtn) toggleBtns.add(pBtn);
        document.querySelectorAll('[data-audio-sync-role="bgm-toggle"]').forEach((el) => toggleBtns.add(el));
        toggleBtns.forEach((btn) => {
            btn.innerText = bgmPlaying ? '⏹️ BGM 정지' : '▶️ BGM 재생';
            btn.classList.toggle('active', bgmPlaying);
        });

        const selects = new Set();
        const pSel = document.getElementById('bgmTrackSelect');
        if (pSel) selects.add(pSel);
        document.querySelectorAll('[data-audio-sync-role="bgm-select"]').forEach((el) => selects.add(el));
        if (activeBgmSlotOrId) {
            selects.forEach((sel) => {
                if (sel.value !== activeBgmSlotOrId) sel.value = activeBgmSlotOrId;
            });
        }
    }

    function syncVolumeControlsUI() {
        const pct = Math.round(duckingEngine.baseVolume * 100);
        const sliders = new Set();
        const pSlider = document.getElementById('bgmVolumeSlider');
        if (pSlider) sliders.add(pSlider);
        document.querySelectorAll('[data-audio-sync-role="bgm-volume"]').forEach((el) => sliders.add(el));
        sliders.forEach((s) => {
            if (String(s.value) !== String(pct)) s.value = String(pct);
        });

        const labels = new Set();
        const pVal = document.getElementById('bgmVolumeVal');
        if (pVal) labels.add(pVal);
        document.querySelectorAll('[data-audio-sync-role="bgm-volume-val"]').forEach((el) => labels.add(el));
        labels.forEach((l) => {
            l.innerText = `${pct}%`;
        });

        const sfxPct = Math.round(sfxVolume * 100);
        document.querySelectorAll('#sfxVolumeSlider, [data-audio-sync-role="sfx-volume"]').forEach((s) => {
            if (String(s.value) !== String(sfxPct)) s.value = String(sfxPct);
        });
    }

    function syncDuckingUI(state) {
        const st = state || duckingEngine.getState();
        const chks = new Set();
        const pChk = document.getElementById('chkAutoDucking');
        if (pChk) chks.add(pChk);
        document.querySelectorAll('[data-audio-sync-role="ducking-toggle"]').forEach((el) => chks.add(el));
        chks.forEach((c) => {
            c.checked = !!st.enabled;
        });

        const badges = new Set();
        const pBadge = document.getElementById('duckingStatusBadge');
        if (pBadge) badges.add(pBadge);
        document.querySelectorAll('[data-audio-sync-role="ducking-badge"]').forEach((el) => badges.add(el));

        badges.forEach((b) => {
            b.classList.remove('is-ducked', 'is-idle', 'is-off');
            if (!st.enabled) {
                b.innerText = '덕킹 꺼짐';
                b.classList.add('is-off');
            } else if (st.isDucked) {
                b.innerText = '🗣️ 발화 감지 · BGM 감소 중';
                b.classList.add('is-ducked');
            } else {
                b.innerText = '🦆 덕킹 대기';
                b.classList.add('is-idle');
            }
        });

        const consoleStatus = document.getElementById('bgmConsoleStatus');
        if (consoleStatus) {
            consoleStatus.innerText = !st.enabled ? '덕킹 꺼짐' : (st.isDucked ? '감소 중' : '대기 중');
        }
    }

    function bindSfxGridDelegation(gridEl) {
        if (!gridEl || gridEl.dataset.sfxDelegated) return;
        gridEl.dataset.sfxDelegated = '1';
        gridEl.addEventListener('click', (ev) => {
            const btn = ev.target && ev.target.closest ? ev.target.closest('[data-sound-slot]') : null;
            if (!btn) return;
            const slotAttr = btn.getAttribute('data-sound-slot') || '';
            if (slotAttr) playSfx(slotAttr);
        });
    }

    function renderSfxPadGrids() {
        const grids = new Set();
        const primary = document.getElementById('sfxPadGrid');
        if (primary) grids.add(primary);
        document.querySelectorAll('[data-audio-sync-role="sfx-grid"]').forEach((el) => grids.add(el));

        grids.forEach((g) => {
            bindSfxGridDelegation(g);
            const isQuick = g.id === 'sfxQuickPadGrid';
            const itemsToRender = isQuick ? sfxList.slice(0, 5) : sfxList;
            const btnClass = isQuick ? 'ax-sfx-btn sfx-quick-btn' : 'btn-action ax-sfx-btn sfx-pad-btn';
            g.innerHTML = itemsToRender.map((item) => {
                const slotAttr = escapeHtml(item.slot_key || String(item.id));
                const emoji = escapeHtml(item.emoji || '🔊');
                const label = escapeHtml(item.label || '효과음');
                return `<button type="button" class="${btnClass}" data-audio-action="play-sfx" data-sound-slot="${slotAttr}">${emoji} ${label}</button>`;
            }).join('');
        });
    }

    function renderBgmTrackSelects() {
        const selects = new Set();
        const primary = document.getElementById('bgmTrackSelect');
        if (primary) selects.add(primary);
        document.querySelectorAll('[data-audio-sync-role="bgm-select"]').forEach((el) => selects.add(el));

        const optsHtml = bgmList.map((item) => {
            const val = escapeHtml(item.slot_key || String(item.id));
            const emoji = escapeHtml(item.emoji || '🎵');
            const label = escapeHtml(item.label || '배경음');
            const customTag = item.is_custom ? ' (업로드)' : '';
            return `<option value="${val}">${emoji} ${label}${customTag}</option>`;
        }).join('');

        selects.forEach((sel) => {
            const prev = sel.value || activeBgmSlotOrId;
            sel.innerHTML = optsHtml;
            if (prev && bgmList.some((x) => String(x.slot_key || x.id) === prev)) {
                sel.value = prev;
            }
        });
    }

    function bindAudioLibraryDelegation(listEl) {
        if (!listEl || listEl.dataset.audioLibDelegated) return;
        listEl.dataset.audioLibDelegated = '1';
        listEl.addEventListener('click', (ev) => {
            const btn = ev.target && ev.target.closest ? ev.target.closest('[data-audio-action]') : null;
            if (!btn) return;
            const action = btn.getAttribute('data-audio-action');
            if (action === 'play-bgm') {
                playBgm(btn.getAttribute('data-sound-slot') || '');
            } else if (action === 'play-sfx') {
                playSfx(btn.getAttribute('data-sound-slot') || '');
            } else if (action === 'replace') {
                startReplaceAudioItem(
                    btn.getAttribute('data-sound-kind') || 'SFX',
                    btn.getAttribute('data-sound-slot') || '',
                    btn.getAttribute('data-sound-id') || '',
                    btn.getAttribute('data-sound-label') || ''
                );
            } else if (action === 'delete') {
                const rawId = Number(btn.getAttribute('data-sound-id'));
                if (Number.isFinite(rawId) && rawId > 0) deleteAudioItem(rawId);
            }
        });
    }

    function renderAudioManagerList() {
        const listEl = document.getElementById('audioLibraryList');
        if (!listEl) return;
        bindAudioLibraryDelegation(listEl);

        const allItems = [
            ...sfxList.map((x) => ({ ...x, _kindLabel: '효과음 (SFX)' })),
            ...bgmList.map((x) => ({ ...x, _kindLabel: '배경음 (BGM)' }))
        ];

        if (allItems.length === 0) {
            listEl.innerHTML = '<div style="padding:14px; text-align:center; color:#64748b; font-size:0.8rem;">등록된 음원이 없습니다.</div>';
            return;
        }

        listEl.innerHTML = allItems.map((item) => {
            const isBgm = item.kind === 'BGM';
            const slotOrId = escapeHtml(item.slot_key || String(item.id));
            const numId = typeof item.id === 'number' ? item.id : null;
            const kindBadge = isBgm
                ? '<span class="ax-badge ax-badge-indigo">BGM</span>'
                : '<span class="ax-badge ax-badge-neutral">SFX</span>';
            const sourceBadge = item.is_custom
                ? '<span class="ax-badge ax-badge-success">내 음원</span>'
                : '<span class="ax-badge ax-badge-neutral">기본 내장</span>';
            const metaText = item.original_filename
                ? `${escapeHtml(item.original_filename)} (${Math.max(1, Math.round((item.file_size || 0) / 1024))}KB)`
                : '기본 내장 사운드';

            const playBtn = isBgm
                ? `<button type="button" class="btn-guide-mini" data-audio-action="play-bgm" data-sound-slot="${slotOrId}">▶ 재생</button>`
                : `<button type="button" class="btn-guide-mini" data-audio-action="play-sfx" data-sound-slot="${slotOrId}">▶ 재생</button>`;

            const replaceBtn = `<button type="button" class="btn-guide-mini" data-audio-action="replace" data-sound-kind="${escapeHtml(item.kind)}" data-sound-slot="${escapeHtml(item.slot_key || '')}" data-sound-id="${escapeHtml(item.id ?? '')}" data-sound-label="${escapeHtml(item.label || '')}">🔄 교체</button>`;

            const deleteBtn = (item.is_custom && numId !== null)
                ? `<button type="button" class="btn-guide-mini" style="color:#b91c1c; border-color:#fecaca;" data-audio-action="delete" data-sound-id="${numId}">🗑️ 삭제</button>`
                : '';

            return `
                <div class="ax-audio-lib-row" style="display:flex; justify-content:space-between; align-items:center; gap:8px; padding:8px 10px; border:1px solid #e2e8f0; border-radius:8px; background:#f8fafc;">
                    <div style="min-width:0; flex:1;">
                        <div style="display:flex; align-items:center; gap:6px; flex-wrap:wrap;">
                            <span>${escapeHtml(item.emoji || '🔊')}</span>
                            <strong style="font-size:0.82rem; color:#0f172a;">${escapeHtml(item.label || '')}</strong>
                            ${kindBadge}
                            ${sourceBadge}
                        </div>
                        <div style="font-size:0.72rem; color:#64748b; margin-top:2px;">${metaText}</div>
                    </div>
                    <div style="display:flex; align-items:center; gap:4px; flex-shrink:0;">
                        ${playBtn}
                        ${replaceBtn}
                        ${deleteBtn}
                    </div>
                </div>
            `;
        }).join('');
    }

    function populateUploadSlotSelect() {
        const kindSel = document.getElementById('audioUploadKindSelect');
        const slotSel = document.getElementById('audioUploadSlotSelect');
        if (!slotSel) return;
        const kind = kindSel ? kindSel.value : 'SFX';
        const items = (kind === 'BGM' ? bgmList : sfxList).filter((x) => x.is_builtin || String(x.slot_key || '').startsWith('sfx_') || String(x.slot_key || '').startsWith('bgm_'));
        const prev = slotSel.value;
        slotSel.innerHTML = `<option value="">새 커스텀 슬롯 추가</option>` + items.map((x) => {
            return `<option value="${escapeHtml(x.slot_key || '')}">${escapeHtml(x.emoji || '')} ${escapeHtml(x.label || '')} 교체</option>`;
        }).join('');
        if (prev) slotSel.value = prev;
    }

    // ------------------------------------------------------------------
    // 6. 서버 API 연동 (/api/studio/audio*)
    // ------------------------------------------------------------------
    async function reloadLibrary() {
        try {
            const res = await fetch('/api/studio/audio');
            if (!res.ok) return null;
            const data = await res.json();
            if (Array.isArray(data.sfx)) sfxList = data.sfx;
            if (Array.isArray(data.bgm)) bgmList = data.bgm;
            if (data.settings) {
                duckingEngine.setConfig(data.settings);
                if (data.settings.sfx_volume !== undefined) {
                    sfxVolume = Math.max(0, Math.min(1, Number(data.settings.sfx_volume)));
                }
                if (bgmGainNode && audioCtx) applyBgmGainToAudioNode(duckingEngine.getState().gain);
                if (sfxGainNode && audioCtx) sfxGainNode.gain.value = sfxVolume;
            }
            renderSfxPadGrids();
            renderBgmTrackSelects();
            renderAudioManagerList();
            populateUploadSlotSelect();
            syncVolumeControlsUI();
            syncDuckingUI();
            syncBgmControlsUI();
            return data;
        } catch (e) {
            renderSfxPadGrids();
            renderBgmTrackSelects();
            return null;
        }
    }

    function scheduleSaveSettings() {
        if (settingsSaveTimer) clearTimeout(settingsSaveTimer);
        settingsSaveTimer = setTimeout(async () => {
            const st = duckingEngine.getState();
            const headers = { 'Content-Type': 'application/json' };
            const csrfTok = getCsrfToken();
            if (csrfTok) headers['X-CSRF-Token'] = csrfTok;
            try {
                await fetch('/api/studio/audio/settings', {
                    method: 'POST',
                    headers,
                    body: JSON.stringify({
                        bgm_volume: st.baseVolume,
                        sfx_volume: sfxVolume,
                        ducking_enabled: st.enabled,
                        duck_ratio: st.duckRatio,
                        speech_threshold_db: st.speechThresholdDb
                    })
                });
            } catch (e) {}
        }, 250);
    }

    async function handleAudioUploadSubmit(ev) {
        if (ev) ev.preventDefault();
        const fileInput = document.getElementById('audioUploadFileInput');
        const kindSel = document.getElementById('audioUploadKindSelect');
        const labelInput = document.getElementById('audioUploadLabelInput');
        const slotSel = document.getElementById('audioUploadSlotSelect');
        const submitBtn = document.getElementById('btnSubmitAudioUpload');

        const file = fileInput && fileInput.files ? fileInput.files[0] : null;
        if (!file) {
            toast('업로드할 오디오 파일을 선택해 주세요.');
            return;
        }
        const kind = kindSel ? kindSel.value : 'SFX';
        const label = (labelInput ? labelInput.value.trim() : '') || file.name.replace(/\.[^.]+$/, '');
        const slotKey = (slotSel ? slotSel.value.trim() : '') || replacingTargetSlotKey;

        const fd = new FormData();
        fd.append('file', file);
        fd.append('kind', kind);
        fd.append('label', label);
        if (slotKey) fd.append('slot_key', slotKey);
        if (replacingTargetId) fd.append('replace_id', replacingTargetId);

        const headers = {};
        const csrfTok = getCsrfToken();
        if (csrfTok) headers['X-CSRF-Token'] = csrfTok;

        if (submitBtn) {
            submitBtn.disabled = true;
            submitBtn.innerText = '업로드 중...';
        }
        try {
            const res = await fetch('/api/studio/audio/upload', {
                method: 'POST',
                headers,
                body: fd
            });
            const data = await res.json();
            if (!res.ok || data.status === 'error') {
                toast(data.message || '음원 업로드에 실패했습니다.');
                return;
            }
            decodedBufferCache.clear();
            replacingTargetSlotKey = '';
            replacingTargetId = '';
            if (fileInput) fileInput.value = '';
            if (labelInput) labelInput.value = '';
            if (slotSel) slotSel.value = '';
            await reloadLibrary();
            toast(`✅ '${label}' 음원이 저장되었습니다.`);
        } catch (e) {
            toast('음원 업로드 통신 오류: ' + e.message);
        } finally {
            if (submitBtn) {
                submitBtn.disabled = false;
                submitBtn.innerText = '⬆️ 음원 업로드 저장';
            }
        }
    }

    function startReplaceAudioItem(kind, slotKey, idVal, label) {
        openAudioManagerModal();
        const kindSel = document.getElementById('audioUploadKindSelect');
        const labelInput = document.getElementById('audioUploadLabelInput');
        const slotSel = document.getElementById('audioUploadSlotSelect');
        const fileInput = document.getElementById('audioUploadFileInput');

        if (kindSel) kindSel.value = kind === 'BGM' ? 'BGM' : 'SFX';
        populateUploadSlotSelect();

        replacingTargetSlotKey = slotKey || '';
        replacingTargetId = (!slotKey && idVal && !Number.isNaN(Number(idVal))) ? String(idVal) : '';

        if (slotSel && slotKey) slotSel.value = slotKey;
        if (labelInput) labelInput.value = label || '';
        if (fileInput) fileInput.click();
        toast(`🔄 '${label || slotKey}' 교체할 파일을 선택해 주세요.`);
    }

    async function deleteAudioItem(soundId) {
        if (!confirm('선택한 사용자 음원을 삭제하시겠습니까?')) return;
        const headers = {};
        const csrfTok = getCsrfToken();
        if (csrfTok) headers['X-CSRF-Token'] = csrfTok;
        try {
            const res = await fetch(`/api/studio/audio/${soundId}`, {
                method: 'DELETE',
                headers
            });
            const data = await res.json();
            if (!res.ok || data.status === 'error') {
                toast(data.message || '음원 삭제에 실패했습니다.');
                return;
            }
            decodedBufferCache.clear();
            await reloadLibrary();
            toast('🗑️ 음원이 삭제되었습니다.');
        } catch (e) {
            toast('음원 삭제 오류: ' + e.message);
        }
    }

    function openAudioManagerModal() {
        const modal = document.getElementById('audioManagerModal');
        if (modal) modal.style.display = 'flex';
        reloadLibrary();
    }

    function closeAudioManagerModal() {
        const modal = document.getElementById('audioManagerModal');
        if (modal) modal.style.display = 'none';
        replacingTargetSlotKey = '';
        replacingTargetId = '';
    }

    // ------------------------------------------------------------------
    // 7. 이벤트 바인딩 & 라이브 마이크 덕킹 루프
    // ------------------------------------------------------------------
    function bindDomControls() {
        document.querySelectorAll('#btnBgmPlayStop, [data-audio-sync-role="bgm-toggle"]').forEach((btn) => {
            if (btn.dataset.mixerBound) return;
            btn.dataset.mixerBound = '1';
            btn.addEventListener('click', () => toggleBgm());
        });

        document.querySelectorAll('#bgmTrackSelect, [data-audio-sync-role="bgm-select"]').forEach((sel) => {
            if (sel.dataset.mixerBound) return;
            sel.dataset.mixerBound = '1';
            sel.addEventListener('change', () => {
                activeBgmSlotOrId = sel.value;
                syncBgmControlsUI();
                if (bgmPlaying) playBgm(sel.value);
            });
        });

        document.querySelectorAll('#bgmVolumeSlider, [data-audio-sync-role="bgm-volume"]').forEach((slider) => {
            if (slider.dataset.mixerBound) return;
            slider.dataset.mixerBound = '1';
            slider.addEventListener('input', () => setBgmVolume(slider.value, false));
            slider.addEventListener('change', () => setBgmVolume(slider.value, true));
        });

        document.querySelectorAll('#sfxVolumeSlider, [data-audio-sync-role="sfx-volume"]').forEach((slider) => {
            if (slider.dataset.mixerBound) return;
            slider.dataset.mixerBound = '1';
            slider.addEventListener('input', () => setSfxVolume(slider.value, false));
            slider.addEventListener('change', () => setSfxVolume(slider.value, true));
        });

        document.querySelectorAll('#chkAutoDucking, [data-audio-sync-role="ducking-toggle"]').forEach((chk) => {
            if (chk.dataset.mixerBound) return;
            chk.dataset.mixerBound = '1';
            chk.addEventListener('change', () => setDuckingEnabled(chk.checked, true));
        });

        document.querySelectorAll('#btnOpenAudioManagerModal, #btnOpenAudioManagerFromTab, [data-audio-sync-role="open-manager"]').forEach((btn) => {
            if (btn.dataset.mixerBound) return;
            btn.dataset.mixerBound = '1';
            btn.addEventListener('click', () => openAudioManagerModal());
        });

        const uploadForm = document.getElementById('audioUploadForm');
        if (uploadForm && !uploadForm.dataset.mixerBound) {
            uploadForm.dataset.mixerBound = '1';
            uploadForm.addEventListener('submit', handleAudioUploadSubmit);
        }

        const kindSel = document.getElementById('audioUploadKindSelect');
        if (kindSel && !kindSel.dataset.mixerBound) {
            kindSel.dataset.mixerBound = '1';
            kindSel.addEventListener('change', populateUploadSlotSelect);
        }
    }

    let duckingPollTimer = null;
    function startDuckingMonitorLoop() {
        if (duckingPollTimer) return;
        duckingPollTimer = setInterval(() => {
            syncMicStreamToMixer();
            const analyserDb = getAnalyserMicDb();
            let telemetryDb = -60.0;
            if (typeof global.getStudioTelemetryState === 'function') {
                const tel = global.getStudioTelemetryState();
                const localDb = Number(tel.localPcDb !== undefined ? tel.localPcDb : -60.0);
                const serverDb = Number(tel.audioDb !== undefined ? tel.audioDb : -60.0);
                telemetryDb = Math.max(localDb, serverDb);
            }
            const effDb = Math.max(analyserDb, telemetryDb);
            if (bgmPlaying || micStreamRef || effDb > -59.0) {
                updateSpeechLevelDb(effDb, Date.now());
            } else {
                const st = duckingEngine.getState();
                if (st.isDucked) {
                    updateSpeechLevelDb(-60.0, Date.now());
                }
            }
        }, 65);
    }

    const StudioAudioMixer = {
        AutoDuckingEngine,
        playSfx,
        playBgm,
        stopBgm,
        toggleBgm,
        setBgmVolume,
        setSfxVolume,
        setDuckingEnabled,
        updateSpeechLevelDb,
        getDuckingState,
        getMixedAudioStream,
        reloadLibrary,
        openAudioManagerModal,
        closeAudioManagerModal,
        deleteAudioItem,
        startReplaceAudioItem,
        handleAudioUploadSubmit
    };

    global.AutoDuckingEngine = AutoDuckingEngine;
    global.StudioAudioMixer = StudioAudioMixer;
    global.openAudioManagerModal = openAudioManagerModal;
    global.closeAudioManagerModal = closeAudioManagerModal;

    document.addEventListener('DOMContentLoaded', () => {
        bindDomControls();
        renderSfxPadGrids();
        renderBgmTrackSelects();
        syncVolumeControlsUI();
        syncDuckingUI();
        syncBgmControlsUI();
        reloadLibrary();
        startDuckingMonitorLoop();
    });
})(window);
