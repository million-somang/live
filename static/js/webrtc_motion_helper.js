/**
 * Live Bridge WebRTC Motion, Smooth 25-30FPS & Anti-Afterimage Helper
 * - contentHint = 'motion' for camera video tracks
 * - H.264 codec preference on RTCPeerConnection video transceivers
 * - SDP H.264 adaptive min/start/max bitrate (1.5~5.5Mbps HD / 2.0~7.0Mbps highRes)
 * - Dynamic WebRTC sender bitrate / 30fps / balanced degradationPreference
 * - Non-destructive anti-blur (preserves native AE & zero-copy hardware Camera2 stream)
 * - UDP-only TURN relay candidate detection helper (avoids TURN-over-TCP fast-finish lock)
 */
(function (global) {
    'use strict';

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
            const params = sender.getParameters() || {};
            if (!Array.isArray(params.encodings) || params.encodings.length === 0) {
                params.encodings = [{}];
            }
            if (highRes) {
                params.encodings[0].maxBitrate = enabled ? 7000000 : 5500000;
                params.encodings[0].minBitrate = enabled ? 2000000 : 1500000;
            } else {
                params.encodings[0].maxBitrate = enabled ? 5500000 : 4000000;
                params.encodings[0].minBitrate = enabled ? 1500000 : 1200000;
            }
            params.encodings[0].maxFramerate = 30;
            params.degradationPreference = 'balanced';
            return Promise.resolve(sender.setParameters(params)).then(() => true).catch(() => false);
        } catch (e) {
            return Promise.resolve(false);
        }
    }

    function boostH264BitrateInSdp(sdp, options) {
        if (!sdp || typeof sdp !== 'string') return sdp;
        const opts = options && typeof options === 'object' ? options : {};
        const highRes = Boolean(opts.highRes);
        const minKbps = highRes ? 2000 : 1500;
        const startKbps = highRes ? 3500 : 2500;
        const maxKbps = highRes ? 7000 : 5500;
        const bitrateSuffix = `x-google-min-bitrate=${minKbps};x-google-start-bitrate=${startKbps};x-google-max-bitrate=${maxKbps}`;

        const eol = sdp.indexOf('\r\n') !== -1 ? '\r\n' : '\n';
        const lines = sdp.split(/\r?\n/);
        const h264Pts = new Set();
        for (let i = 0; i < lines.length; i++) {
            const m = lines[i].match(/^a=rtpmap:(\d+)\s+H264\/90000(?:\s|$)/i);
            if (m) h264Pts.add(m[1]);
        }
        if (h264Pts.size === 0) return sdp;

        const updatedPts = new Set();
        const outLines = [];
        for (let i = 0; i < lines.length; i++) {
            const line = lines[i];
            const fm = line.match(/^a=fmtp:(\d+)\s+(.*)$/i);
            if (fm && h264Pts.has(fm[1])) {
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

        // Insert missing a=fmtp lines right after a=rtpmap for any H.264 PT without fmtp
        const finalLines = [];
        for (let i = 0; i < outLines.length; i++) {
            const line = outLines[i];
            finalLines.push(line);
            const rm = line.match(/^a=rtpmap:(\d+)\s+H264\/90000(?:\s|$)/i);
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
        applyMotionHint: applyMotionHint,
        preferH264OnPeer: preferH264OnPeer,
        applyAntiBlurSenderParams: applyAntiBlurSenderParams,
        boostH264BitrateInSdp: boostH264BitrateInSdp,
        applyAntiBlurCameraConstraints: applyAntiBlurCameraConstraints,
        isHighResTrack: isHighResTrack,
        isUdpRelayCandidate: isUdpRelayCandidate
    };
})(typeof window !== 'undefined' ? window : globalThis);
