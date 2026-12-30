/**
 * 🌟 Live Commerce OS — Zero Server Video Traffic CSR <-> Local Agent Bridge
 * - 클라우드 서버(예: 49.50.132.140:5000)에서 OBS 스튜디오(/overlay/studio) 접속 시
 *   로컬 에이전트(127.0.0.1:5000)와 클라우드 서버의 카메라 상태를 자동 병합(Dual-Source Auto Merge)하여
 *   [방식 1: 같은 네트워크 로컬 카메라(/cam)]와 [방식 2: 다른 네트워크 원격 카메라(/remote-cam)] 모두
 *   무한 로딩 없이 즉시 연결되도록 처리합니다.
 */
(function () {
    'use strict';

    const LOCAL_AGENT_HTTP = 'http://127.0.0.1:5000';
    const LOCAL_AGENT_HTTPS = 'https://127.0.0.1:5443';

    function escapeHtml(str) {
        if (window.StudioCommon && typeof window.StudioCommon.escapeHtml === 'function') {
            return window.StudioCommon.escapeHtml(str);
        }
        return String(str == null ? '' : str)
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#39;');
    }

    function getObsBaseUrl() {
        if (window.StudioCommon && typeof window.StudioCommon.getObsBaseUrl === 'function') {
            return window.StudioCommon.getObsBaseUrl();
        }
        if (typeof window.__OBS_BASE_URL__ === 'string' && window.__OBS_BASE_URL__) {
            return window.__OBS_BASE_URL__.replace(/\/+$/, '');
        }
        const meta = document.querySelector('meta[name="obs-base-url"]');
        if (meta) {
            const c = String(meta.getAttribute('content') || '').trim().replace(/\/+$/, '');
            if (c) return c;
        }
        const m = String(window.location.pathname || '').match(/^\/([^/]+)\/obs(?:\/|$)/i);
        return m ? `/${m[1]}/obs` : '';
    }

    function withObsBase(relPath) {
        const base = getObsBaseUrl();
        if (!base || !relPath || typeof relPath !== 'string') return relPath;
        if (relPath.startsWith('/api/') && !relPath.startsWith(base + '/')) {
            return `${base}${relPath}`;
        }
        return relPath;
    }

    function isLocalOrLanHostname(hostname) {
        if (!hostname) return true;
        const h = String(hostname).toLowerCase().trim();
        if (h === 'localhost' || h === '127.0.0.1' || h === '::1' || h === '[::1]') return true;
        if (/^192\.168\.\d+\.\d+$/.test(h)) return true;
        if (/^10\.\d+\.\d+\.\d+$/.test(h)) return true;
        if (/^172\.(1[6-9]|2\d|3[0-1])\.\d+\.\d+$/.test(h)) return true;
        return false;
    }

    const isRemoteCloudHost = !isLocalOrLanHostname(window.location.hostname);

    const bridgeState = {
        isRemoteCloudHost: isRemoteCloudHost,
        connected: !isRemoteCloudHost,
        cloudBridgeActive: false,
        agentBaseUrl: LOCAL_AGENT_HTTP,
        health: null,
        lastCheckTs: 0,
        serverVideoTrafficBytes: 0,
        camSourceServer: { 1: 'cloud', 2: 'cloud' }, // 'local' (127.0.0.1:5000) | 'cloud' (현재 접속 서버)
    };

    window.__ZERO_TRAFFIC_AGENT_BRIDGE__ = bridgeState;

    function notifyToast(msg) {
        if (typeof window !== 'undefined' && typeof window.showToast === 'function') {
            window.showToast(msg);
        } else if (typeof showToast === 'function') {
            showToast(msg);
        }
    }

    function getBroadcastSlotId() {
        try {
            const sp = new URLSearchParams(window.location.search || '');
            const qSlot = String(sp.get('slot') || '').trim().toLowerCase();
            if (/^[a-z0-9][a-z0-9_-]{0,47}$/.test(qSlot)) return qSlot;
        } catch (e) {}
        if (typeof window.__OBS_TENANT_SLUG__ === 'string' && window.__OBS_TENANT_SLUG__.trim()) {
            const tSlug = window.__OBS_TENANT_SLUG__.trim().toLowerCase();
            if (/^[a-z0-9][a-z0-9_-]{0,47}$/.test(tSlug)) return tSlug;
        }
        const m = String(window.location.pathname || '').match(/^\/([^/]+)\/obs(?:\/|$)/i);
        if (m && m[1]) {
            const pSlug = m[1].toLowerCase();
            if (/^[a-z0-9][a-z0-9_-]{0,47}$/.test(pSlug)) return pSlug;
        }
        return '';
    }

    function applyLocalBridgeHeaders(hdrs) {
        hdrs.set('X-Local-Agent-Bridge', '1');
        const slotId = getBroadcastSlotId();
        if (slotId) hdrs.set('X-Broadcast-Slot', slotId);
        if (bridgeState.health && bridgeState.health.cam_token) {
            hdrs.set('X-Cam-Token', bridgeState.health.cam_token);
        }
    }

    function buildLocalAgentUrl(relPath) {
        const sep = relPath.includes('?') ? '&' : '?';
        const tokParam = (bridgeState.health && bridgeState.health.cam_token && relPath.startsWith('/api/camera/'))
            ? `&cam_token=${encodeURIComponent(bridgeState.health.cam_token)}`
            : '';
        const slotId = getBroadcastSlotId();
        const slotParam = (slotId && !/[?&]slot=/.test(relPath))
            ? `&slot=${encodeURIComponent(slotId)}`
            : '';
        return `${bridgeState.agentBaseUrl}${relPath}${sep}agent_bridge=1${tokParam}${slotParam}`;
    }

    // 스튜디오 프리뷰(new Image 및 <img>)가 호출하는 통합 카메라 URL 해석기
    window.resolveStudioCameraUrl = function (relPath, camSlot) {
        if (!relPath) return '';
        if (!isRemoteCloudHost || !bridgeState.connected) {
            return withObsBase(relPath);
        }
        const slot = Number(camSlot) === 2 ? 2 : 1;
        const activeSource = bridgeState.camSourceServer[slot];
        if (activeSource === 'local') {
            return buildLocalAgentUrl(relPath);
        }
        if (activeSource === 'cloud') {
            return withObsBase(relPath);
        }
        if (window.__CAMERA_NETWORK_MODE__ === 'local' || window.__CAMERA_NETWORK_MODE__ === 'pc_direct') {
            return buildLocalAgentUrl(relPath);
        }
        return withObsBase(relPath);
    };

    window.applyCameraNetworkModeRouting = function (mode) {
        window.__CAMERA_NETWORK_MODE__ = mode;
    };

    // 1. 로컬 에이전트로 직결 라우팅할 RTMP/오디오 전용 경로 판별
    function isLocalAgentExclusivePath(pathStr) {
        if (!pathStr) return false;
        if (
            pathStr.startsWith('/api/camera/audio') &&
            (bridgeState.camSourceServer[1] === 'local' || bridgeState.camSourceServer[2] === 'local')
        ) {
            return true;
        }
        return (
            pathStr.startsWith('/api/audio/') ||
            pathStr.startsWith('/api/youtube/rtmp/') ||
            pathStr.startsWith('/api/tiktok/rtmp/') ||
            pathStr.startsWith('/api/instagram/rtmp/') ||
            pathStr.startsWith('/api/simulcast/rtmp/') ||
            pathStr.startsWith('/api/chat/outbound/connect') ||
            pathStr.startsWith('/api/simulcast/bridge/open-login/') ||
            pathStr.startsWith('/api/youtube/video-diagnostics') ||
            pathStr.startsWith('/api/youtube/audio-diagnostics') ||
            pathStr.startsWith('/api/youtube/audio-gain')
        );
    }

    // 2. 클라우드 서버와 로컬 에이전트 양쪽에 동시 미러링할 경량 상태 경로 판별
    function isDualMirrorStatePath(pathStr, method) {
        if (!pathStr || String(method || 'GET').toUpperCase() === 'GET') return false;
        return (
            pathStr.startsWith('/api/overlay/') ||
            pathStr === '/api/camera/switcher' ||
            pathStr === '/api/camera/color-profile' ||
            pathStr === '/api/youtube/audio-gain' ||
            pathStr === '/api/youtube/config'
        );
    }

    function extractRelativeApiPath(inputUrl) {
        if (!inputUrl) return '';
        const raw = String(inputUrl).trim();
        const base = getObsBaseUrl();
        if (base && raw.startsWith(base + '/api/')) {
            return raw.slice(base.length);
        }
        if (raw.startsWith('/api/')) return raw;
        try {
            const u = new URL(raw, window.location.origin);
            if (u.origin === window.location.origin) {
                let p = u.pathname || '';
                if (base && p.startsWith(base + '/api/')) {
                    p = p.slice(base.length);
                }
                if (p.startsWith('/api/')) {
                    return p + u.search;
                }
            }
        } catch (e) {}
        return '';
    }

    // 3. /api/camera/host-info 스마트 병합: 로컬 에이전트(방식 1) + 클라우드 서버(방식 2) 동시 감지
    const nativeFetch = window.fetch.bind(window);

    async function nativeFetchWithTimeout(url, init, timeoutMs) {
        const ms = Number(timeoutMs || 0);
        if (ms <= 0 || typeof AbortController === 'undefined' || (init && init.signal)) {
            return nativeFetch(url, init);
        }
        const ctrl = new AbortController();
        const timerId = setTimeout(() => { try { ctrl.abort(); } catch (e) {} }, ms);
        const nextInit = Object.assign({}, init || {}, { signal: ctrl.signal });
        try {
            return await nativeFetch(url, nextInit);
        } finally {
            clearTimeout(timerId);
        }
    }

    async function fetchMergedCameraHostInfo(relPath, init) {
        const cloudPromise = nativeFetchWithTimeout(withObsBase(relPath), init, 4500).then(r => r.ok ? r.json() : null).catch(() => null);
        if (!bridgeState.connected) {
            const cloudData = await cloudPromise;
            if (cloudData && cloudData.local_bridge_connected && cloudData.local_ip) {
                bridgeState.cloudBridgeActive = true;
                bridgeState.health = Object.assign({}, bridgeState.health || {}, {
                    local_ip: cloudData.local_ip,
                    pc_ip: cloudData.pc_ip || cloudData.local_ip,
                    https_port: cloudData.https_port || 5443,
                });
            } else {
                bridgeState.cloudBridgeActive = false;
            }
            updateHeaderAgentBadgeUI();
            bridgeState.camSourceServer[1] = 'cloud';
            bridgeState.camSourceServer[2] = 'cloud';
            return new Response(JSON.stringify(cloudData || { status: 'error' }), {
                status: cloudData ? 200 : 502,
                headers: { 'Content-Type': 'application/json' },
            });
        }

        const localUrl = buildLocalAgentUrl(relPath);
        const hostHdrs = new Headers();
        applyLocalBridgeHeaders(hostHdrs);
        const localPromise = nativeFetchWithTimeout(localUrl, {
            method: 'GET',
            mode: 'cors',
            headers: hostHdrs,
        }, 1200).then(r => r.ok ? r.json() : null).catch(() => null);

        const [cloudData, localData] = await Promise.all([cloudPromise, localPromise]);
        if (!localData && cloudData) {
            bridgeState.camSourceServer[1] = 'cloud';
            bridgeState.camSourceServer[2] = 'cloud';
            return new Response(JSON.stringify(cloudData), {
                status: 200,
                headers: { 'Content-Type': 'application/json' },
            });
        }
        if (localData && !cloudData) {
            bridgeState.camSourceServer[1] = 'local';
            bridgeState.camSourceServer[2] = 'local';
            return new Response(JSON.stringify(localData), {
                status: 200,
                headers: { 'Content-Type': 'application/json' },
            });
        }
        if (!localData && !cloudData) {
            return new Response(JSON.stringify({ status: 'error' }), {
                status: 502,
                headers: { 'Content-Type': 'application/json' },
            });
        }

        // 양쪽 데이터를 병합:
        // - 방식 1(local_https_url, cam1_url, cam2_url, local_ip)은 항상 로컬(192.168.x.x) Wi-Fi 주소 사용
        // - 방식 2(remote_cam_url, remote_cam1_url, remote_cam2_url)는 클라우드 서버의 공인 IP(49.50.132.140) 사용
        const merged = Object.assign({}, cloudData, {
            local_ip: localData.local_ip || cloudData.local_ip,
            pc_ip: localData.pc_ip || cloudData.pc_ip,
            bridged_wifi_ip: localData.bridged_wifi_ip || cloudData.bridged_wifi_ip,
            local_https_url: localData.local_https_url || cloudData.local_https_url,
            pc_direct_https_url: localData.pc_direct_https_url || cloudData.pc_direct_https_url,
            http_cam_url: localData.http_cam_url || cloudData.http_cam_url,
            cam_url: localData.cam_url || cloudData.cam_url,
            cam1_url: localData.cam1_url || cloudData.cam1_url,
            cam2_url: localData.cam2_url || cloudData.cam2_url,
            remote_cam_url: cloudData.remote_cam_url || localData.remote_cam_url,
            remote_cam1_url: cloudData.remote_cam1_url || localData.remote_cam1_url,
            remote_cam2_url: cloudData.remote_cam2_url || localData.remote_cam2_url,
            remote_cam_http_url: cloudData.remote_cam_http_url || localData.remote_cam_http_url,
        });

        const mergedCameras = Object.assign({}, cloudData.cameras || {});
        [1, 2].forEach((slot) => {
            const key = String(slot);
            const lCam = (localData.cameras && (localData.cameras[key] || localData.cameras[slot])) || {};
            const cCam = (cloudData.cameras && (cloudData.cameras[key] || cloudData.cameras[slot])) || {};
            const lActive = !!(slot === 1 ? localData.cam1_active : localData.cam2_active) || lCam.active;
            const cActive = !!(slot === 1 ? cloudData.cam1_active : cloudData.cam2_active) || cCam.active;
            const lPending = (lCam.client_state === 'page_loaded' || lCam.client_state === 'requesting_camera');
            const cPending = (cCam.client_state === 'page_loaded' || cCam.client_state === 'requesting_camera');

            if (lActive) {
                bridgeState.camSourceServer[slot] = 'local';
                mergedCameras[key] = lCam;
            } else if (cActive) {
                bridgeState.camSourceServer[slot] = 'cloud';
                mergedCameras[key] = cCam;
            } else if (lPending && !cPending) {
                bridgeState.camSourceServer[slot] = 'local';
                mergedCameras[key] = lCam;
            } else if (cPending && !lPending) {
                bridgeState.camSourceServer[slot] = 'cloud';
                mergedCameras[key] = cCam;
            } else {
                bridgeState.camSourceServer[slot] = (window.__CAMERA_NETWORK_MODE__ === 'local' || window.__CAMERA_NETWORK_MODE__ === 'pc_direct') ? 'local' : 'cloud';
                mergedCameras[key] = (bridgeState.camSourceServer[slot] === 'local') ? lCam : cCam;
            }
        });

        merged.cameras = mergedCameras;
        merged.cam1_active = !!(localData.cam1_active || cloudData.cam1_active);
        merged.cam2_active = !!(localData.cam2_active || cloudData.cam2_active);
        merged.camera_active = !!(localData.camera_active || cloudData.camera_active || merged.cam1_active || merged.cam2_active);
        merged.frame_seq = Math.max(Number(localData.frame_seq || 0), Number(cloudData.frame_seq || 0));

        return new Response(JSON.stringify(merged), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
        });
    }

    function getBridgeCsrfToken(initHeaders) {
        try {
            if (initHeaders) {
                const h = new Headers(initHeaders);
                const tok = h.get('X-CSRF-Token') || h.get('x-csrf-token');
                if (tok) return tok.trim();
            }
        } catch (e) {}
        if (window.StudioCommon && typeof window.StudioCommon.getCsrfToken === 'function') {
            const tok = window.StudioCommon.getCsrfToken();
            if (tok) return String(tok).trim();
        }
        if (typeof window.__CSRF_TOKEN__ === 'string' && window.__CSRF_TOKEN__) {
            return window.__CSRF_TOKEN__.trim();
        }
        const meta = document.querySelector('meta[name="csrf-token"]');
        if (meta) return String(meta.getAttribute('content') || '').trim();
        return '';
    }

    function postCloudChatSync(cloudPath, payload, initHeaders) {
        const hdrs = { 'Content-Type': 'application/json' };
        const csrf = getBridgeCsrfToken(initHeaders);
        if (csrf) hdrs['X-CSRF-Token'] = csrf;
        const opts = { method: 'POST', headers: hdrs };
        if (payload !== undefined) opts.body = JSON.stringify(payload);
        nativeFetch(withObsBase(cloudPath), opts).catch(() => {});
    }

    function parseJsonBodyObject(init) {
        if (!init || typeof init.body !== 'string' || !init.body.trim()) return null;
        try {
            const obj = JSON.parse(init.body);
            if (obj && typeof obj === 'object' && !Array.isArray(obj)) {
                return obj;
            }
        } catch (e) {}
        return null;
    }

    function buildLocalRtmpInit(relPath, init) {
        const methodUpper = String((init && init.method) || 'GET').toUpperCase();
        if (methodUpper !== 'POST') return init;
        const cleanPath = String(relPath || '').split('?')[0];
        if (!cleanPath.endsWith('/rtmp/start')) return init;
        const parsedBody = parseJsonBodyObject(init);
        if (!parsedBody) return init;
        const nextBody = Object.assign({}, parsedBody, { skip_chat_poller: true });
        return Object.assign({}, init || {}, { body: JSON.stringify(nextBody) });
    }

    function triggerCloudChatSyncForLocalRtmp(relPath, init) {
        const methodUpper = String((init && init.method) || 'GET').toUpperCase();
        if (methodUpper !== 'POST') return;

        const cleanPath = String(relPath || '').split('?')[0];
        const initHeaders = init && init.headers;
        const parsedBody = parseJsonBodyObject(init);

        if (cleanPath === '/api/youtube/rtmp/start') {
            const ytCh = String((parsedBody && parsedBody.channel_input) || '').trim();
            if (ytCh) {
                postCloudChatSync('/api/youtube/config', { channel_input: ytCh }, initHeaders);
                postCloudChatSync('/api/youtube/chat/connect', { channel_input: ytCh }, initHeaders);
            }
        } else if (cleanPath === '/api/tiktok/rtmp/start') {
            const ttCh = String((parsedBody && parsedBody.channel_input) || '').trim();
            if (ttCh) {
                postCloudChatSync('/api/tiktok/chat/connect', { channel_input: ttCh }, initHeaders);
            }
        } else if (cleanPath === '/api/instagram/rtmp/start') {
            const igCh = String((parsedBody && parsedBody.channel_input) || '').trim();
            if (igCh) {
                postCloudChatSync('/api/instagram/chat/connect', { channel_input: igCh }, initHeaders);
            }
        } else if (cleanPath === '/api/simulcast/rtmp/start') {
            const ytCh = String((parsedBody && parsedBody.yt_channel_input) || '').trim();
            const ttCh = String((parsedBody && parsedBody.tt_channel_input) || '').trim();
            const igCh = String((parsedBody && parsedBody.ig_channel_input) || '').trim();
            if (ytCh) {
                postCloudChatSync('/api/youtube/config', { channel_input: ytCh }, initHeaders);
                postCloudChatSync('/api/youtube/chat/connect', { channel_input: ytCh }, initHeaders);
            }
            if (ttCh) {
                postCloudChatSync('/api/tiktok/chat/connect', { channel_input: ttCh }, initHeaders);
            }
            if (igCh) {
                postCloudChatSync('/api/instagram/chat/connect', { channel_input: igCh }, initHeaders);
            }
        } else if (cleanPath === '/api/youtube/rtmp/stop') {
            postCloudChatSync('/api/youtube/chat/disconnect', {}, initHeaders);
        } else if (cleanPath === '/api/tiktok/rtmp/stop') {
            postCloudChatSync('/api/tiktok/chat/disconnect', {}, initHeaders);
        } else if (cleanPath === '/api/instagram/rtmp/stop') {
            postCloudChatSync('/api/instagram/chat/disconnect', {}, initHeaders);
        } else if (cleanPath === '/api/simulcast/rtmp/stop') {
            postCloudChatSync('/api/youtube/chat/disconnect', {}, initHeaders);
            postCloudChatSync('/api/tiktok/chat/disconnect', {}, initHeaders);
            postCloudChatSync('/api/instagram/chat/disconnect', {}, initHeaders);
        }
    }

    async function fetchMergedYouTubeStatus(relPath, init) {
        const cloudPromise = nativeFetchWithTimeout(withObsBase(relPath), init, 4500).then(r => r.ok ? r.json() : null).catch(() => null);
        if (!bridgeState.connected) {
            const cloudData = await cloudPromise;
            return new Response(JSON.stringify(cloudData || { status: 'error' }), {
                status: cloudData ? 200 : 502,
                headers: { 'Content-Type': 'application/json' },
            });
        }

        const localUrl = buildLocalAgentUrl(relPath);
        const statusHdrs = new Headers();
        applyLocalBridgeHeaders(statusHdrs);
        const localPromise = nativeFetchWithTimeout(localUrl, {
            method: 'GET',
            mode: 'cors',
            headers: statusHdrs,
        }, 1200).then(r => r.ok ? r.json() : null).catch(() => null);

        const [cloudData, localData] = await Promise.all([cloudPromise, localPromise]);
        if (localData && !cloudData) {
            return new Response(JSON.stringify(localData), {
                status: 200,
                headers: { 'Content-Type': 'application/json' },
            });
        }
        if (cloudData && !localData) {
            return new Response(JSON.stringify(cloudData), {
                status: 200,
                headers: { 'Content-Type': 'application/json' },
            });
        }
        if (!localData && !cloudData) {
            return new Response(JSON.stringify({ status: 'error' }), {
                status: 502,
                headers: { 'Content-Type': 'application/json' },
            });
        }

        const pickRtmp = (key) => {
            const l = localData[key];
            const c = cloudData[key];
            if ((l && l.active) || !(c && c.active)) return l || c;
            return c;
        };
        const pickChat = (key) => {
            const c = cloudData[key];
            const l = localData[key];
            if ((c && c.active) || !(l && l.active)) return c || l;
            return l;
        };

        const mergedRtmp = pickRtmp('rtmp');
        const mergedTtRtmp = pickRtmp('tiktok_rtmp');
        const mergedIgRtmp = pickRtmp('instagram_rtmp');
        const rawMergedChat = pickChat('chat');
        const mergedChat = rawMergedChat ? Object.assign({}, rawMergedChat) : rawMergedChat;
        const localVid = (localData.chat && localData.chat.video_id)
            || (localData.video_diagnostics && localData.video_diagnostics.stage5_youtube_server && localData.video_diagnostics.stage5_youtube_server.video_id)
            || '';
        if (mergedChat && !mergedChat.video_id && localVid) {
            mergedChat.video_id = localVid;
        }

        const cloudRev = Number(cloudData.overlay_rev || 0);
        const localRev = Number(localData.overlay_rev || 0);
        const merged = Object.assign({}, cloudData, {
            rtmp: mergedRtmp,
            tiktok_rtmp: mergedTtRtmp,
            instagram_rtmp: mergedIgRtmp,
            video_diagnostics: localData.video_diagnostics || cloudData.video_diagnostics,
            audio_diagnostics: localData.audio_diagnostics || cloudData.audio_diagnostics,
            chat: mergedChat,
            tiktok_chat: pickChat('tiktok_chat'),
            instagram_chat: pickChat('instagram_chat'),
            simulcast_bridge: cloudData.simulcast_bridge || localData.simulcast_bridge,
            broadcast_reset_seq: (cloudData.broadcast_reset_seq !== undefined) ? cloudData.broadcast_reset_seq : localData.broadcast_reset_seq,
            overlay_rev: Math.max(cloudRev, localRev),
            overlay_owner_client_id: localRev >= cloudRev
                ? (localData.overlay_owner_client_id || cloudData.overlay_owner_client_id || '')
                : (cloudData.overlay_owner_client_id || localData.overlay_owner_client_id || ''),
            overlay_visibility: cloudData.overlay_visibility || localData.overlay_visibility,
        });
        merged.broadcast_active = Boolean(
            (localData && localData.broadcast_active)
            || (cloudData && cloudData.broadcast_active)
            || (merged.rtmp && merged.rtmp.active)
            || (merged.tiktok_rtmp && merged.tiktok_rtmp.active)
            || (merged.instagram_rtmp && merged.instagram_rtmp.active)
        );

        return new Response(JSON.stringify(merged), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
        });
    }

    // 4. window.fetch 인터셉터
    window.fetch = async function (input, init) {
        const urlStr = typeof input === 'string' ? input : (input && input.url ? input.url : String(input));
        const method = (init && init.method) ? init.method : (input && input.method ? input.method : 'GET');
        const relPath = extractRelativeApiPath(urlStr);

        if (isRemoteCloudHost && relPath) {
            // (0) /api/camera/host-info 는 로컬 에이전트 + 클라우드 서버 상태를 병합하여 반환
            if (relPath.startsWith('/api/camera/host-info') && String(method).toUpperCase() === 'GET') {
                return fetchMergedCameraHostInfo(relPath, init);
            }

            // (0-b) /api/youtube/status 는 RTMP/진단은 로컬 에이전트 우선, 채팅/브릿지는 클라우드 서버 우선으로 병합
            if (relPath.startsWith('/api/youtube/status') && String(method).toUpperCase() === 'GET') {
                return fetchMergedYouTubeStatus(relPath, init);
            }

            // (A) 오디오·FFmpeg RTMP 요청은 로컬 에이전트 연결 시 127.0.0.1:5000으로 직결
            //     로컬 에이전트가 401/403/404 또는 네트워크 오류를 반환하면 클라우드 서버로 자동 폴백
            if (isLocalAgentExclusivePath(relPath)) {
                if (bridgeState.connected) {
                    const effectiveInit = buildLocalRtmpInit(relPath, init);
                    const targetLocalUrl = buildLocalAgentUrl(relPath);
                    const nextInit = Object.assign({}, effectiveInit || {});
                    const hdrs = new Headers(nextInit.headers || {});
                    applyLocalBridgeHeaders(hdrs);
                    nextInit.headers = hdrs;
                    nextInit.mode = 'cors';
                    try {
                        const localRes = await nativeFetchWithTimeout(targetLocalUrl, nextInit, 3500);
                        if (localRes && localRes.ok) {
                            triggerCloudChatSyncForLocalRtmp(relPath, init);
                            return localRes;
                        }
                        if (localRes && (localRes.status === 401 || localRes.status === 403 || localRes.status === 404)) {
                            const fallbackInput = (typeof input === 'string') ? withObsBase(input) : input;
                            return nativeFetch(fallbackInput, init);
                        }
                        return localRes;
                    } catch (err) {
                        const fallbackInput = (typeof input === 'string') ? withObsBase(input) : input;
                        return nativeFetch(fallbackInput, init);
                    }
                }
            }

            // (B) 상품 핀 고정·자막·카메라 스위처 변경 시 클라우드 서버에 저장하면서 로컬 에이전트에도 비동기 미러링
            if (bridgeState.connected && isDualMirrorStatePath(relPath, method)) {
                try {
                    const mirrorUrl = buildLocalAgentUrl(relPath);
                    const mirrorInit = Object.assign({}, init || {});
                    const hdrs = new Headers(mirrorInit.headers || {});
                    hdrs.set('X-Local-Agent-Bridge', '1');
                    mirrorInit.headers = hdrs;
                    mirrorInit.mode = 'cors';
                    nativeFetchWithTimeout(mirrorUrl, mirrorInit, 2000).catch(() => {});
                } catch (e) {}
            }
        }

        if (typeof input === 'string') {
            input = withObsBase(input);
        }
        return nativeFetch(input, init);
    };

    // 5. 로컬 에이전트 헬스체크 폴링 (127.0.0.1:5000 -> 폴백 5443)
    let healthPollTimer = null;

    function stopHealthKeepAlivePoll() {
        if (healthPollTimer !== null) {
            clearInterval(healthPollTimer);
            healthPollTimer = null;
        }
    }

    function startHealthKeepAlivePoll() {
        if (healthPollTimer !== null) return;
        healthPollTimer = setInterval(async () => {
            const ok = await checkLocalAgentHealth();
            if (isRemoteCloudHost && !ok) {
                stopHealthKeepAlivePoll();
            }
        }, 3500);
    }

    async function checkLocalAgentHealth() {
        if (!isRemoteCloudHost) {
            bridgeState.cloudBridgeActive = false;
            try {
                const res = await nativeFetch(withObsBase('/api/agent/health'), {
                    headers: { 'X-Local-Agent-Bridge': '1' },
                });
                if (res.ok) {
                    bridgeState.health = await res.json();
                    bridgeState.connected = true;
                }
            } catch (e) {}
            bridgeState.lastCheckTs = Date.now();
            updateHeaderAgentBadgeUI();
            return true;
        }

        bridgeState.cloudBridgeActive = false;

        // 비보안 HTTP(http://49.50.132.140:5000) 접속 시 크롬 PNA 정책이 127.0.0.1 직접 호출을 차단하므로
        // 서버 간 역방향 브릿지(/api/agent/bridge-sync) 상태를 우선 확인하여 불필요한 127.0.0.1:5443 TLS 실패 소켓 생성을 방지
        if (window.location.protocol === 'http:' && isRemoteCloudHost) {
            try {
                const rInfo = await nativeFetchWithTimeout(withObsBase('/api/camera/host-info'), {}, 2500);
                if (rInfo.ok) {
                    const dInfo = await rInfo.json();
                    if (dInfo && dInfo.local_bridge_connected && dInfo.local_ip) {
                        bridgeState.cloudBridgeActive = true;
                        bridgeState.connected = false;
                        bridgeState.lastCheckTs = Date.now();
                        bridgeState.health = {
                            status: 'ok',
                            local_ip: dInfo.local_ip,
                            pc_ip: dInfo.pc_ip || dInfo.local_ip,
                            https_port: dInfo.https_port || 5443,
                            ffmpeg_available: true,
                        };
                        updateHeaderAgentBadgeUI();
                        return true;
                    }
                }
            } catch (e) {}
            bridgeState.cloudBridgeActive = false;
        }

        const baseCandidates = window.location.protocol === 'http:'
            ? [
                LOCAL_AGENT_HTTP,
                'http://127.0.0.1:5150',
                'http://127.0.0.1:5151',
                'http://127.0.0.1:5152',
                'http://127.0.0.1:5153',
                'http://127.0.0.1:5154',
            ]
            : [
                LOCAL_AGENT_HTTP,
                'http://127.0.0.1:5150',
                'http://127.0.0.1:5151',
                'http://127.0.0.1:5152',
                'http://127.0.0.1:5153',
                'http://127.0.0.1:5154',
                LOCAL_AGENT_HTTPS,
                'https://127.0.0.1:5543',
            ];
        const candidates = [];
        if (bridgeState.agentBaseUrl && baseCandidates.includes(bridgeState.agentBaseUrl)) {
            candidates.push(bridgeState.agentBaseUrl);
        }
        for (const c of baseCandidates) {
            if (!candidates.includes(c)) candidates.push(c);
        }
        for (const base of candidates) {
            try {
                const res = await nativeFetchWithTimeout(`${base}/api/agent/health?agent_bridge=1`, {
                    method: 'GET',
                    mode: 'cors',
                }, 500);
                if (res && res.ok) {
                    const data = await res.json();
                    const isRealAgent = Boolean(data && (data.service === 'live_bridge_agent' || (data.status === 'ok' && data.local_ip)));
                    if (isRealAgent) {
                        bridgeState.connected = true;
                        bridgeState.cloudBridgeActive = false;
                        bridgeState.agentBaseUrl = base;
                        bridgeState.health = data;
                        bridgeState.lastCheckTs = Date.now();
                        updateHeaderAgentBadgeUI();
                        return true;
                    }
                }
            } catch (err) {}
        }

        bridgeState.connected = false;
        bridgeState.cloudBridgeActive = false;
        bridgeState.lastCheckTs = Date.now();
        stopHealthKeepAlivePoll();
        updateHeaderAgentBadgeUI();
        return false;
    }

    // 6. 스튜디오 상단 헤더 배지 & 원클릭 실행 모달 UI 렌더링
    let activeProtocolPollTimer = null;
    let activeProtocolPollToken = 0;
    let protocolPollInFlight = false;
    let healthRecheckInFlight = false;

    function formatLastCheckTime(ts) {
        if (!ts || Number(ts) <= 0) return '미확인';
        try {
            return new Date(ts).toLocaleTimeString('ko-KR');
        } catch (e) {
            return new Date(ts).toLocaleTimeString();
        }
    }

    function setModalActionHint(html, tone) {
        if (typeof document === 'undefined' || typeof document.getElementById !== 'function') return;
        const hintEl = document.getElementById('localAgentModalActionHint');
        if (!hintEl) return;
        if (!html) {
            hintEl.innerHTML = '';
            if (hintEl.style) hintEl.style.display = 'none';
            return;
        }
        hintEl.innerHTML = html;
        if (hintEl.style) {
            hintEl.style.display = 'block';
            if (tone === 'warn') {
                hintEl.style.background = '#fff7ed';
                hintEl.style.borderColor = '#fb923c';
                hintEl.style.color = '#9a3412';
            } else if (tone === 'success') {
                hintEl.style.background = '#ecfdf5';
                hintEl.style.borderColor = '#10b981';
                hintEl.style.color = '#065f46';
            } else {
                hintEl.style.background = '#eff6ff';
                hintEl.style.borderColor = '#60a5fa';
                hintEl.style.color = '#1e40af';
            }
        }
    }

    function setTriggerProtocolBtnBusy(isBusy) {
        if (typeof document === 'undefined' || typeof document.getElementById !== 'function') return;
        const btn = document.getElementById('btnTriggerLocalAgentProtocol');
        if (!btn) return;
        if (!btn.dataset) btn.dataset = {};
        if (isBusy) {
            if (!btn.dataset.origHtml) {
                btn.dataset.origHtml = btn.innerHTML || '🚀 로컬 에이전트 원클릭 실행 (golabang-agent://)';
            }
            btn.innerHTML = '⏳ 에이전트 연결 대기 중...';
            if (typeof btn.setAttribute === 'function') btn.setAttribute('aria-busy', 'true');
        } else {
            if (btn.dataset.origHtml) {
                btn.innerHTML = btn.dataset.origHtml;
            }
            if (typeof btn.removeAttribute === 'function') btn.removeAttribute('aria-busy');
        }
    }

    function stopProtocolPoll(opts) {
        const restoreBtn = !opts || opts.restoreBtn !== false;
        activeProtocolPollToken += 1;
        if (activeProtocolPollTimer !== null) {
            clearInterval(activeProtocolPollTimer);
            activeProtocolPollTimer = null;
        }
        protocolPollInFlight = false;
        if (restoreBtn) {
            setTriggerProtocolBtnBusy(false);
        }
    }

    function updateHeaderAgentBadgeUI() {
        if (typeof document === 'undefined' || typeof document.getElementById !== 'function') return;
        const btn = document.getElementById('btnLocalAgentZeroTrafficBadge');
        const modalStatus = document.getElementById('localAgentModalStatusBox');
        const lastCheckText = formatLastCheckTime(bridgeState.lastCheckTs);

        if (btn) {
            if (bridgeState.connected || bridgeState.cloudBridgeActive) {
                const ipTxt = (bridgeState.health && bridgeState.health.local_ip) ? ` · ${escapeHtml(bridgeState.health.local_ip)}` : '';
                if (btn.style) {
                    btn.style.background = '#ecfdf5';
                    btn.style.borderColor = '#10b981';
                    btn.style.color = '#047857';
                }
                btn.innerHTML = `<span class="agent-badge-short">🟢 로컬 직결</span><span class="header-badge-text-full"> (서버트래픽 0B${ipTxt})</span>`;
                btn.title = `로컬 PC 에이전트 연결됨 · 서버 영상트래픽 0B${(bridgeState.health && bridgeState.health.local_ip) ? ' · ' + bridgeState.health.local_ip : ''}`;
            } else {
                if (btn.style) {
                    btn.style.background = '#fff1f2';
                    btn.style.borderColor = '#f43f5e';
                    btn.style.color = '#be123c';
                }
                btn.innerHTML = `<span class="agent-badge-short">🚀 로컬 에이전트</span><span class="header-badge-text-full"> 실행 (트래픽 0원)</span>`;
                btn.title = '로컬 PC 에이전트 실행 (서버 영상트래픽 0원) · 클릭하여 연결 상태 확인';
            }
        }
        if (modalStatus) {
            if (bridgeState.connected || bridgeState.cloudBridgeActive) {
                const h = bridgeState.health || {};
                const connModeLabel = bridgeState.connected
                    ? `127.0.0.1:5000 직결 (${escapeHtml(bridgeState.agentBaseUrl)})`
                    : '클라우드 역방향 브릿지';
                if (modalStatus.style) {
                    modalStatus.style.background = '#ecfdf5';
                    modalStatus.style.borderColor = '#10b981';
                    modalStatus.style.color = '#065f46';
                }
                modalStatus.innerHTML = `
                    <div style="font-weight:900; font-size:0.92rem;">✅ 로컬 PC 에이전트 연결 완료 · <span>${connModeLabel}</span></div>
                    <div style="font-size:0.8rem; margin-top:4px;">
                        • 연결 방식: <strong>${connModeLabel}</strong> · 마지막 확인: <strong>${escapeHtml(lastCheckText)}</strong><br>
                        • 로컬 Wi-Fi 카메라 IP: <strong>${escapeHtml(h.local_ip || '127.0.0.1')}:${escapeHtml(h.https_port || 5443)}</strong><br>
                        • FFmpeg 인코더: <strong>${h.ffmpeg_available ? '정상 감지됨' : '확인 필요'}</strong> · 클라우드 서버 영상 트래픽: <strong>0 Byte</strong>
                    </div>
                `;
            } else {
                if (modalStatus.style) {
                    modalStatus.style.background = '#fffbeb';
                    modalStatus.style.borderColor = '#f59e0b';
                    modalStatus.style.color = '#92400e';
                }
                modalStatus.innerHTML = `
                    <div style="font-weight:900; font-size:0.92rem;">⚠️ 현재 방송자 PC의 로컬 에이전트(127.0.0.1:5000)가 실행되지 않았습니다.</div>
                    <div style="font-size:0.8rem; margin-top:4px;">
                        • 마지막 확인 시각: <strong>${escapeHtml(lastCheckText)}</strong><br>
                        • 조치 1 (최초 1회 프로토콜 등록): PC에서 <code>local_agent_setup.bat</code> 또는 <code>register_agent_protocol.bat</code> 실행<br>
                        • 조치 2 (에이전트 실행): <code>start_local_agent.bat</code> 실행 또는 아래 <strong>[🚀 로컬 에이전트 원클릭 실행]</strong> 버튼 클릭
                    </div>
                `;
            }
        }
    }

    function ensureLocalAgentModalMounted() {
        if (typeof document === 'undefined') return;
        if (typeof document.getElementById === 'function' && document.getElementById('localAgentZeroTrafficModal')) return;
        if (typeof document.createElement !== 'function' || !document.body) return;
        const modal = document.createElement('div');
        modal.id = 'localAgentZeroTrafficModal';
        modal.className = 'session-modal-backdrop';
        modal.style.display = 'none';
        modal.onclick = function (e) {
            if (e.target === modal) window.closeLocalAgentZeroTrafficModal();
        };
        modal.innerHTML = `
            <div class="session-modal-card" style="width:100%; max-width:560px; padding:24px; gap:16px; background:#ffffff; color:#0f172a; border:1px solid #cbd5e1;">
                <div style="display:flex; justify-content:space-between; align-items:center;">
                    <h3 style="font-size:1.12rem; font-weight:900; color:#0f172a; display:flex; align-items:center; gap:8px;">
                        <span>💻 서버 영상 트래픽 0원 — 로컬 PC 에이전트 연결</span>
                    </h3>
                    <button type="button" onclick="closeLocalAgentZeroTrafficModal()" style="background:#f1f5f9; border:1px solid #cbd5e1; color:#334155; padding:4px 10px; border-radius:8px; font-weight:800; cursor:pointer;">✕ 닫기</button>
                </div>

                <div id="localAgentModalStatusBox" style="padding:12px 14px; border-radius:12px; border:1.5px solid #cbd5e1; font-size:0.85rem; line-height:1.5;"></div>

                <div id="localAgentModalActionHint" style="display:none; padding:10px 12px; border-radius:10px; border:1px solid #cbd5e1; background:#f8fafc; font-size:0.82rem; line-height:1.5; color:#334155;"></div>

                <div style="background:#f8fafc; border:1px solid #e2e8f0; border-radius:12px; padding:14px; font-size:0.82rem; color:#334155; line-height:1.6;">
                    <div style="font-weight:900; color:#0f172a; margin-bottom:6px;">💡 왜 로컬 에이전트를 연결하나요?</div>
                    1. <strong>서버 영상 트래픽 0원</strong>: 스마트폰 무선 카메라 수신과 유튜브·틱톡·인스타 FFmpeg 인코딩을 내 PC(<code>127.0.0.1:5000</code>)에서 직접 처리하여 클라우드 서버(<code>49.50.132.140</code>) 영상 트래픽이 <strong>0 Byte</strong>가 됩니다.<br>
                    2. <strong>초저지연 로컬 Wi-Fi 카메라</strong>: 스마트폰 QR 스캔 시 공유기 내부 Wi-Fi(<code>192.168.x.x:5443</code>)로 직결되어 끊김이 없습니다.<br>
                    3. <strong>최초 1회 프로토콜 등록</strong>: 방송자 PC의 프로젝트 폴더에서 <code>local_agent_setup.bat</code> 또는 <code>register_agent_protocol.bat</code>를 1회 실행해 두면, 앞으로 웹에서 아래 버튼 클릭 한 번으로 자동 실행됩니다.
                </div>

                <div style="display:flex; gap:8px; flex-wrap:wrap;">
                    <a id="btnTriggerLocalAgentProtocol" href="golabang-agent://start" onclick="onTriggerLocalAgentProtocol()" style="flex:1; text-align:center; background:#2563eb; color:#ffffff; font-weight:900; font-size:0.9rem; padding:12px 16px; border-radius:10px; text-decoration:none; box-shadow:0 4px 12px rgba(37,99,235,0.25);">
                        🚀 로컬 에이전트 원클릭 실행 (golabang-agent://)
                    </a>
                    <button type="button" id="btnRecheckLocalAgentHealth" onclick="checkLocalAgentHealthNow()" style="background:#f1f5f9; border:1px solid #cbd5e1; color:#0f172a; font-weight:800; font-size:0.85rem; padding:12px 14px; border-radius:10px; cursor:pointer;">
                        🔄 연결 상태 다시 확인
                    </button>
                </div>
            </div>
        `;
        document.body.appendChild(modal);
    }

    window.openLocalAgentZeroTrafficModal = function () {
        ensureLocalAgentModalMounted();
        updateHeaderAgentBadgeUI();
        if (bridgeState.connected || bridgeState.cloudBridgeActive) {
            setModalActionHint('', 'success');
        }
        const m = (typeof document !== 'undefined' && typeof document.getElementById === 'function')
            ? document.getElementById('localAgentZeroTrafficModal')
            : null;
        if (m && m.style) m.style.display = 'flex';
    };

    window.closeLocalAgentZeroTrafficModal = function () {
        stopProtocolPoll({ restoreBtn: true });
        if (typeof document === 'undefined' || typeof document.getElementById !== 'function') return;
        const m = document.getElementById('localAgentZeroTrafficModal');
        if (m && m.style) m.style.display = 'none';
    };

    window.checkLocalAgentHealthNow = async function () {
        if (healthRecheckInFlight) return;
        healthRecheckInFlight = true;
        const recheckBtn = (typeof document !== 'undefined' && typeof document.getElementById === 'function')
            ? document.getElementById('btnRecheckLocalAgentHealth')
            : null;
        if (recheckBtn) {
            if (!recheckBtn.dataset) recheckBtn.dataset = {};
            if (!recheckBtn.dataset.origHtml) {
                recheckBtn.dataset.origHtml = recheckBtn.innerHTML || '🔄 연결 상태 다시 확인';
            }
            recheckBtn.disabled = true;
            recheckBtn.innerHTML = '⏳ 확인 중...';
        }
        try {
            const ok = await checkLocalAgentHealth();
            if (ok && (bridgeState.connected || bridgeState.cloudBridgeActive)) {
                startHealthKeepAlivePoll();
                updateHeaderAgentBadgeUI();
                setModalActionHint('', 'success');
                if (bridgeState.connected) {
                    notifyToast('🟢 로컬 PC 에이전트(127.0.0.1:5000)와 직결되었습니다! (서버 영상트래픽 0B)');
                } else {
                    notifyToast('🟢 클라우드 역방향 브릿지로 로컬 에이전트가 연결되었습니다! (서버 영상트래픽 0B)');
                }
            } else {
                updateHeaderAgentBadgeUI();
                setModalActionHint(
                    `<strong>⚠️ 로컬 PC 에이전트 연결이 확인되지 않았습니다.</strong><br>` +
                    `• 1단계: <code>local_agent_setup.bat</code> 또는 <code>register_agent_protocol.bat</code> 1회 등록<br>` +
                    `• 2단계: <code>start_local_agent.bat</code> 실행 후 다시 확인`,
                    'warn'
                );
                notifyToast('⚠️ 로컬 PC 에이전트 연결이 확인되지 않았습니다. 에이전트 실행 상태를 확인해 주세요.');
            }
        } finally {
            healthRecheckInFlight = false;
            if (recheckBtn) {
                recheckBtn.disabled = false;
                if (recheckBtn.dataset && recheckBtn.dataset.origHtml) {
                    recheckBtn.innerHTML = recheckBtn.dataset.origHtml;
                }
            }
        }
    };

    window.onTriggerLocalAgentProtocol = function () {
        stopProtocolPoll({ restoreBtn: false });
        const myToken = activeProtocolPollToken;
        setTriggerProtocolBtnBusy(true);
        notifyToast('🚀 로컬 PC 에이전트 실행을 요청했습니다. 연결 확인 중...');
        setModalActionHint('⏳ 에이전트 연결 대기 중... (0/10) — 브라우저 상단 팝업에서 <strong>golabang-agent</strong> 열기를 허용해 주세요.', 'info');

        let tries = 0;
        activeProtocolPollTimer = setInterval(async () => {
            if (myToken !== activeProtocolPollToken || protocolPollInFlight) return;
            protocolPollInFlight = true;
            tries += 1;
            setModalActionHint(`⏳ 에이전트 연결 대기 중... (${tries}/10)`, 'info');
            try {
                const ok = await checkLocalAgentHealth();
                if (myToken !== activeProtocolPollToken) return;
                if (ok) {
                    stopProtocolPoll({ restoreBtn: true });
                    startHealthKeepAlivePoll();
                    updateHeaderAgentBadgeUI();
                    setModalActionHint('', 'success');
                    window.closeLocalAgentZeroTrafficModal();
                    notifyToast('🟢 로컬 PC 에이전트 연결이 완료되었습니다! (서버 영상트래픽 0B)');
                } else if (tries >= 10) {
                    stopProtocolPoll({ restoreBtn: true });
                    setModalActionHint(
                        `<strong>⚠️ 10회 확인 동안 로컬 에이전트 응답이 없습니다.</strong><br>` +
                        `• 원인: <code>golabang-agent://</code> 프로토콜 미등록 또는 PC 에이전트 미실행 상태일 수 있습니다.<br>` +
                        `• 해결: PC에서 <code>local_agent_setup.bat</code> 또는 <code>register_agent_protocol.bat</code> 1회 등록 → <code>start_local_agent.bat</code> 실행 후 다시 시도해 주세요.`,
                        'warn'
                    );
                    notifyToast('⚠️ 로컬 에이전트 응답이 없습니다. PC에서 프로토콜 등록 또는 start_local_agent.bat 실행을 확인해 주세요.');
                }
            } finally {
                if (myToken === activeProtocolPollToken) {
                    protocolPollInFlight = false;
                }
            }
        }, 1200);
    };

    if (typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
        document.addEventListener('DOMContentLoaded', async () => {
            ensureLocalAgentModalMounted();
            const ok = await checkLocalAgentHealth();
            if (!isRemoteCloudHost || ok) {
                startHealthKeepAlivePoll();
            }
        });
    }
})();
