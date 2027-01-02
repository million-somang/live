/**
 * Live Bridge — Shared Camera Audio Upload Worker Controller (window.CamAudioWorker)
 * Deduplicates PCM audio upload worker creation, buffering, and configuration sync
 * between mobile_cam.html and remote_cam.html with per-page preset parameters.
 */
(function (global) {
    'use strict';

    if (global.CamAudioWorker) return;

    function normalizePositiveInt(value, fallback) {
        var n = Number(value);
        return Number.isFinite(n) && n > 0 ? Math.floor(n) : fallback;
    }

    function buildWorkerSource(config) {
        var maxInFlight = normalizePositiveInt(config && config.maxInFlight, 2);
        var packetSamples = normalizePositiveInt(config && config.packetSamples, 3840);
        var maxBufferSamples = normalizePositiveInt(config && config.maxBufferSamples, 48000);
        var enableAdpcm24k = !(config && config.enableAdpcm24k === false);

        return [
            'const _ADPCM_STEP_TABLE = [',
            '    7, 8, 9, 10, 11, 12, 13, 14, 16, 17, 19, 21, 23, 25, 28, 31, 34, 37, 41, 45,',
            '    50, 55, 60, 66, 73, 80, 88, 97, 107, 118, 130, 143, 157, 173, 190, 209, 230, 253, 279, 307,',
            '    337, 371, 408, 449, 494, 544, 598, 658, 724, 796, 876, 963, 1060, 1166, 1282, 1411, 1552, 1707, 1878, 2066,',
            '    2272, 2499, 2749, 3024, 3327, 3660, 4026, 4428, 4871, 5358, 5894, 6484, 7132, 7845, 8630, 9493, 10442, 11487, 12635, 13899,',
            '    15289, 16818, 18500, 20350, 22385, 24623, 27086, 29794, 32767',
            '];',
            'const _ADPCM_INDEX_TABLE = [-1, -1, -1, -1, 2, 4, 6, 8, -1, -1, -1, -1, 2, 4, 6, 8];',
            'const ENABLE_ADPCM_24K = ' + (enableAdpcm24k ? 'true' : 'false') + ';',
            'let _adpcmStepIndex = 0;',
            'function encodeImaAdpcm24k(int16Array) {',
            '    if (!int16Array || int16Array.length < 2) return new Uint8Array(0);',
            '    const n24 = int16Array.length >> 1;',
            '    let s0 = (int16Array[0] + int16Array[1]) >> 1;',
            '    if (s0 > 32767) s0 = 32767; else if (s0 < -32768) s0 = -32768;',
            '    const nRest = n24 - 1;',
            '    const out = new Uint8Array(6 + ((nRest + 1) >> 1));',
            '    let idx = _adpcmStepIndex < 0 ? 0 : (_adpcmStepIndex > 88 ? 88 : _adpcmStepIndex);',
            '    out[0] = 0x49; out[1] = 0x41; out[2] = s0 & 0xFF; out[3] = (s0 >> 8) & 0xFF; out[4] = idx; out[5] = nRest & 1;',
            '    let predictor = s0, outPos = 6, hasLow = false, lowNib = 0;',
            '    for (let i = 1; i < n24; i++) {',
            '        const sample = (int16Array[i * 2] + int16Array[i * 2 + 1]) >> 1;',
            '        let diff = sample - predictor, code = 0;',
            '        if (diff < 0) { code = 8; diff = -diff; }',
            '        let step = _ADPCM_STEP_TABLE[idx], vpdiff = step >> 3;',
            '        if (diff >= step) { code |= 4; diff -= step; vpdiff += step; }',
            '        step >>= 1;',
            '        if (diff >= step) { code |= 2; diff -= step; vpdiff += step; }',
            '        step >>= 1;',
            '        if (diff >= step) { code |= 1; vpdiff += step; }',
            '        predictor = (code & 8) ? (predictor - vpdiff) : (predictor + vpdiff);',
            '        if (predictor > 32767) predictor = 32767; else if (predictor < -32768) predictor = -32768;',
            '        idx += _ADPCM_INDEX_TABLE[code];',
            '        if (idx < 0) idx = 0; else if (idx > 88) idx = 88;',
            '        if (!hasLow) { lowNib = code & 0x0F; hasLow = true; }',
            '        else { out[outPos++] = lowNib | ((code & 0x0F) << 4); hasLow = false; }',
            '    }',
            '    if (hasLow) out[outPos] = lowNib;',
            '    _adpcmStepIndex = idx;',
            '    return out;',
            '}',
            "let uploadUrlBase = '';",
            'let isActive = false;',
            'let audioInFlightCount = 0;',
            'const MAX_AUDIO_IN_FLIGHT = ' + maxInFlight + ';',
            'const AUDIO_PACKET_SAMPLES = ' + packetSamples + ';',
            'const MAX_BUFFER_SAMPLES = ' + maxBufferSamples + ';',
            'let audioSeq = 0;',
            'let pendingPcmChunks = [];',
            'let pendingPcmSamples = 0;',
            '',
            'function onPcmChunk(pcm16) {',
            '    if (!isActive || !pcm16 || !pcm16.length) return;',
            '    pendingPcmChunks.push(pcm16);',
            '    pendingPcmSamples += pcm16.length;',
            '    if (pendingPcmSamples >= AUDIO_PACKET_SAMPLES && audioInFlightCount < MAX_AUDIO_IN_FLIGHT) {',
            '        flushAudioChunks();',
            '    }',
            '}',
            '',
            'async function flushAudioChunks() {',
            '    if (!isActive || !uploadUrlBase || audioInFlightCount >= MAX_AUDIO_IN_FLIGHT || pendingPcmSamples < AUDIO_PACKET_SAMPLES) return;',
            '    audioInFlightCount++;',
            '    const mySeq = ++audioSeq;',
            '    try {',
            '        const chunks = pendingPcmChunks;',
            '        const totalSamples = pendingPcmSamples;',
            '        pendingPcmChunks = [];',
            '        pendingPcmSamples = 0;',
            '',
            '        const merged = new Int16Array(totalSamples);',
            '        let offset = 0;',
            '        for (let i = 0; i < chunks.length; i++) {',
            '            merged.set(chunks[i], offset);',
            '            offset += chunks[i].length;',
            '        }',
            '        const payload = totalSamples > MAX_BUFFER_SAMPLES',
            '            ? merged.subarray(totalSamples - MAX_BUFFER_SAMPLES)',
            '            : merged;',
            '',
            '        const encoded = ENABLE_ADPCM_24K ? encodeImaAdpcm24k(payload) : null;',
            '        const useAdpcm = Boolean(encoded && encoded.byteLength >= 6);',
            "        const sep = uploadUrlBase.includes('?') ? '&' : '?';",
            "        const url = uploadUrlBase + sep + 'seq=' + mySeq + (useAdpcm ? '&enc=ima_adpcm_24k' : '');",
            '        const bodyBuf = useAdpcm ? encoded : new Uint8Array(payload.buffer, payload.byteOffset, payload.byteLength);',
            "        const ctrl = typeof AbortController !== 'undefined' ? new AbortController() : null;",
            '        const timer = ctrl ? setTimeout(() => { try { ctrl.abort(); } catch (e) {} }, 1500) : null;',
            '        try {',
            '            await fetch(url, {',
            "                method: 'POST',",
            "                headers: { 'Content-Type': 'application/octet-stream' },",
            '                body: bodyBuf,',
            '                signal: ctrl ? ctrl.signal : undefined',
            '            });',
            '        } finally {',
            '            if (timer) clearTimeout(timer);',
            '        }',
            '    } catch (e) {',
            '    } finally {',
            '        audioInFlightCount = Math.max(0, audioInFlightCount - 1);',
            '        if (pendingPcmSamples >= AUDIO_PACKET_SAMPLES && audioInFlightCount < MAX_AUDIO_IN_FLIGHT) {',
            '            flushAudioChunks();',
            '        }',
            '    }',
            '}',
            '',
            'self.onmessage = (ev) => {',
            '    const msg = ev.data || {};',
            "    if (msg.type === 'config') {",
            "        if (typeof msg.uploadUrlBase === 'string') uploadUrlBase = msg.uploadUrlBase;",
            "        if (typeof msg.active === 'boolean') {",
            '            isActive = msg.active;',
            '            if (!isActive) {',
            '                pendingPcmChunks = [];',
            '                pendingPcmSamples = 0;',
            '                _adpcmStepIndex = 0;',
            '            }',
            '        }',
            "    } else if (msg.type === 'bindPort' && msg.port) {",
            '        msg.port.onmessage = (pEv) => {',
            '            onPcmChunk(pEv.data);',
            '        };',
            "    } else if (msg.type === 'pcm' && msg.pcm) {",
            '        onPcmChunk(msg.pcm);',
            '    }',
            '};'
        ].join('\n');
    }

    function createUploadWorker(config) {
        if (typeof Worker === 'undefined') return null;
        var workerCode = buildWorkerSource(config || {});
        try {
            var blob = new Blob([workerCode], { type: 'application/javascript' });
            return new Worker(URL.createObjectURL(blob));
        } catch (e) {
            var fallbackUrl = config && config.fallbackUrl;
            if (fallbackUrl) {
                try {
                    return new Worker(fallbackUrl);
                } catch (e2) {
                    return null;
                }
            }
            return null;
        }
    }

    function syncWorkerConfig(worker, config) {
        if (!worker || !config) return;
        worker.postMessage({
            type: 'config',
            uploadUrlBase: String(config.uploadUrlBase || ''),
            active: Boolean(config.active)
        });
    }

    global.CamAudioWorker = {
        buildWorkerSource: buildWorkerSource,
        createUploadWorker: createUploadWorker,
        syncWorkerConfig: syncWorkerConfig
    };
})(window);
