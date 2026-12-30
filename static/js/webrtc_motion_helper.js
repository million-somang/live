/**
 * Live Bridge WebRTC Motion, Smooth 25-30FPS & Anti-Afterimage Helper
 * - contentHint = 'motion' for camera video tracks
 * - H.264 codec preference on RTCPeerConnection video transceivers
 * - SDP H.264 adaptive min/start/max bitrate (0.4~3.5Mbps HD / 0.6~4.5Mbps highRes)
 * - Dynamic WebRTC sender bitrate / 30fps / maintain-framerate degradationPreference
 * - Hardware fast-shutter / 60fps HAL fallback constraints preserving portrait aspectRatio/resizeMode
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
                params.encodings[0].maxBitrate = enabled ? 4500000 : 3800000;
                params.encodings[0].minBitrate = 600000;
            } else {
                params.encodings[0].maxBitrate = enabled ? 3500000 : 2800000;
                params.encodings[0].minBitrate = 400000;
            }
            params.encodings[0].maxFramerate = 30;
            params.degradationPreference = 'maintain-framerate';
            return Promise.resolve(sender.setParameters(params)).then(() => true).catch(() => false);
        } catch (e) {
            return Promise.resolve(false);
        }
    }

    function boostH264BitrateInSdp(sdp, options) {
        if (!sdp || typeof sdp !== 'string') return sdp;
        const opts = options && typeof options === 'object' ? options : {};
        const highRes = Boolean(opts.highRes);
        const minKbps = highRes ? 600 : 400;
        const startKbps = highRes ? 2200 : 1500;
        const maxKbps = highRes ? 4500 : 3500;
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

    async function applyAntiBlurCameraConstraints(track, antiBlurEnabled, options) {
        const enabled = !!antiBlurEnabled;
        const opts = options && typeof options === 'object' ? options : {};
        if (!track || typeof track.getCapabilities !== 'function' || typeof track.applyConstraints !== 'function') {
            return {
                supported: false,
                mode: 'encoding_only',
                message: '카메라 하드웨어 제어 미지원 (인코딩 최적화만 적용)'
            };
        }

        let caps = {};
        try {
            caps = track.getCapabilities() || {};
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

        const curW = Number(curSettings.width || 0);
        const curH = Number(curSettings.height || 0);
        const curIsPortrait = curH > 0 && curW > 0 && curH >= curW;
        const preservePortrait = opts.portrait === true || (opts.portrait !== false && curIsPortrait);
        const targetAspect = (typeof opts.aspectRatio === 'number' && opts.aspectRatio > 0)
            ? opts.aspectRatio
            : (preservePortrait ? (9 / 16) : (curW > 0 && curH > 0 ? (curW / curH) : null));
        const targetResizeMode = typeof opts.resizeMode === 'string'
            ? opts.resizeMode
            : (curSettings.resizeMode || (preservePortrait ? 'crop-and-scale' : ''));

        const applyWithOrientationPreserved = async (extraConstraints) => {
            const base = {};
            if (preservePortrait) {
                const reqW = Number(opts.width || 0) || (curIsPortrait ? curW : 720);
                const reqH = Number(opts.height || 0) || (curIsPortrait ? curH : 1280);
                base.width = { ideal: reqW };
                base.height = { ideal: reqH };
            }
            if (targetAspect) {
                base.aspectRatio = { ideal: targetAspect };
            }
            const withResize = Object.assign({}, base, extraConstraints || {});
            if (targetResizeMode) {
                withResize.resizeMode = targetResizeMode;
            }
            try {
                await track.applyConstraints(withResize);
                return true;
            } catch (e1) {
                if (targetResizeMode) {
                    const withoutResize = Object.assign({}, base, extraConstraints || {});
                    try {
                        await track.applyConstraints(withoutResize);
                        return true;
                    } catch (e2) {}
                }
                if (extraConstraints && Object.keys(extraConstraints).length > 0) {
                    await track.applyConstraints(extraConstraints);
                    return true;
                }
                throw e1;
            }
        };

        if (enabled) {
            if (caps.exposureTime && typeof caps.exposureTime.min === 'number' && typeof caps.exposureTime.max === 'number') {
                try {
                    const targetExp = Math.max(caps.exposureTime.min, Math.min(caps.exposureTime.max, 125));
                    const adv = { exposureTime: targetExp };
                    if (Array.isArray(caps.exposureMode) && caps.exposureMode.indexOf('manual') !== -1) {
                        adv.exposureMode = 'manual';
                    }
                    if (caps.exposureCompensation && typeof caps.exposureCompensation.max === 'number' && caps.exposureCompensation.max > 0) {
                        adv.exposureCompensation = Math.min(caps.exposureCompensation.max, 0.5);
                    } else if (caps.iso && typeof caps.iso.min === 'number' && typeof caps.iso.max === 'number') {
                        adv.iso = Math.min(caps.iso.max, Math.max(caps.iso.min, 400));
                    }
                    await applyWithOrientationPreserved({ advanced: [adv] });
                    return {
                        supported: true,
                        mode: 'shutter',
                        message: '고속 셔터 적용 (잔상 최소화)'
                    };
                } catch (e) {
                    // Fall through to frameRate fallback
                }
            }

            if (caps.frameRate && typeof caps.frameRate.max === 'number' && caps.frameRate.max >= 60) {
                try {
                    await applyWithOrientationPreserved({ frameRate: { min: 30, ideal: 60, max: 60 } });
                    return {
                        supported: true,
                        mode: 'fps60',
                        message: '60fps 고속 캡처 적용 (잔상 감소)'
                    };
                } catch (e) {}
            }

            try {
                await applyWithOrientationPreserved({ frameRate: { min: 24, ideal: 30, max: 30 } });
            } catch (e) {}

            return {
                supported: false,
                mode: 'encoding_only',
                message: 'WebRTC 인코딩 잔상 억제 적용'
            };
        }

        // Disable anti-blur: restore continuous exposure & 30fps while preserving portrait orientation
        const hasContinuous = Array.isArray(caps.exposureMode) && caps.exposureMode.indexOf('continuous') !== -1;
        if (hasContinuous) {
            try {
                await applyWithOrientationPreserved({
                    advanced: [{ exposureMode: 'continuous' }],
                    frameRate: { ideal: 30, max: 30 }
                });
                return {
                    supported: true,
                    mode: 'encoding_only',
                    message: '기본 자동 노출 복원'
                };
            } catch (e) {}
        }
        try {
            await applyWithOrientationPreserved({ frameRate: { ideal: 30, max: 30 } });
        } catch (e) {}
        return {
            supported: true,
            mode: 'encoding_only',
            message: '기본 자동 노출 복원'
        };
    }

    global.LiveBridgeWebRtcHelper = {
        applyMotionHint: applyMotionHint,
        preferH264OnPeer: preferH264OnPeer,
        applyAntiBlurSenderParams: applyAntiBlurSenderParams,
        boostH264BitrateInSdp: boostH264BitrateInSdp,
        applyAntiBlurCameraConstraints: applyAntiBlurCameraConstraints,
        isHighResTrack: isHighResTrack
    };
})(typeof window !== 'undefined' ? window : globalThis);
