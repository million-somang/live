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

        return [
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
            "        const sep = uploadUrlBase.includes('?') ? '&' : '?';",
            "        const url = uploadUrlBase + sep + 'seq=' + mySeq;",
            "        const ctrl = typeof AbortController !== 'undefined' ? new AbortController() : null;",
            '        const timer = ctrl ? setTimeout(() => { try { ctrl.abort(); } catch (e) {} }, 1500) : null;',
            '        try {',
            '            await fetch(url, {',
            "                method: 'POST',",
            "                headers: { 'Content-Type': 'application/octet-stream' },",
            '                body: new Uint8Array(payload.buffer, payload.byteOffset, payload.byteLength),',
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
