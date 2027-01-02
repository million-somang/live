/**
 * Live Bridge SaaS Adaptive Encoder, Hardware Profiler & WebGL Sharpener
 * - Works on ANY SaaS seller PC (with or without dedicated GPU)
 * - detectHardwareProfile(): cores + hardware WebGL + MediaRecorder H.264 MIME probe
 * - createSharpener(strength): ultra-lightweight 3x3 unsharp mask shader (<1ms/frame)
 * - createBrowserH264Publisher(opts): 200ms sequential H.264 chunk upload for server -c:v copy passthrough
 *   with automatic 5s lag downgrade (1080p -> 720p) and error/stall fallback to server FFmpeg
 */
(function (global) {
    'use strict';

    const H264_MIME_CANDIDATES = [
        'video/x-matroska;codecs=avc1.4d402a',
        'video/x-matroska;codecs=avc1.42e01f',
        'video/x-matroska;codecs=avc1',
        'video/webm;codecs=h264'
    ];

    const SOFTWARE_GPU_REGEX = /swiftshader|llvmpipe|software|microsoft basic render|subzero|virtualbox/i;

    function detectHardwareProfile() {
        const cores = (typeof navigator !== 'undefined' && Number(navigator.hardwareConcurrency)) || 2;
        const deviceMemory = (typeof navigator !== 'undefined' && Number(navigator.deviceMemory)) || 0;

        let webglHardware = false;
        let gpuRenderer = '';
        try {
            if (typeof document !== 'undefined' && typeof document.createElement === 'function') {
                const probeCanvas = document.createElement('canvas');
                probeCanvas.width = 4;
                probeCanvas.height = 4;
                const gl = probeCanvas.getContext('webgl2', { powerPreference: 'high-performance', failIfMajorPerformanceCaveat: false })
                    || probeCanvas.getContext('webgl', { powerPreference: 'high-performance', failIfMajorPerformanceCaveat: false })
                    || probeCanvas.getContext('experimental-webgl');
                if (gl) {
                    const dbg = gl.getExtension('WEBGL_debug_renderer_info');
                    if (dbg) {
                        gpuRenderer = String(gl.getParameter(dbg.UNMASKED_RENDERER_WEBGL) || '');
                    } else {
                        gpuRenderer = String(gl.getParameter(gl.RENDERER) || '');
                    }
                    webglHardware = !SOFTWARE_GPU_REGEX.test(gpuRenderer);
                    const loseExt = gl.getExtension('WEBGL_lose_context');
                    if (loseExt && typeof loseExt.loseContext === 'function') {
                        try { loseExt.loseContext(); } catch (e) {}
                    }
                }
            }
        } catch (e) {
            webglHardware = false;
        }

        let h264MimeType = '';
        try {
            if (typeof MediaRecorder !== 'undefined' && typeof MediaRecorder.isTypeSupported === 'function') {
                for (let i = 0; i < H264_MIME_CANDIDATES.length; i++) {
                    const mime = H264_MIME_CANDIDATES[i];
                    if (MediaRecorder.isTypeSupported(mime)) {
                        h264MimeType = mime;
                        break;
                    }
                }
            }
        } catch (e) {
            h264MimeType = '';
        }

        const h264Supported = Boolean(h264MimeType);
        const webCodecsApiAvailable = (
            typeof VideoEncoder === 'function'
            && typeof VideoFrame === 'function'
            && typeof VideoEncoder.isConfigSupported === 'function'
        );
        let tier = 'fallback';
        let recommendedResolution = '720p';
        let recommendedBitrateKbps = 5000;
        let recommendedSharpen = webglHardware;
        let recommendedInputMode = 'server_mjpeg';

        if (webCodecsApiAvailable && cores >= 4 && webglHardware) {
            tier = 'high';
            recommendedResolution = '1080p';
            recommendedBitrateKbps = 6500;
            recommendedSharpen = true;
            recommendedInputMode = 'h264_annexb_passthrough';
        } else if (h264Supported && cores >= 4 && webglHardware) {
            tier = 'high';
            recommendedResolution = '1080p';
            recommendedBitrateKbps = 6500;
            recommendedSharpen = true;
            recommendedInputMode = 'h264_passthrough';
        } else if (webCodecsApiAvailable) {
            tier = 'standard';
            recommendedResolution = '720p';
            recommendedBitrateKbps = 4500;
            recommendedSharpen = webglHardware;
            recommendedInputMode = 'h264_annexb_passthrough';
        } else if (h264Supported) {
            tier = 'standard';
            recommendedResolution = '720p';
            recommendedBitrateKbps = 4500;
            recommendedSharpen = webglHardware;
            recommendedInputMode = 'h264_passthrough';
        }

        const can1440p = Boolean(webglHardware && cores >= 4 && (h264Supported || webCodecsApiAvailable));

        return {
            cores: cores,
            deviceMemory: deviceMemory,
            webglHardware: webglHardware,
            gpuRenderer: gpuRenderer,
            h264Supported: h264Supported,
            h264MimeType: h264MimeType,
            webCodecsApiAvailable: webCodecsApiAvailable,
            can1440p: can1440p,
            tier: tier,
            recommendedResolution: recommendedResolution,
            recommendedBitrateKbps: recommendedBitrateKbps,
            recommendedSharpen: recommendedSharpen,
            recommendedInputMode: recommendedInputMode
        };
    }

    function selectWebCodecsH264Candidates(width, height) {
        const maxDim = Math.max(Number(width) || 0, Number(height) || 0);
        if (maxDim > 1920) {
            return ['avc1.640033', 'avc1.4d4033', 'avc1.640032'];
        }
        return ['avc1.64002a', 'avc1.4d402a', 'avc1.42e02a'];
    }

    async function probeWebCodecsSupport(options) {
        const opts = options && typeof options === 'object' ? options : {};
        if (
            typeof VideoEncoder !== 'function'
            || typeof VideoFrame !== 'function'
            || typeof VideoEncoder.isConfigSupported !== 'function'
        ) {
            return { supported: false, codec: '', hardwareAcceleration: '', config: null };
        }
        const width = Math.max(480, Math.min(2560, Number(opts.width || 1080)));
        const height = Math.max(360, Math.min(2560, Number(opts.height || 1920)));
        const framerate = Math.max(15, Math.min(60, Number(opts.fps || 30)));
        const bitrate = Math.max(1000000, Number(opts.bitrate || (Math.max(width, height) >= 2200 ? 11000000 : (Math.max(width, height) >= 1600 ? 6500000 : 5000000))));
        const codecs = selectWebCodecsH264Candidates(width, height);
        const hwModes = ['prefer-hardware', 'no-preference'];

        for (let h = 0; h < hwModes.length; h++) {
            const hwMode = hwModes[h];
            for (let i = 0; i < codecs.length; i++) {
                const codec = codecs[i];
                const cfg = {
                    codec: codec,
                    width: width,
                    height: height,
                    bitrate: bitrate,
                    framerate: framerate,
                    bitrateMode: 'constant',
                    latencyMode: 'realtime',
                    hardwareAcceleration: hwMode,
                    avc: { format: 'annexb' }
                };
                try {
                    const res = await VideoEncoder.isConfigSupported(cfg);
                    if (res && res.supported) {
                        return { supported: true, codec: codec, hardwareAcceleration: hwMode, config: res.config || cfg };
                    }
                } catch (e) {}
            }
        }
        return { supported: false, codec: '', hardwareAcceleration: '', config: null };
    }

    function createSharpener(initialStrength) {
        let strength = Math.max(0.0, Math.min(0.8, Number(initialStrength !== undefined ? initialStrength : 0.35)));
        let glCanvas = null;
        let gl = null;
        let program = null;
        let texture = null;
        let posBuf = null;
        let uTexSizeLoc = null;
        let uStrengthLoc = null;
        let contextLost = false;
        let initialized = false;

        function init() {
            if (initialized || contextLost) return Boolean(gl && program);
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

                const vsSrc = [
                    'attribute vec2 aPos;',
                    'varying vec2 vUv;',
                    'void main() {',
                    '  vUv = aPos * 0.5 + 0.5;',
                    '  gl_Position = vec4(aPos, 0.0, 1.0);',
                    '}'
                ].join('\n');

                // 5-tap Contrast Adaptive Sharpening (FidelityFX CAS) for crisp text/edges without noise or haloing
                const fsSrc = [
                    'precision mediump float;',
                    'varying vec2 vUv;',
                    'uniform sampler2D uTex;',
                    'uniform vec2 uTexel;',
                    'uniform float uStrength;',
                    'void main() {',
                    '  vec3 a = texture2D(uTex, vUv + vec2(0.0, -uTexel.y)).rgb;',
                    '  vec3 b = texture2D(uTex, vUv + vec2(-uTexel.x, 0.0)).rgb;',
                    '  vec3 c = texture2D(uTex, vUv + vec2( uTexel.x, 0.0)).rgb;',
                    '  vec3 d = texture2D(uTex, vUv + vec2(0.0,  uTexel.y)).rgb;',
                    '  vec3 e = texture2D(uTex, vUv).rgb;',
                    '  vec3 lumaW = vec3(0.299, 0.587, 0.114);',
                    '  float la = dot(a, lumaW);',
                    '  float lb = dot(b, lumaW);',
                    '  float lc = dot(c, lumaW);',
                    '  float ld = dot(d, lumaW);',
                    '  float le = dot(e, lumaW);',
                    '  float mn = min(min(min(la, lb), min(lc, ld)), le);',
                    '  float mx = max(max(max(la, lb), max(lc, ld)), le);',
                    '  float amp = sqrt(clamp(min(mn, 2.0 - mx) / max(mx, 0.001), 0.0, 1.0));',
                    '  float peak = -1.0 / mix(8.0, 5.0, clamp(uStrength, 0.0, 1.0));',
                    '  float w = amp * peak;',
                    '  vec3 casBase = clamp((e + (a + b + c + d) * w) / max(0.001, 1.0 + 4.0 * w), 0.0, 1.0);',
                    '  vec3 casDelta = clamp(casBase - e, -0.18, 0.18);',
                    '  gl_FragColor = vec4(clamp(e + casDelta, 0.0, 1.0), 1.0);',
                    '}'
                ].join('\n');

                const compile = (type, src) => {
                    const sh = gl.createShader(type);
                    gl.shaderSource(sh, src);
                    gl.compileShader(sh);
                    if (!gl.getShaderParameter(sh, gl.COMPILE_STATUS)) {
                        gl.deleteShader(sh);
                        return null;
                    }
                    return sh;
                };

                const vs = compile(gl.VERTEX_SHADER, vsSrc);
                const fs = compile(gl.FRAGMENT_SHADER, fsSrc);
                if (!vs || !fs) return false;

                program = gl.createProgram();
                gl.attachShader(program, vs);
                gl.attachShader(program, fs);
                gl.linkProgram(program);
                if (!gl.getProgramParameter(program, gl.LINK_STATUS)) {
                    gl.deleteProgram(program);
                    program = null;
                    return false;
                }

                posBuf = gl.createBuffer();
                gl.bindBuffer(gl.ARRAY_BUFFER, posBuf);
                gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]), gl.STATIC_DRAW);

                const aPosLoc = gl.getAttribLocation(program, 'aPos');
                gl.enableVertexAttribArray(aPosLoc);
                gl.vertexAttribPointer(aPosLoc, 2, gl.FLOAT, false, 0, 0);

                texture = gl.createTexture();
                gl.bindTexture(gl.TEXTURE_2D, texture);
                gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
                gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
                gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
                gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
                gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, true);

                gl.useProgram(program);
                uTexSizeLoc = gl.getUniformLocation(program, 'uTexel');
                uStrengthLoc = gl.getUniformLocation(program, 'uStrength');
                return true;
            } catch (e) {
                contextLost = true;
                return false;
            }
        }

        function isAvailable() {
            if (contextLost) return false;
            if (!initialized) return init();
            return Boolean(gl && program);
        }

        function applyToCanvas(canvas2d, ctx2d) {
            if (strength <= 0.01 || !canvas2d || !ctx2d || !isAvailable()) return false;
            const w = canvas2d.width || 0;
            const h = canvas2d.height || 0;
            if (w <= 0 || h <= 0) return false;
            try {
                if (glCanvas.width !== w || glCanvas.height !== h) {
                    glCanvas.width = w;
                    glCanvas.height = h;
                    gl.viewport(0, 0, w, h);
                }
                gl.useProgram(program);
                gl.bindTexture(gl.TEXTURE_2D, texture);
                gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, canvas2d);
                gl.uniform2f(uTexSizeLoc, 1.0 / w, 1.0 / h);
                gl.uniform1f(uStrengthLoc, strength);
                gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
                ctx2d.drawImage(glCanvas, 0, 0, w, h);
                return true;
            } catch (e) {
                contextLost = true;
                return false;
            }
        }

        function setStrength(val) {
            strength = Math.max(0.0, Math.min(0.8, Number(val) || 0));
        }

        function dispose() {
            if (gl) {
                try {
                    if (texture) gl.deleteTexture(texture);
                    if (posBuf) gl.deleteBuffer(posBuf);
                    if (program) gl.deleteProgram(program);
                    const loseExt = gl.getExtension('WEBGL_lose_context');
                    if (loseExt && typeof loseExt.loseContext === 'function') loseExt.loseContext();
                } catch (e) {}
            }
            gl = null;
            program = null;
            texture = null;
            posBuf = null;
            glCanvas = null;
            contextLost = true;
        }

        return {
            isAvailable: isAvailable,
            applyToCanvas: applyToCanvas,
            setStrength: setStrength,
            dispose: dispose
        };
    }

    function createBrowserH264Publisher(options) {
        const opts = options && typeof options === 'object' ? options : {};
        const canvas = opts.canvas;
        const mimeType = opts.mimeType || '';
        const videoBitsPerSecond = Math.max(1000000, Number(opts.videoBitsPerSecond || 4500000));
        const fps = Math.max(15, Math.min(60, Number(opts.fps || 30)));
        const streamId = String(opts.streamId || ('h264_' + Date.now()));
        const chunkEndpoint = String(opts.chunkEndpoint || '/api/rtmp/h264-chunk');
        const getHeaders = typeof opts.getHeaders === 'function' ? opts.getHeaders : () => ({});
        const onDegradeNeeded = typeof opts.onDegradeNeeded === 'function' ? opts.onDegradeNeeded : null;
        const onFallbackNeeded = typeof opts.onFallbackNeeded === 'function' ? opts.onFallbackNeeded : null;
        const onStats = typeof opts.onStats === 'function' ? opts.onStats : null;

        let recorder = null;
        let captureStream = null;
        let running = false;
        let stopped = false;
        let seq = 0;
        let chunksSent = 0;
        let bytesSent = 0;
        let lastChunkEmittedAt = 0;
        let uploadInFlight = false;
        let uploadQueue = [];
        let healthTimer = null;
        let lagSustainedSec = 0;
        let degradeTriggered = false;
        let fallbackTriggered = false;
        let drawFrameCountWindow = 0;
        let lastDrawFpsCheckAt = 0;
        let observedDrawFps = 0;
        let activeAbortCtrl = null;

        function triggerFallback(reason) {
            if (fallbackTriggered) return;
            fallbackTriggered = true;
            stop();
            if (onFallbackNeeded) {
                try { onFallbackNeeded(reason); } catch (e) {}
            }
        }

        async function pumpUploadQueue() {
            if (uploadInFlight || stopped || uploadQueue.length === 0) return;
            uploadInFlight = true;
            while (uploadQueue.length > 0 && !stopped) {
                const item = uploadQueue.shift();
                const ctrl = (typeof AbortController !== 'undefined') ? new AbortController() : null;
                activeAbortCtrl = ctrl;
                const tId = ctrl ? setTimeout(() => { try { ctrl.abort(); } catch (e) {} }, 4000) : null;
                try {
                    const hdrs = Object.assign({}, getHeaders() || {}, { 'Content-Type': 'application/octet-stream' });
                    const url = `${chunkEndpoint}?stream_id=${encodeURIComponent(streamId)}&seq=${item.seq}`;
                    const res = await fetch(url, {
                        method: 'POST',
                        credentials: 'same-origin',
                        headers: hdrs,
                        body: item.blob,
                        signal: ctrl ? ctrl.signal : undefined
                    });
                    if (tId) clearTimeout(tId);
                    if (stopped) break;
                    if (!res.ok) {
                        if (res.status >= 400 && item.seq === 0) {
                            triggerFallback('chunk_http_' + res.status);
                            break;
                        }
                    } else {
                        chunksSent += 1;
                        bytesSent += (item.blob && item.blob.size) ? item.blob.size : 0;
                        const ct = String(res.headers.get('content-type') || '').toLowerCase();
                        if (ct.includes('application/json')) {
                            const j = await res.json().catch(() => null);
                            if (j && j.fallback_required) {
                                triggerFallback(j.reason || 'server_requested_fallback');
                                break;
                            }
                        }
                    }
                } catch (err) {
                    if (tId) clearTimeout(tId);
                    if (!stopped && err && err.name === 'AbortError') {
                        triggerFallback('chunk_upload_timeout');
                        break;
                    }
                } finally {
                    if (activeAbortCtrl === ctrl) activeAbortCtrl = null;
                }
            }
            uploadInFlight = false;
        }

        function start() {
            if (running || stopped) return false;
            if (!canvas || typeof canvas.captureStream !== 'function' || typeof MediaRecorder === 'undefined' || !mimeType) {
                return false;
            }
            try {
                captureStream = canvas.captureStream(fps);
                // Video only: audio stays on the server's lossless 48kHz PCM + DSP loopback socket
                const videoOnlyStream = new MediaStream(captureStream.getVideoTracks());
                recorder = new MediaRecorder(videoOnlyStream, {
                    mimeType: mimeType,
                    videoBitsPerSecond: videoBitsPerSecond
                });

                recorder.ondataavailable = (ev) => {
                    if (stopped) return;
                    if (ev && ev.data && ev.data.size > 0) {
                        lastChunkEmittedAt = Date.now();
                        uploadQueue.push({ seq: seq++, blob: ev.data });
                        // Protect memory on severe uplink stalls: trigger fallback instead of dropping seq=0 header
                        if (uploadQueue.length > 40) {
                            triggerFallback('upload_queue_overflow');
                            return;
                        }
                        pumpUploadQueue();
                    }
                };

                recorder.onerror = () => {
                    if (!stopped) triggerFallback('mediarecorder_error');
                };

                lastChunkEmittedAt = Date.now();
                lastDrawFpsCheckAt = Date.now();
                drawFrameCountWindow = 0;
                running = true;
                recorder.start(200);

                healthTimer = setInterval(() => {
                    if (stopped || !running) return;
                    const now = Date.now();
                    const dtSec = Math.max(0.25, (now - lastDrawFpsCheckAt) / 1000);
                    observedDrawFps = drawFrameCountWindow / dtSec;
                    drawFrameCountWindow = 0;
                    lastDrawFpsCheckAt = now;

                    const stalledMs = now - lastChunkEmittedAt;
                    if (stalledMs > 4000) {
                        triggerFallback('encoder_stall');
                        return;
                    }

                    const isLagging = uploadQueue.length >= 6 || (observedDrawFps > 0 && observedDrawFps < 20);
                    if (isLagging) {
                        lagSustainedSec += 1;
                    } else {
                        lagSustainedSec = Math.max(0, lagSustainedSec - 1);
                    }

                    if (onStats) {
                        try { onStats(getStats()); } catch (e) {}
                    }

                    if (lagSustainedSec >= 5 && !degradeTriggered) {
                        degradeTriggered = true;
                        lagSustainedSec = 0;
                        if (onDegradeNeeded) {
                            try { onDegradeNeeded('sustained_lag'); } catch (e) {}
                        }
                    }
                }, 1000);

                return true;
            } catch (e) {
                stop();
                return false;
            }
        }

        function stop() {
            stopped = true;
            running = false;
            if (healthTimer) {
                clearInterval(healthTimer);
                healthTimer = null;
            }
            if (activeAbortCtrl) {
                try { activeAbortCtrl.abort(); } catch (e) {}
                activeAbortCtrl = null;
            }
            if (recorder && recorder.state !== 'inactive') {
                try { recorder.stop(); } catch (e) {}
            }
            recorder = null;
            if (captureStream) {
                try {
                    captureStream.getTracks().forEach((t) => { try { t.stop(); } catch (e) {} });
                } catch (e) {}
                captureStream = null;
            }
            uploadQueue = [];
        }

        function recordCompositeFrame() {
            drawFrameCountWindow += 1;
        }

        function isRunning() {
            return running && !stopped;
        }

        function getStats() {
            return {
                streamId: streamId,
                running: running && !stopped,
                mimeType: mimeType,
                videoBitsPerSecond: videoBitsPerSecond,
                chunksSent: chunksSent,
                bytesSent: bytesSent,
                pendingQueue: uploadQueue.length,
                observedDrawFps: Number(observedDrawFps.toFixed(1)),
                lagSustainedSec: lagSustainedSec
            };
        }

        return {
            start: start,
            stop: stop,
            recordCompositeFrame: recordCompositeFrame,
            notifyFrameDrawn: recordCompositeFrame,
            isRunning: isRunning,
            getStats: getStats,
            getMode: () => 'mediarecorder_matroska'
        };
    }

    function createWebCodecsH264Publisher(options) {
        const opts = options && typeof options === 'object' ? options : {};
        const canvas = opts.canvas;
        const codec = String(opts.codec || 'avc1.64002a');
        const hardwareAcceleration = String(opts.hardwareAcceleration || 'prefer-hardware');
        const videoBitsPerSecond = Math.max(1000000, Number(opts.videoBitsPerSecond || 6500000));
        const fps = Math.max(15, Math.min(60, Number(opts.fps || 30)));
        const width = Math.max(480, Math.min(2560, Number(opts.width || (canvas && canvas.width) || 1080)));
        const height = Math.max(360, Math.min(2560, Number(opts.height || (canvas && canvas.height) || 1920)));
        const streamId = String(opts.streamId || ('wc_' + Date.now()));
        const chunkEndpoint = String(opts.chunkEndpoint || '/api/rtmp/h264-chunk');
        const getHeaders = typeof opts.getHeaders === 'function' ? opts.getHeaders : () => ({});
        const onDegradeNeeded = typeof opts.onDegradeNeeded === 'function' ? opts.onDegradeNeeded : null;
        const onFallbackNeeded = typeof opts.onFallbackNeeded === 'function' ? opts.onFallbackNeeded : null;
        const onStats = typeof opts.onStats === 'function' ? opts.onStats : null;

        const frameDurationUs = Math.round(1000000 / fps);
        const minFrameIntervalMs = 1000 / fps;
        const keyframeEveryFrames = fps * 2;

        let encoder = null;
        let running = false;
        let stopped = false;
        let frameIndex = 0;
        let lastEncodedAtMs = 0;
        let seq = 0;
        let pendingBytes = [];
        let pendingByteLen = 0;
        let flushTimer = null;
        let healthTimer = null;
        let uploadInFlight = false;
        let uploadQueue = [];
        let chunksSent = 0;
        let bytesSent = 0;
        let lastChunkEmittedAt = 0;
        let lagSustainedSec = 0;
        let degradeTriggered = false;
        let fallbackTriggered = false;
        let drawFrameCountWindow = 0;
        let lastDrawFpsCheckAt = 0;
        let observedDrawFps = 0;
        let activeAbortCtrl = null;

        function triggerFallback(reason) {
            if (fallbackTriggered) return;
            fallbackTriggered = true;
            stop();
            if (onFallbackNeeded) {
                try { onFallbackNeeded(reason); } catch (e) {}
            }
        }

        function flushPendingChunks(force) {
            if (stopped || pendingByteLen === 0) return;
            if (!force && seq > 0 && pendingByteLen < 49152) return;
            const blob = new Blob(pendingBytes, { type: 'application/octet-stream' });
            pendingBytes = [];
            pendingByteLen = 0;
            uploadQueue.push({ seq: seq++, blob: blob });
            if (uploadQueue.length > 48) {
                triggerFallback('webcodecs_upload_queue_overflow');
                return;
            }
            pumpUploadQueue();
        }

        async function pumpUploadQueue() {
            if (uploadInFlight || stopped || uploadQueue.length === 0) return;
            uploadInFlight = true;
            while (uploadQueue.length > 0 && !stopped) {
                const item = uploadQueue.shift();
                const ctrl = (typeof AbortController !== 'undefined') ? new AbortController() : null;
                activeAbortCtrl = ctrl;
                const tId = ctrl ? setTimeout(() => { try { ctrl.abort(); } catch (e) {} }, 4000) : null;
                try {
                    const hdrs = Object.assign({}, getHeaders() || {}, { 'Content-Type': 'application/octet-stream' });
                    const url = `${chunkEndpoint}?stream_id=${encodeURIComponent(streamId)}&seq=${item.seq}&fmt=annexb`;
                    const res = await fetch(url, {
                        method: 'POST',
                        credentials: 'same-origin',
                        headers: hdrs,
                        body: item.blob,
                        signal: ctrl ? ctrl.signal : undefined
                    });
                    if (tId) clearTimeout(tId);
                    if (stopped) break;
                    if (!res.ok) {
                        if (res.status >= 400 && item.seq === 0) {
                            triggerFallback('webcodecs_chunk_http_' + res.status);
                            break;
                        }
                    } else {
                        chunksSent += 1;
                        bytesSent += (item.blob && item.blob.size) ? item.blob.size : 0;
                        const ct = String(res.headers.get('content-type') || '').toLowerCase();
                        if (ct.includes('application/json')) {
                            const j = await res.json().catch(() => null);
                            if (j && j.fallback_required) {
                                triggerFallback(j.reason || 'server_requested_fallback');
                                break;
                            }
                        }
                    }
                } catch (err) {
                    if (tId) clearTimeout(tId);
                    if (!stopped && err && err.name === 'AbortError') {
                        triggerFallback('webcodecs_upload_timeout');
                        break;
                    }
                } finally {
                    if (activeAbortCtrl === ctrl) activeAbortCtrl = null;
                }
            }
            uploadInFlight = false;
        }

        function start() {
            if (running || stopped) return false;
            if (!canvas || typeof VideoEncoder !== 'function' || typeof VideoFrame !== 'function') {
                return false;
            }
            try {
                encoder = new VideoEncoder({
                    output: (chunk) => {
                        if (stopped || !chunk || !chunk.byteLength) return;
                        const buf = new Uint8Array(chunk.byteLength);
                        chunk.copyTo(buf);
                        pendingBytes.push(buf);
                        pendingByteLen += buf.byteLength;
                        lastChunkEmittedAt = Date.now();
                        if (seq === 0 && chunk.type === 'key') {
                            flushPendingChunks(true);
                        } else if (pendingByteLen >= 49152) {
                            flushPendingChunks(true);
                        }
                    },
                    error: () => {
                        if (!stopped) triggerFallback('webcodecs_encoder_error');
                    }
                });

                encoder.configure({
                    codec: codec,
                    width: width,
                    height: height,
                    bitrate: videoBitsPerSecond,
                    framerate: fps,
                    bitrateMode: 'constant',
                    latencyMode: 'realtime',
                    hardwareAcceleration: hardwareAcceleration,
                    avc: { format: 'annexb' }
                });

                lastChunkEmittedAt = Date.now();
                lastDrawFpsCheckAt = Date.now();
                drawFrameCountWindow = 0;
                running = true;

                flushTimer = setInterval(() => {
                    if (!stopped && running) flushPendingChunks(true);
                }, 60);

                healthTimer = setInterval(() => {
                    if (stopped || !running) return;
                    const now = Date.now();
                    const dtSec = Math.max(0.25, (now - lastDrawFpsCheckAt) / 1000);
                    observedDrawFps = drawFrameCountWindow / dtSec;
                    drawFrameCountWindow = 0;
                    lastDrawFpsCheckAt = now;

                    if ((now - lastChunkEmittedAt) > 4000) {
                        triggerFallback('webcodecs_stall');
                        return;
                    }

                    const encQ = (encoder && typeof encoder.encodeQueueSize === 'number') ? encoder.encodeQueueSize : 0;
                    const isLagging = uploadQueue.length >= 6 || encQ >= 8 || (observedDrawFps > 0 && observedDrawFps < 20);
                    if (isLagging) {
                        lagSustainedSec += 1;
                    } else {
                        lagSustainedSec = Math.max(0, lagSustainedSec - 1);
                    }

                    if (onStats) {
                        try { onStats(getStats()); } catch (e) {}
                    }

                    if (lagSustainedSec >= 5 && !degradeTriggered) {
                        degradeTriggered = true;
                        lagSustainedSec = 0;
                        if (onDegradeNeeded) {
                            try { onDegradeNeeded('sustained_lag'); } catch (e) {}
                        }
                    }
                }, 1000);

                return true;
            } catch (e) {
                stop();
                return false;
            }
        }

        function notifyFrameDrawn() {
            if (!running || stopped || !encoder || encoder.state !== 'configured') return;
            const nowMs = (typeof performance !== 'undefined' && performance.now) ? performance.now() : Date.now();
            if (lastEncodedAtMs > 0 && (nowMs - lastEncodedAtMs) < (minFrameIntervalMs * 0.85)) {
                return;
            }
            if (typeof encoder.encodeQueueSize === 'number' && encoder.encodeQueueSize > 10) {
                return;
            }
            lastEncodedAtMs = nowMs;
            drawFrameCountWindow += 1;

            let frame = null;
            try {
                frame = new VideoFrame(canvas, {
                    timestamp: frameIndex * frameDurationUs,
                    duration: frameDurationUs
                });
                const isKey = (frameIndex % keyframeEveryFrames) === 0;
                encoder.encode(frame, { keyFrame: isKey });
                frameIndex += 1;
            } catch (e) {
                if (!stopped) triggerFallback('webcodecs_encode_exception');
            } finally {
                if (frame) {
                    try { frame.close(); } catch (e) {}
                }
            }
        }

        function stop() {
            stopped = true;
            running = false;
            if (flushTimer) {
                clearInterval(flushTimer);
                flushTimer = null;
            }
            if (healthTimer) {
                clearInterval(healthTimer);
                healthTimer = null;
            }
            if (activeAbortCtrl) {
                try { activeAbortCtrl.abort(); } catch (e) {}
                activeAbortCtrl = null;
            }
            if (encoder) {
                try {
                    if (encoder.state !== 'closed') encoder.close();
                } catch (e) {}
                encoder = null;
            }
            pendingBytes = [];
            pendingByteLen = 0;
            uploadQueue = [];
        }

        function isRunning() {
            return running && !stopped;
        }

        function getStats() {
            return {
                mode: 'webcodecs_cbr',
                streamId: streamId,
                running: running && !stopped,
                codec: codec,
                width: width,
                height: height,
                videoBitsPerSecond: videoBitsPerSecond,
                chunksSent: chunksSent,
                bytesSent: bytesSent,
                pendingQueue: uploadQueue.length,
                encodeQueueSize: (encoder && typeof encoder.encodeQueueSize === 'number') ? encoder.encodeQueueSize : 0,
                observedDrawFps: Number(observedDrawFps.toFixed(1)),
                lagSustainedSec: lagSustainedSec
            };
        }

        return {
            start: start,
            stop: stop,
            recordCompositeFrame: notifyFrameDrawn,
            notifyFrameDrawn: notifyFrameDrawn,
            isRunning: isRunning,
            getStats: getStats,
            getMode: () => 'webcodecs_cbr'
        };
    }

    global.StudioAdaptiveEncoder = {
        H264_MIME_CANDIDATES: H264_MIME_CANDIDATES.slice(),
        detectHardwareProfile: detectHardwareProfile,
        selectWebCodecsH264Candidates: selectWebCodecsH264Candidates,
        probeWebCodecsSupport: probeWebCodecsSupport,
        createSharpener: createSharpener,
        createBrowserH264Publisher: createBrowserH264Publisher,
        createWebCodecsH264Publisher: createWebCodecsH264Publisher
    };
})(typeof window !== 'undefined' ? window : globalThis);
