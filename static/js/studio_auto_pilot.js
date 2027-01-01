/**
 * Live Bridge — Hardware-Adaptive Full Auto-Pilot Engine (window.StudioAutoPilot)
 * - Beginner-first zero-config defaults based on PC + mobile hardware capabilities
 * - Real-time runtime self-healing:
 *   1. H.264 HW fault (e.g., MediaTek c2.mtk drop / bandwidth clamp) -> instant VP8 fallback
 *   2. Sustained low FPS / high latency / CPU limit -> hd720 -> fps30_540p -> ultra_low_latency
 *   3. PC render overload (rx >= 22, render < 16) -> disable sharpen GPU load
 *   4. 30s sustained healthy state -> 1-step auto-recovery (max 2 upgrades per session)
 * - Pure deterministic state machine (works in browser & Node VM tests)
 */
(function (global) {
    'use strict';

    var PROFILE_LADDER = ['hd720', 'fps30_540p', 'ultra_low_latency'];
    var COOLDOWN_MS = 18000;
    var HEALTHY_TICKS_FOR_UPGRADE = 20;
    var MAX_UPGRADES_PER_SESSION = 2;
    var MAX_HISTORY = 5;

    function _normStr(v) {
        return String(v || '').trim().toLowerCase();
    }

    function _profileLabel(profile) {
        if (profile === 'ultra_low_latency') return '초저지연 480p';
        if (profile === 'fps30_540p') return '540p 30f';
        if (profile === 'fps30_480p') return '480p 30f';
        return '720p 선명';
    }

    function _codecLabel(codec) {
        if (codec === 'h264') return 'H.264';
        if (codec === 'vp9') return 'VP9';
        return 'VP8';
    }

    function _formatClock(nowMs) {
        try {
            var d = new Date(nowMs || Date.now());
            var hh = String(d.getHours()).padStart(2, '0');
            var mm = String(d.getMinutes()).padStart(2, '0');
            var ss = String(d.getSeconds()).padStart(2, '0');
            return hh + ':' + mm + ':' + ss;
        } catch (e) {
            return '';
        }
    }

    function classifyMobileHardware(raw) {
        var r = (raw && typeof raw === 'object') ? raw : {};
        var os = _normStr(r.device_os || r.os);
        var gpu = _normStr(r.gpu_renderer || r.gpuRenderer);
        var enc = _normStr(r.encoder_impl || r.encoderImpl);
        var cores = Number(r.device_cores !== undefined ? r.device_cores : r.cores) || 0;
        var mem = Number(r.device_memory !== undefined ? r.device_memory : r.memory) || 0;

        if (os === 'ios' || gpu.indexOf('apple') !== -1) {
            return {
                tier: 'ios_high',
                label: '아이폰(iOS)',
                recommendedCodec: 'h264',
                recommendedProfile: 'hd720'
            };
        }

        if (os === 'android') {
            var isMtk = enc.indexOf('mtk') !== -1 || enc.indexOf('mediatek') !== -1;
            var isSnapdragon = gpu.indexOf('adreno') !== -1 || enc.indexOf('qti') !== -1 || enc.indexOf('qcom') !== -1;
            var isPowerVr = gpu.indexOf('powervr') !== -1;

            if (isMtk || isPowerVr || (cores > 0 && cores <= 4) || (mem > 0 && mem <= 4)) {
                return {
                    tier: 'android_low',
                    label: '안드로이드(경량/미디어텍)',
                    recommendedCodec: 'vp8',
                    recommendedProfile: 'ultra_low_latency'
                };
            }
            if (isSnapdragon && (cores === 0 || cores >= 6)) {
                return {
                    tier: 'snapdragon_high',
                    label: '갤럭시/안드로이드(스냅드래곤)',
                    recommendedCodec: 'h264',
                    recommendedProfile: 'hd720'
                };
            }
            return {
                tier: 'android_mid',
                label: '안드로이드(표준)',
                recommendedCodec: 'vp8',
                recommendedProfile: 'fps30_540p'
            };
        }

        return {
            tier: 'desktop_standard',
            label: '표준 카메라',
            recommendedCodec: 'vp8',
            recommendedProfile: 'hd720'
        };
    }

    function buildInitialAutoPlan(pcHw, mobileHw, netInfo) {
        var pc = (pcHw && typeof pcHw === 'object') ? pcHw : {};
        var pcCores = Number(pc.cores) || 2;
        var pcHwGl = Boolean(pc.webglHardware);
        var pcH264 = Boolean(pc.h264Supported);
        var pcWebCodecs = Boolean(pc.webCodecsApiAvailable);

        var pcTier = 'low';
        if (pcHwGl && pcCores >= 4 && (pcH264 || pcWebCodecs)) {
            pcTier = 'high';
        } else if (pcH264 || pcCores >= 4) {
            pcTier = 'standard';
        }

        var mobClass = classifyMobileHardware(mobileHw);
        var cameraProfile = mobClass.recommendedProfile;
        var net = (netInfo && typeof netInfo === 'object') ? netInfo : {};
        var effType = _normStr(net.effectiveType);
        var downlink = Number(net.downlink) || 0;
        var isSlowNet = (effType === '2g' || effType === '3g' || effType === 'slow-2g' || (downlink > 0 && downlink < 3));
        if (isSlowNet) {
            var curIdx = PROFILE_LADDER.indexOf(cameraProfile);
            if (curIdx >= 0 && curIdx < PROFILE_LADDER.length - 1) {
                cameraProfile = PROFILE_LADDER[curIdx + 1];
            }
        }

        var rtmpQuality = pcTier === 'high' ? '1080p' : '720p';
        var rtmpBitrateKbps = pcTier === 'high' ? 6000 : (pcTier === 'standard' ? 4500 : 3200);
        var rtmpFps = (pcTier === 'low' && !pcHwGl && pcCores <= 2) ? 24 : 30;
        var sharpenEnabled = Boolean(pcHwGl && pcCores >= 4);

        var mbpsText = (rtmpBitrateKbps / 1000).toFixed(rtmpBitrateKbps % 1000 === 0 ? 0 : 1) + 'Mbps';
        var humanSummary = '⚡ 자동 최적화 · ' + mobClass.label + ' ' + _codecLabel(mobClass.recommendedCodec) +
            ' · ' + _profileLabel(cameraProfile) + ' · 송출 ' + rtmpQuality + ' ' + mbpsText;

        return {
            pcTier: pcTier,
            mobileTier: mobClass.tier,
            mobileLabel: mobClass.label,
            webrtcCodec: mobClass.recommendedCodec,
            cameraProfile: cameraProfile,
            rtmpQuality: rtmpQuality,
            rtmpBitrateKbps: rtmpBitrateKbps,
            rtmpFps: rtmpFps,
            sharpenEnabled: sharpenEnabled,
            slowNetworkDetected: isSlowNet,
            humanSummary: humanSummary
        };
    }

    function createRuntimeState(initialPlan) {
        var plan = (initialPlan && typeof initialPlan === 'object') ? initialPlan : buildInitialAutoPlan(null, null, null);
        var codec = plan.webrtcCodec === 'h264' ? 'h264' : 'vp8';
        var prof = PROFILE_LADDER.indexOf(plan.cameraProfile) >= 0 ? plan.cameraProfile : 'hd720';
        return {
            initialCodec: codec,
            initialProfile: prof,
            currentCodec: codec,
            currentProfile: prof,
            h264Blacklisted: false,
            badH264Streak: 0,
            badPerfStreak: 0,
            pcLagStreak: 0,
            healthyStreak: 0,
            lastActionTs: 0,
            upgradesCount: 0,
            history: []
        };
    }

    function _pushHistory(state, nowMs, title, detail) {
        if (!Array.isArray(state.history)) state.history = [];
        state.history.unshift({
            time: _formatClock(nowMs),
            title: title,
            detail: detail,
            summary: _formatClock(nowMs) + ' · ' + detail
        });
        if (state.history.length > MAX_HISTORY) {
            state.history.length = MAX_HISTORY;
        }
    }

    function evaluateRuntimeStep(state, snapshot, nowMs) {
        if (!state || !snapshot) return null;
        var ts = typeof nowMs === 'number' && Number.isFinite(nowMs) ? nowMs : Date.now();
        var rx = snapshot.rx && typeof snapshot.rx === 'object' ? snapshot.rx : {};
        var tx = snapshot.tx && typeof snapshot.tx === 'object' ? snapshot.tx : {};

        if (rx.fps === null || rx.fps === undefined) {
            return null;
        }
        var rxFps = Number(rx.fps);
        var renFps = (rx.renderedFps !== null && rx.renderedFps !== undefined) ? Number(rx.renderedFps) : null;
        var decMs = (rx.decodeTimeMs !== null && rx.decodeTimeMs !== undefined) ? Number(rx.decodeTimeMs) : null;
        var lossPct = (rx.packetLossPct !== null && rx.packetLossPct !== undefined) ? Number(rx.packetLossPct) : null;
        var totalLatMs = (rx.totalEstLatencyMs !== null && rx.totalEstLatencyMs !== undefined) ? Number(rx.totalEstLatencyMs) : null;

        var txSendFps = (tx.send_fps !== null && tx.send_fps !== undefined) ? Number(tx.send_fps) : null;
        var txEncMs = (tx.encode_time_ms !== null && tx.encode_time_ms !== undefined) ? Number(tx.encode_time_ms) : null;
        var limitReason = _normStr(tx.quality_limitation_reason);
        var encoderImpl = _normStr(tx.encoder_impl);

        if (state.lastActionTs > 0 && (ts - state.lastActionTs) < COOLDOWN_MS) {
            return null;
        }

        // Rule 1: H.264 HW fault -> instant VP8 fallback
        if (state.currentCodec === 'h264') {
            var mtkFault = (encoderImpl.indexOf('mtk') !== -1 || encoderImpl.indexOf('mediatek') !== -1)
                && txSendFps !== null && txSendFps < 20;
            var genericH264Bad = (
                (txSendFps !== null && txSendFps < 16)
                || (limitReason === 'bandwidth' && rxFps < 18)
                || (decMs !== null && decMs > 45)
            );
            if (mtkFault || genericH264Bad) {
                state.badH264Streak = (state.badH264Streak || 0) + 1;
            } else {
                state.badH264Streak = 0;
            }
            if (mtkFault || state.badH264Streak >= 3) {
                state.h264Blacklisted = true;
                state.currentCodec = 'vp8';
                state.badH264Streak = 0;
                state.badPerfStreak = 0;
                state.pcLagStreak = 0;
                state.healthyStreak = 0;
                state.lastActionTs = ts;
                var detail1 = mtkFault
                    ? '미디어텍 H.264 지연 감지 → VP8 안정 모드 자동 전환'
                    : 'H.264 프레임·디코드 지연 감지 → VP8 안정 모드 자동 전환';
                _pushHistory(state, ts, '자동 코덱 전환', detail1);
                return { type: 'switch_codec', codec: 'vp8', title: '자동 코덱 전환', detail: detail1 };
            }
        } else {
            state.badH264Streak = 0;
        }

        // Rule 2: 30FPS & low-latency protection -> step down profile ladder
        var isBadPerf = (
            rxFps < 20
            || (totalLatMs !== null && totalLatMs > 320)
            || (txEncMs !== null && txEncMs > 32)
            || limitReason === 'cpu'
        );
        if (isBadPerf) {
            state.badPerfStreak = (state.badPerfStreak || 0) + 1;
            state.healthyStreak = 0;
        } else {
            state.badPerfStreak = 0;
        }

        var curIdx = PROFILE_LADDER.indexOf(state.currentProfile);
        if (curIdx < 0) curIdx = 0;
        if (state.badPerfStreak >= 4 && curIdx < PROFILE_LADDER.length - 1) {
            var nextDown = PROFILE_LADDER[curIdx + 1];
            var prevLabelDown = _profileLabel(state.currentProfile);
            state.currentProfile = nextDown;
            state.badPerfStreak = 0;
            state.healthyStreak = 0;
            state.lastActionTs = ts;
            var detail2 = prevLabelDown + ' → ' + _profileLabel(nextDown) + ' 자동 보정 (30FPS·저지연 유지)';
            _pushHistory(state, ts, '자동 화질 보정', detail2);
            return { type: 'switch_profile', profile: nextDown, direction: 'down', title: '자동 화질 보정', detail: detail2 };
        }

        // Rule 3: PC render overload -> disable sharpen
        if (rxFps >= 22 && renFps !== null && renFps < 16 && snapshot.sharpenEnabled === true) {
            state.pcLagStreak = (state.pcLagStreak || 0) + 1;
        } else {
            state.pcLagStreak = 0;
        }
        if (state.pcLagStreak >= 4) {
            state.pcLagStreak = 0;
            state.lastActionTs = ts;
            var detail3 = 'PC 렌더 부하 감지 → 선명도 보정 자동 경량화';
            _pushHistory(state, ts, 'PC 부하 자동 경량화', detail3);
            return { type: 'disable_sharpen', title: 'PC 부하 자동 경량화', detail: detail3 };
        }

        // Rule 4: 30s sustained healthy -> 1-step auto-recovery
        var initIdx = PROFILE_LADDER.indexOf(state.initialProfile);
        if (initIdx < 0) initIdx = 0;
        var canUpgrade = curIdx > initIdx && (state.upgradesCount || 0) < MAX_UPGRADES_PER_SESSION;
        var isHealthy = (
            rxFps >= 26
            && (totalLatMs === null || totalLatMs <= 180)
            && (txEncMs === null || txEncMs <= 18)
            && (lossPct === null || lossPct <= 0.5)
            && (!limitReason || limitReason === 'none')
        );
        if (canUpgrade && isHealthy) {
            state.healthyStreak = (state.healthyStreak || 0) + 1;
        } else {
            state.healthyStreak = 0;
        }
        if (canUpgrade && state.healthyStreak >= HEALTHY_TICKS_FOR_UPGRADE) {
            var nextUp = PROFILE_LADDER[curIdx - 1];
            var prevLabelUp = _profileLabel(state.currentProfile);
            state.currentProfile = nextUp;
            state.healthyStreak = 0;
            state.badPerfStreak = 0;
            state.upgradesCount = (state.upgradesCount || 0) + 1;
            state.lastActionTs = ts;
            var detail4 = '안정 상태 30초 지속 → ' + prevLabelUp + ' → ' + _profileLabel(nextUp) + ' 자동 복구';
            _pushHistory(state, ts, '자동 화질 복구', detail4);
            return { type: 'switch_profile', profile: nextUp, direction: 'up', title: '자동 화질 복구', detail: detail4 };
        }

        return null;
    }

    global.StudioAutoPilot = {
        PROFILE_LADDER: PROFILE_LADDER,
        COOLDOWN_MS: COOLDOWN_MS,
        HEALTHY_TICKS_FOR_UPGRADE: HEALTHY_TICKS_FOR_UPGRADE,
        MAX_UPGRADES_PER_SESSION: MAX_UPGRADES_PER_SESSION,
        classifyMobileHardware: classifyMobileHardware,
        buildInitialAutoPlan: buildInitialAutoPlan,
        createRuntimeState: createRuntimeState,
        evaluateRuntimeStep: evaluateRuntimeStep
    };
})(typeof window !== 'undefined' ? window : this);
