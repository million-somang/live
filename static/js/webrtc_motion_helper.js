/**
 * Live Bridge WebRTC Motion & Anti-Afterimage Helper
 * - contentHint = 'motion' for camera video tracks
 * - H.264 codec preference on RTCPeerConnection video transceivers
 * - Dynamic WebRTC sender bitrate / framerate / balanced degradationPreference
 * - Hardware fast-shutter / 60fps HAL fallback constraints for anti-blur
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

    function applyAntiBlurSenderParams(sender, antiBlurEnabled) {
        if (!sender || typeof sender.getParameters !== 'function' || typeof sender.setParameters !== 'function') {
            return Promise.resolve(false);
        }
        try {
            const enabled = !!antiBlurEnabled;
            const params = sender.getParameters() || {};
            if (!Array.isArray(params.encodings) || params.encodings.length === 0) {
                params.encodings = [{}];
            }
            params.encodings[0].maxBitrate = enabled ? 5500000 : 4000000;
            params.encodings[0].minBitrate = enabled ? 1200000 : 800000;
            params.encodings[0].maxFramerate = 30;
            params.degradationPreference = 'balanced';
            return Promise.resolve(sender.setParameters(params)).then(() => true).catch(() => false);
        } catch (e) {
            return Promise.resolve(false);
        }
    }

    async function applyAntiBlurCameraConstraints(track, antiBlurEnabled) {
        const enabled = !!antiBlurEnabled;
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
                    await track.applyConstraints({ advanced: [adv] });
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
                    await track.applyConstraints({ frameRate: { min: 30, ideal: 60, max: 60 } });
                    return {
                        supported: true,
                        mode: 'fps60',
                        message: '60fps 고속 캡처 적용 (잔상 감소)'
                    };
                } catch (e) {}
            }

            try {
                await track.applyConstraints({ frameRate: { min: 24, ideal: 30, max: 30 } });
            } catch (e) {}

            return {
                supported: false,
                mode: 'encoding_only',
                message: 'WebRTC 인코딩 잔상 억제 적용'
            };
        }

        // Disable anti-blur: restore continuous exposure & 30fps
        const hasContinuous = Array.isArray(caps.exposureMode) && caps.exposureMode.indexOf('continuous') !== -1;
        if (hasContinuous) {
            try {
                await track.applyConstraints({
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
            await track.applyConstraints({ frameRate: { ideal: 30, max: 30 } });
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
        applyAntiBlurCameraConstraints: applyAntiBlurCameraConstraints
    };
})(typeof window !== 'undefined' ? window : globalThis);
