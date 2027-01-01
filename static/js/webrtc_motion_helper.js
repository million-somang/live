/**
 * Live Bridge WebRTC Motion, Smooth 25-30FPS & Anti-Afterimage Helper
 * - contentHint = 'motion' for camera video tracks
 * - VP8 / H.264 codec selector on RTCPeerConnection video transceivers (default VP8 option avoids MediaTek H.264 overshoot)
 * - SDP H.264/VP8 adaptive min/start/max bitrate (0.3~3.5Mbps HD / 0.4~4.5Mbps highRes)
 * - Dynamic WebRTC sender bitrate / 30fps / maintain-resolution degradationPreference (no invalid minBitrate in setParameters)
 * - Non-destructive anti-blur (preserves native AE & zero-copy hardware Camera2 stream)
 * - UDP-only TURN relay candidate detection helper (avoids TURN-over-TCP fast-finish lock)
 */
(function (global) {
    'use strict';

    const HELPER_VERSION = 'v12';
    let cachedMobileHwInfo = null;

    function detectMobileHardwareInfo() {
        if (cachedMobileHwInfo) return cachedMobileHwInfo;
        let deviceOs = 'desktop';
        let ua = '';
        let cores = 0;
        let mem = 0;
        try {
            if (typeof navigator !== 'undefined') {
                ua = String(navigator.userAgent || '');
                if (/iPhone|iPad|iPod/i.test(ua)) deviceOs = 'ios';
                else if (/Android/i.test(ua)) deviceOs = 'android';
                cores = Number(navigator.hardwareConcurrency || 0) || 0;
                mem = Number(navigator.deviceMemory || 0) || 0;
            }
        } catch (e) {}

        let gpuRenderer = '';
        try {
            if (typeof document !== 'undefined' && typeof document.createElement === 'function') {
                const c = document.createElement('canvas');
                c.width = 2;
                c.height = 2;
                const gl = c.getContext('webgl2', { failIfMajorPerformanceCaveat: false })
                    || c.getContext('webgl', { failIfMajorPerformanceCaveat: false });
                if (gl) {
                    const dbg = gl.getExtension('WEBGL_debug_renderer_info');
                    gpuRenderer = dbg
                        ? String(gl.getParameter(dbg.UNMASKED_RENDERER_WEBGL) || '')
                        : String(gl.getParameter(gl.RENDERER) || '');
                    const loseExt = gl.getExtension('WEBGL_lose_context');
                    if (loseExt && typeof loseExt.loseContext === 'function') {
                        try { loseExt.loseContext(); } catch (e2) {}
                    }
                }
            }
        } catch (e) {}

        const gpuLow = gpuRenderer.toLowerCase();
        let tier = 'desktop_standard';
        if (deviceOs === 'ios' || gpuLow.indexOf('apple') !== -1) {
            tier = 'ios_high';
        } else if (deviceOs === 'android') {
            if (gpuLow.indexOf('powervr') !== -1 || (cores > 0 && cores <= 4) || (mem > 0 && mem <= 4)) {
                tier = 'android_low';
            } else if (gpuLow.indexOf('adreno') !== -1 && (cores === 0 || cores >= 6)) {
                tier = 'snapdragon_high';
            } else {
                tier = 'android_mid';
            }
        }

        cachedMobileHwInfo = {
            device_os: deviceOs,
            device_cores: Math.max(0, Math.round(cores)),
            device_memory: mem > 0 ? Math.round(mem * 10) / 10 : 0,
            gpu_renderer: gpuRenderer.slice(0, 96),
            device_tier: tier
        };
        return cachedMobileHwInfo;
    }

    function applyLowLatencyReceiverHints(receiver) {
        if (!receiver || typeof receiver !== 'object') {
            return { applied: false, playoutDelayHint: null, jitterBufferTarget: null };
        }
        let playoutSet = false;
        let jitterSet = false;
        if ('playoutDelayHint' in receiver) {
            try {
                receiver.playoutDelayHint = 0;
                playoutSet = true;
            } catch (e) {}
        }
        if ('jitterBufferTarget' in receiver) {
            try {
                receiver.jitterBufferTarget = 0;
                jitterSet = true;
            } catch (e) {}
        }
        return {
            applied: Boolean(playoutSet || jitterSet),
            playoutDelayHint: playoutSet ? 0 : null,
            jitterBufferTarget: jitterSet ? 0 : null
        };
    }

    function profileToScaleDownBy(profile) {
        const p = String(profile || 'hd720').trim().toLowerCase();
        if (p === 'fps30_540p') return 1.333;
        if (p === 'fps30_480p' || p === 'ultra_low_latency') return 1.5;
        return 1.0;
    }

    function getVideoProfileConfig(profile, highRes, antiBlurEnabled) {
        const p = String(profile || 'hd720').trim().toLowerCase();
        const enabled = !!antiBlurEnabled;
        if (p === 'ultra_low_latency') {
            return {
                scaleDownBy: 1.5,
                maxBitrate: 1200000,
                maxFramerate: 30,
                degradationPreference: 'maintain-framerate',
                priority: 'high',
                networkPriority: 'high',
                captureLongSide: 854
            };
        }
        if (p === 'fps30_480p') {
            return {
                scaleDownBy: 1.5,
                maxBitrate: 1350000,
                maxFramerate: 30,
                degradationPreference: 'maintain-framerate',
                priority: 'high',
                networkPriority: 'high',
                captureLongSide: 0
            };
        }
        if (p === 'fps30_540p') {
            return {
                scaleDownBy: 1.333,
                maxBitrate: 1650000,
                maxFramerate: 30,
                degradationPreference: 'maintain-framerate',
                priority: 'high',
                networkPriority: 'high',
                captureLongSide: 0
            };
        }
        return {
            scaleDownBy: 1.0,
            maxBitrate: highRes
                ? (enabled ? 4500000 : 3800000)
                : (enabled ? 3500000 : 2800000),
            maxFramerate: 30,
            degradationPreference: 'maintain-resolution',
            priority: 'high',
            networkPriority: 'high',
            captureLongSide: 0
        };
    }

    async function applyVideoProfileCaptureConstraints(track, videoProfile) {
        if (!track || typeof track.applyConstraints !== 'function') return false;
        const p = String(videoProfile || 'hd720').trim().toLowerCase();
        let st = {};
        try {
            if (typeof track.getSettings === 'function') st = track.getSettings() || {};
        } catch (e) {}
        const curW = Number(st.width || 0);
        const curH = Number(st.height || 0);
        const isLandscape = (curW > 0 && curH > 0) ? (curW > curH) : false;
        const targetConstraints = (p === 'ultra_low_latency')
            ? (isLandscape
                ? { width: { ideal: 854 }, height: { ideal: 480 }, frameRate: { ideal: 30, max: 30 } }
                : { width: { ideal: 480 }, height: { ideal: 854 }, frameRate: { ideal: 30, max: 30 } })
            : (isLandscape
                ? { width: { ideal: 1280 }, height: { ideal: 720 }, frameRate: { ideal: 30, max: 30 } }
                : { width: { ideal: 720 }, height: { ideal: 1280 }, frameRate: { ideal: 30, max: 30 } });
        try {
            await track.applyConstraints(targetConstraints);
            return true;
        } catch (e) {
            return false;
        }
    }

    async function collectOutboundTelemetry(peersIterable, rawStream, prevState, meta) {
        const prev = (prevState && typeof prevState === 'object') ? prevState : {};
        const info = (meta && typeof meta === 'object') ? meta : {};
        const hwInfo = detectMobileHardwareInfo();
        const out = {
            client_page: String(info.client_page || ''),
            helper_version: HELPER_VERSION,
            device_os: hwInfo.device_os,
            device_cores: hwInfo.device_cores,
            device_memory: hwInfo.device_memory,
            gpu_renderer: hwInfo.gpu_renderer,
            device_tier: hwInfo.device_tier,
            capture_width: 0,
            capture_height: 0,
            capture_fps: null,
            facing_mode: '',
            send_width: 0,
            send_height: 0,
            send_fps: null,
            send_kbps: null,
            target_max_kbps: null,
            codec: '',
            encoder_impl: '',
            quality_limitation_reason: '',
            retransmitted_packets: 0,
            frames_encoded: 0,
            transport: '',
            rtt_ms: null,
            encode_time_ms: null,
            packet_send_delay_ms: null,
            audio_upload_active: (typeof info.audio_upload_active === 'boolean') ? info.audio_upload_active : null,
            anti_blur_enabled: !!info.anti_blur_enabled,
            webrtc_peers: Number(info.webrtc_peers || 0) || 0,
            http_upload_fps: (typeof info.http_upload_fps === 'number' && Number.isFinite(info.http_upload_fps)) ? Math.round(info.http_upload_fps * 10) / 10 : null,
            http_upload_kbps: (typeof info.http_upload_kbps === 'number' && Number.isFinite(info.http_upload_kbps)) ? Math.round(info.http_upload_kbps * 10) / 10 : null
        };

        try {
            const rawTrack = rawStream && typeof rawStream.getVideoTracks === 'function' ? rawStream.getVideoTracks()[0] : null;
            if (rawTrack && typeof rawTrack.getSettings === 'function') {
                const st = rawTrack.getSettings() || {};
                out.capture_width = Math.max(0, Math.round(Number(st.width || 0)));
                out.capture_height = Math.max(0, Math.round(Number(st.height || 0)));
                if (typeof st.frameRate === 'number' && Number.isFinite(st.frameRate) && st.frameRate > 0) {
                    out.capture_fps = Math.round(st.frameRate * 10) / 10;
                }
                if (st.facingMode) out.facing_mode = String(st.facingMode);
            }
        } catch (e) {}

        let activePc = null;
        if (peersIterable) {
            try {
                for (const pc of peersIterable) {
                    if (!pc || typeof pc.getStats !== 'function') continue;
                    const cs = pc.connectionState || '';
                    const ics = pc.iceConnectionState || '';
                    if (cs === 'connected' || ics === 'connected' || ics === 'completed') {
                        activePc = pc;
                        break;
                    }
                    if (!activePc && cs !== 'closed' && cs !== 'failed') {
                        activePc = pc;
                    }
                }
            } catch (e) {}
        }

        if (!activePc) {
            prev.pcRef = null;
            prev.bytesSent = 0;
            prev.framesEncoded = 0;
            prev.totalEncodeTime = 0;
            prev.totalPacketSendDelay = 0;
            prev.packetsSent = 0;
            prev.ts = 0;
            if (out.http_upload_fps && out.http_upload_fps > 0) out.transport = 'HTTP';
            return out;
        }

        try {
            const stats = await activePc.getStats();
            if (!stats) return out;
            let bytesSent = 0;
            let framesEncoded = 0;
            let totalEncodeTime = 0;
            let totalPacketSendDelay = 0;
            let packetsSent = 0;
            let fpsVal = null;
            let codecId = '';
            let selectedPairId = '';
            let activePair = null;
            let foundOutbound = false;

            stats.forEach((rep) => {
                if (!rep) return;
                if (rep.type === 'transport' && rep.selectedCandidatePairId) {
                    selectedPairId = rep.selectedCandidatePairId;
                } else if (rep.type === 'candidate-pair' && (rep.nominated || rep.state === 'succeeded')) {
                    if (!activePair || rep.nominated) activePair = rep;
                }
                if (rep.type !== 'outbound-rtp') return;
                const kind = rep.kind || rep.mediaType || '';
                if (kind !== 'video') return;
                foundOutbound = true;
                if (typeof rep.frameWidth === 'number' && rep.frameWidth > 0) out.send_width = Math.round(rep.frameWidth);
                if (typeof rep.frameHeight === 'number' && rep.frameHeight > 0) out.send_height = Math.round(rep.frameHeight);
                if (typeof rep.framesPerSecond === 'number' && Number.isFinite(rep.framesPerSecond) && rep.framesPerSecond >= 0) {
                    fpsVal = rep.framesPerSecond;
                }
                if (typeof rep.bytesSent === 'number' && Number.isFinite(rep.bytesSent)) bytesSent = rep.bytesSent;
                if (typeof rep.framesEncoded === 'number' && Number.isFinite(rep.framesEncoded)) framesEncoded = rep.framesEncoded;
                if (typeof rep.totalEncodeTime === 'number' && Number.isFinite(rep.totalEncodeTime)) totalEncodeTime = rep.totalEncodeTime;
                if (typeof rep.totalPacketSendDelay === 'number' && Number.isFinite(rep.totalPacketSendDelay)) totalPacketSendDelay = rep.totalPacketSendDelay;
                if (typeof rep.packetsSent === 'number' && Number.isFinite(rep.packetsSent)) packetsSent = rep.packetsSent;
                if (typeof rep.targetBitrate === 'number' && Number.isFinite(rep.targetBitrate) && rep.targetBitrate > 0) {
                    out.target_max_kbps = Math.round(rep.targetBitrate / 1000);
                }
                if (rep.qualityLimitationReason) out.quality_limitation_reason = String(rep.qualityLimitationReason);
                if (rep.encoderImplementation) out.encoder_impl = String(rep.encoderImplementation);
                if (typeof rep.retransmittedPacketsSent === 'number' && Number.isFinite(rep.retransmittedPacketsSent)) {
                    out.retransmitted_packets = Math.round(rep.retransmittedPacketsSent);
                }
                if (rep.codecId) codecId = rep.codecId;
            });

            if (foundOutbound) {
                const nowMs = Date.now();
                const samePc = prev.pcRef === activePc && Number(prev.ts || 0) > 0;
                const dtSec = samePc ? (nowMs - prev.ts) / 1000 : 0;
                if (samePc && dtSec > 0.1 && bytesSent >= Number(prev.bytesSent || 0)) {
                    out.send_kbps = Math.round(((bytesSent - Number(prev.bytesSent || 0)) * 8) / (dtSec * 1000) * 10) / 10;
                }
                if (fpsVal === null && samePc && dtSec > 0.1 && framesEncoded >= Number(prev.framesEncoded || 0)) {
                    fpsVal = (framesEncoded - Number(prev.framesEncoded || 0)) / dtSec;
                }
                if (samePc && framesEncoded > Number(prev.framesEncoded || 0) && totalEncodeTime >= Number(prev.totalEncodeTime || 0)) {
                    out.encode_time_ms = Math.round(((totalEncodeTime - Number(prev.totalEncodeTime || 0)) / (framesEncoded - Number(prev.framesEncoded || 0))) * 10000) / 10;
                }
                if (samePc && packetsSent > Number(prev.packetsSent || 0) && totalPacketSendDelay >= Number(prev.totalPacketSendDelay || 0)) {
                    out.packet_send_delay_ms = Math.round(((totalPacketSendDelay - Number(prev.totalPacketSendDelay || 0)) / (packetsSent - Number(prev.packetsSent || 0))) * 10000) / 10;
                }
                out.send_fps = fpsVal === null ? null : Math.round(Math.max(0, fpsVal) * 10) / 10;
                out.frames_encoded = Math.round(framesEncoded);
                prev.pcRef = activePc;
                prev.bytesSent = bytesSent;
                prev.framesEncoded = framesEncoded;
                prev.totalEncodeTime = totalEncodeTime;
                prev.totalPacketSendDelay = totalPacketSendDelay;
                prev.packetsSent = packetsSent;
                prev.ts = nowMs;

                if (codecId && typeof stats.get === 'function') {
                    const cRep = stats.get(codecId);
                    if (cRep && cRep.mimeType) {
                        out.codec = String(cRep.mimeType).replace(/^video\//i, '').toUpperCase();
                    }
                }
            }

            const pairRep = (selectedPairId && typeof stats.get === 'function' ? stats.get(selectedPairId) : null) || activePair;
            if (pairRep) {
                if (typeof pairRep.currentRoundTripTime === 'number' && Number.isFinite(pairRep.currentRoundTripTime) && pairRep.currentRoundTripTime >= 0) {
                    out.rtt_ms = Math.round(pairRep.currentRoundTripTime * 10000) / 10;
                }
                if (pairRep.localCandidateId && typeof stats.get === 'function') {
                    const lc = stats.get(pairRep.localCandidateId);
                    if (lc) {
                        if (lc.candidateType === 'relay') {
                            const rp = String(lc.relayProtocol || lc.protocol || 'udp').toUpperCase();
                            out.transport = rp === 'UDP' ? 'TURN-UDP' : 'TURN-TCP';
                        } else {
                            out.transport = 'P2P';
                        }
                    }
                }
            }
        } catch (e) {}
        return out;
    }

    function applyMotionHint(stream) {
        if (!stream || typeof stream.getVideoTracks !== 'function') return;
        try {
            const tracks = stream.getVideoTracks();
            for (let i = 0; i < tracks.length; i++) {
                const track = tracks[i];
                if (track && 'contentHint' in track) {
                    try {
                        track.contentHint = 'motion';
                    } catch (e) {}
                }
            }
        } catch (e) {}
    }

    function preferH264OnPeer(pc) {
        if (!pc || typeof pc.getTransceivers !== 'function') return false;
        // Answerer guard: never reorder codecs back to H.264/VP8 if the remote Offer excluded H.264 (e.g. Studio asked for VP9/VP8)
        if (pc.remoteDescription && pc.remoteDescription.type === 'offer' && typeof pc.remoteDescription.sdp === 'string') {
            if (!/^a=rtpmap:\d+\s+H264\/90000(?:\s|$)/im.test(pc.remoteDescription.sdp)) {
                return false;
            }
        }
        try {
            let caps = null;
            if (typeof RTCRtpSender !== 'undefined' && typeof RTCRtpSender.getCapabilities === 'function') {
                caps = RTCRtpSender.getCapabilities('video');
            }
            if ((!caps || !Array.isArray(caps.codecs) || caps.codecs.length === 0) &&
                typeof RTCRtpReceiver !== 'undefined' && typeof RTCRtpReceiver.getCapabilities === 'function') {
                caps = RTCRtpReceiver.getCapabilities('video');
            }
            if (!caps || !Array.isArray(caps.codecs) || caps.codecs.length === 0) return false;

            const h264Codecs = [];
            const otherCodecs = [];
            for (let i = 0; i < caps.codecs.length; i++) {
                const c = caps.codecs[i];
                const mime = (c && c.mimeType) ? String(c.mimeType).toLowerCase() : '';
                if (mime === 'video/h264') {
                    h264Codecs.push(c);
                } else {
                    otherCodecs.push(c);
                }
            }
            if (h264Codecs.length === 0) return false;
            const ordered = h264Codecs.concat(otherCodecs);

            const transceivers = pc.getTransceivers() || [];
            let applied = false;
            for (let i = 0; i < transceivers.length; i++) {
                const t = transceivers[i];
                if (!t || typeof t.setCodecPreferences !== 'function') continue;
                const senderKind = t.sender && t.sender.track ? t.sender.track.kind : '';
                const receiverKind = t.receiver && t.receiver.track ? t.receiver.track.kind : '';
                const isVideo = senderKind === 'video' || receiverKind === 'video' || (!senderKind && !receiverKind);
                if (!isVideo) continue;
                try {
                    t.setCodecPreferences(ordered);
                    applied = true;
                } catch (e) {}
            }
            return applied;
        } catch (e) {
            return false;
        }
    }

    function preferVideoCodecOnPeer(pc, preferredMode) {
        if (!pc || typeof pc.getTransceivers !== 'function') return false;
        const mode = String(preferredMode || 'vp8').trim().toLowerCase();
        if (mode === 'auto') return false;
        if (mode === 'h264') return preferH264OnPeer(pc);
        if (mode !== 'vp8' && mode !== 'vp9') return false;
        try {
            let caps = null;
            if (typeof RTCRtpSender !== 'undefined' && typeof RTCRtpSender.getCapabilities === 'function') {
                caps = RTCRtpSender.getCapabilities('video');
            }
            if ((!caps || !Array.isArray(caps.codecs) || caps.codecs.length === 0) &&
                typeof RTCRtpReceiver !== 'undefined' && typeof RTCRtpReceiver.getCapabilities === 'function') {
                caps = RTCRtpReceiver.getCapabilities('video');
            }
            if (!caps || !Array.isArray(caps.codecs) || caps.codecs.length === 0) return false;

            const vp9Codecs = [];
            const vp8Codecs = [];
            const otherNonH264 = [];
            for (let i = 0; i < caps.codecs.length; i++) {
                const c = caps.codecs[i];
                const mime = (c && c.mimeType) ? String(c.mimeType).toLowerCase() : '';
                if (mime === 'video/vp9') {
                    vp9Codecs.push(c);
                } else if (mime === 'video/vp8') {
                    vp8Codecs.push(c);
                } else if (mime !== 'video/h264') {
                    otherNonH264.push(c);
                }
            }
            let ordered = null;
            if (mode === 'vp9') {
                if (vp9Codecs.length === 0) return false;
                ordered = vp9Codecs.concat(vp8Codecs, otherNonH264);
            } else {
                if (vp8Codecs.length === 0) return false;
                ordered = vp8Codecs.concat(vp9Codecs, otherNonH264);
            }

            const transceivers = pc.getTransceivers() || [];
            let applied = false;
            for (let i = 0; i < transceivers.length; i++) {
                const t = transceivers[i];
                if (!t || typeof t.setCodecPreferences !== 'function') continue;
                const senderKind = t.sender && t.sender.track ? t.sender.track.kind : '';
                const receiverKind = t.receiver && t.receiver.track ? t.receiver.track.kind : '';
                const isVideo = senderKind === 'video' || receiverKind === 'video' || (!senderKind && !receiverKind);
                if (!isVideo) continue;
                try {
                    t.setCodecPreferences(ordered);
                    applied = true;
                } catch (e) {}
            }
            return applied;
        } catch (e) {
            return false;
        }
    }

    function isHighResTrack(track) {
        if (!track || typeof track.getSettings !== 'function') return false;
        try {
            const st = track.getSettings() || {};
            return Math.max(Number(st.width || 0), Number(st.height || 0)) >= 1600;
        } catch (e) {
            return false;
        }
    }

    function applyAntiBlurSenderParams(sender, antiBlurEnabled, options) {
        if (!sender || typeof sender.getParameters !== 'function' || typeof sender.setParameters !== 'function') {
            return Promise.resolve(false);
        }
        try {
            const enabled = !!antiBlurEnabled;
            const opts = options && typeof options === 'object' ? options : {};
            const highRes = (typeof opts.highRes === 'boolean') ? opts.highRes : isHighResTrack(sender.track);
            const profKey = String(opts.videoProfile || 'hd720').trim().toLowerCase();
            const cfg = getVideoProfileConfig(profKey, highRes, enabled);
            let scaleVal = (typeof opts.scaleDownBy === 'number' && Number.isFinite(opts.scaleDownBy) && opts.scaleDownBy >= 1)
                ? Math.min(4, Math.max(1, opts.scaleDownBy))
                : cfg.scaleDownBy;
            // Avoid double downscaling when camera track is already natively constrained for ultra_low_latency
            if (profKey === 'ultra_low_latency' && sender.track && typeof sender.track.getSettings === 'function') {
                try {
                    const st = sender.track.getSettings() || {};
                    const longSide = Math.max(Number(st.width || 0), Number(st.height || 0));
                    if (longSide > 0 && longSide <= 860) {
                        scaleVal = 1.0;
                    }
                } catch (e) {}
            }
            const params = sender.getParameters() || {};
            if (Array.isArray(params.encodings) && params.encodings.length > 0) {
                params.encodings[0].maxBitrate = cfg.maxBitrate;
                params.encodings[0].maxFramerate = cfg.maxFramerate;
                params.encodings[0].scaleResolutionDownBy = scaleVal;
                params.encodings[0].priority = cfg.priority;
                params.encodings[0].networkPriority = cfg.networkPriority;
            }
            params.degradationPreference = cfg.degradationPreference;
            return Promise.resolve(sender.setParameters(params)).then(() => true).catch(() => {
                // Retry once without priority/networkPriority for browsers that reject those fields
                try {
                    const retryParams = sender.getParameters() || {};
                    if (Array.isArray(retryParams.encodings) && retryParams.encodings.length > 0) {
                        retryParams.encodings[0].maxBitrate = cfg.maxBitrate;
                        retryParams.encodings[0].maxFramerate = cfg.maxFramerate;
                        retryParams.encodings[0].scaleResolutionDownBy = scaleVal;
                        delete retryParams.encodings[0].priority;
                        delete retryParams.encodings[0].networkPriority;
                    }
                    retryParams.degradationPreference = cfg.degradationPreference;
                    return Promise.resolve(sender.setParameters(retryParams)).then(() => true).catch(() => false);
                } catch (e2) {
                    return false;
                }
            });
        } catch (e) {
            return Promise.resolve(false);
        }
    }

    function boostH264BitrateInSdp(sdp, options) {
        if (!sdp || typeof sdp !== 'string') return sdp;
        const opts = options && typeof options === 'object' ? options : {};
        const highRes = Boolean(opts.highRes);
        const prof = String(opts.videoProfile || '').trim().toLowerCase();
        let minKbps = highRes ? 400 : 300;
        let startKbps = highRes ? 1800 : 1200;
        let maxKbps = highRes ? 4500 : 3500;
        if (prof === 'ultra_low_latency') {
            minKbps = 150;
            startKbps = 650;
            maxKbps = 1200;
        } else if (prof === 'fps30_480p') {
            minKbps = 200;
            startKbps = 800;
            maxKbps = 1350;
        } else if (prof === 'fps30_540p') {
            minKbps = 250;
            startKbps = 950;
            maxKbps = 1650;
        }
        const bitrateSuffix = `x-google-min-bitrate=${minKbps};x-google-start-bitrate=${startKbps};x-google-max-bitrate=${maxKbps}`;

        const eol = sdp.indexOf('\r\n') !== -1 ? '\r\n' : '\n';
        const lines = sdp.split(/\r?\n/);
        const targetPts = new Set();
        for (let i = 0; i < lines.length; i++) {
            const m = lines[i].match(/^a=rtpmap:(\d+)\s+(?:H264|VP8|VP9)\/90000(?:\s|$)/i);
            if (m) targetPts.add(m[1]);
        }
        if (targetPts.size === 0) return sdp;

        const updatedPts = new Set();
        const outLines = [];
        for (let i = 0; i < lines.length; i++) {
            const line = lines[i];
            const fm = line.match(/^a=fmtp:(\d+)\s+(.*)$/i);
            if (fm && targetPts.has(fm[1])) {
                const pt = fm[1];
                const rawParams = fm[2]
                    .split(';')
                    .map((p) => p.trim())
                    .filter((p) => p && !/^x-google-(min|start|max)-bitrate=\d+$/i.test(p));
                rawParams.push(bitrateSuffix);
                outLines.push(`a=fmtp:${pt} ${rawParams.join(';')}`);
                updatedPts.add(pt);
                continue;
            }
            outLines.push(line);
        }

        // Insert missing a=fmtp lines right after a=rtpmap for any H.264/VP8 PT without fmtp
        const finalLines = [];
        for (let i = 0; i < outLines.length; i++) {
            const line = outLines[i];
            finalLines.push(line);
            const rm = line.match(/^a=rtpmap:(\d+)\s+(?:H264|VP8|VP9)\/90000(?:\s|$)/i);
            if (rm && !updatedPts.has(rm[1])) {
                finalLines.push(`a=fmtp:${rm[1]} ${bitrateSuffix}`);
                updatedPts.add(rm[1]);
            }
        }
        return finalLines.join(eol);
    }

    function isUdpRelayCandidate(candidate) {
        if (!candidate) return false;
        const cStr = String(candidate.candidate || '');
        const isRelay = candidate.type === 'relay' || cStr.includes(' typ relay');
        if (!isRelay) return false;
        const relayProto = String(candidate.relayProtocol || '').toLowerCase();
        if (relayProto) return relayProto === 'udp';
        return /\s(?:udp)\s+\d+\s+[\d.:a-f]+\s+\d+\s+typ\s+relay/i.test(cStr);
    }

    async function applyAntiBlurCameraConstraints(track, antiBlurEnabled, options) {
        const enabled = !!antiBlurEnabled;
        if (!track) {
            return {
                supported: false,
                mode: 'encoding_only',
                message: '카메라 하드웨어 제어 미지원 (인코딩 최적화만 적용)'
            };
        }

        if ('contentHint' in track) {
            try {
                track.contentHint = 'motion';
            } catch (e) {}
        }

        let caps = {};
        try {
            if (typeof track.getCapabilities === 'function') {
                caps = track.getCapabilities() || {};
            }
        } catch (e) {
            caps = {};
        }

        let curSettings = {};
        try {
            if (typeof track.getSettings === 'function') {
                curSettings = track.getSettings() || {};
            }
        } catch (e) {
            curSettings = {};
        }

        // Never force manual exposure / raw exposureTime / 60fps HAL / crop-and-scale on Android Camera2;
        // only gently restore continuous AE if the track was previously stuck in manual mode.
        if (
            curSettings.exposureMode === 'manual' &&
            Array.isArray(caps.exposureMode) &&
            caps.exposureMode.indexOf('continuous') !== -1 &&
            typeof track.applyConstraints === 'function'
        ) {
            try {
                await track.applyConstraints({ advanced: [{ exposureMode: 'continuous' }] });
            } catch (e) {}
        }

        if (enabled) {
            return {
                supported: true,
                mode: 'motion_bitrate',
                message: '모션 고비트레이트 잔상 억제 적용 (AE 유지)'
            };
        }
        return {
            supported: true,
            mode: 'encoding_only',
            message: '기본 자동 노출 유지'
        };
    }

    global.LiveBridgeWebRtcHelper = {
        version: HELPER_VERSION,
        applyMotionHint: applyMotionHint,
        preferH264OnPeer: preferH264OnPeer,
        preferVideoCodecOnPeer: preferVideoCodecOnPeer,
        applyAntiBlurSenderParams: applyAntiBlurSenderParams,
        boostH264BitrateInSdp: boostH264BitrateInSdp,
        applyAntiBlurCameraConstraints: applyAntiBlurCameraConstraints,
        isHighResTrack: isHighResTrack,
        isUdpRelayCandidate: isUdpRelayCandidate,
        profileToScaleDownBy: profileToScaleDownBy,
        getVideoProfileConfig: getVideoProfileConfig,
        applyVideoProfileCaptureConstraints: applyVideoProfileCaptureConstraints,
        applyLowLatencyReceiverHints: applyLowLatencyReceiverHints,
        detectMobileHardwareInfo: detectMobileHardwareInfo,
        collectOutboundTelemetry: collectOutboundTelemetry
    };
})(typeof window !== 'undefined' ? window : globalThis);
