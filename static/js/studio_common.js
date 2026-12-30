/**
 * Live Bridge — Root Studio & Admin Shared Client Utilities (window.StudioCommon)
 * Consolidates HTML escaping, CSRF lookup, tenant-aware OBS URL resolution,
 * safe JSON fetch/dataset parsing, chat HTML sanitization, order actions, QR modal,
 * broadcast popup launcher, and admin invite actions.
 */
(function (global) {
    'use strict';

    if (global.StudioCommon) return;

    function escapeHtml(str) {
        return String(str == null ? '' : str)
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#39;');
    }

    function getCsrfToken() {
        if (typeof global.__CSRF_TOKEN__ === 'string' && global.__CSRF_TOKEN__) {
            return global.__CSRF_TOKEN__.trim();
        }
        if (typeof global.__LIVE_OS_CSRF_TOKEN__ === 'string' && global.__LIVE_OS_CSRF_TOKEN__) {
            return global.__LIVE_OS_CSRF_TOKEN__.trim();
        }
        if (typeof document !== 'undefined') {
            var meta = document.querySelector('meta[name="csrf-token"]');
            if (meta) {
                return String(meta.getAttribute('content') || '').trim();
            }
        }
        return '';
    }

    function getObsBaseUrl() {
        if (typeof global.__OBS_BASE_URL__ === 'string' && global.__OBS_BASE_URL__) {
            return global.__OBS_BASE_URL__.replace(/\/+$/, '');
        }
        if (typeof document !== 'undefined') {
            var meta = document.querySelector('meta[name="obs-base-url"]');
            if (meta) {
                var c = String(meta.getAttribute('content') || '').trim().replace(/\/+$/, '');
                if (c) return c;
            }
        }
        var pathname = (global.location && global.location.pathname) ? String(global.location.pathname) : '';
        var m = pathname.match(/^\/([^/]+)\/obs(?:\/|$)/i);
        if (m && m[1] && m[1].toLowerCase() !== 'overlay') {
            return '/' + m[1] + '/obs';
        }
        return '';
    }

    function obsUrl(path) {
        var base = getObsBaseUrl();
        var raw = String(path || '');
        var cleanPath = raw.startsWith('/') ? raw : ('/' + raw);
        if (!base) return cleanPath;
        if (cleanPath === base || cleanPath.startsWith(base + '/')) return cleanPath;
        if (cleanPath.startsWith('/overlay/obs')) {
            return base + '/overlay' + cleanPath.slice('/overlay/obs'.length);
        }
        return base + cleanPath;
    }

    function parseDatasetJson(el, key, fallback) {
        if (!el || !el.dataset || !(key in el.dataset)) return fallback;
        var raw = el.dataset[key];
        if (raw == null || raw === '') return fallback;
        try {
            return JSON.parse(raw);
        } catch (e) {
            return fallback;
        }
    }

    async function studioFetchJson(url, options) {
        var opts = Object.assign({}, options || {});
        var headers = Object.assign({}, opts.headers || {});
        var method = String(opts.method || 'GET').toUpperCase();
        if (method !== 'GET' && method !== 'HEAD' && method !== 'OPTIONS') {
            var csrf = getCsrfToken();
            if (csrf && !headers['X-CSRF-Token'] && !headers['x-csrf-token']) {
                headers['X-CSRF-Token'] = csrf;
            }
        }
        opts.headers = headers;

        var res = await global.fetch(url, opts);
        var contentType = (res.headers && res.headers.get('content-type')) || '';
        var data = null;
        if (contentType.toLowerCase().indexOf('application/json') !== -1) {
            try {
                data = await res.json();
            } catch (e) {
                data = { status: 'error', message: '서버 응답 JSON 파싱 오류 (' + res.status + ')' };
            }
        } else {
            var text = '';
            try {
                text = await res.text();
            } catch (e2) {
                text = '';
            }
            if (text) {
                try {
                    data = JSON.parse(text);
                } catch (e3) {
                    var trimmed = text.trim();
                    data = {
                        status: 'error',
                        message: trimmed.charAt(0) === '<'
                            ? ('서버 오류 (' + res.status + ')')
                            : trimmed.slice(0, 200)
                    };
                }
            }
        }
        return {
            ok: res.ok,
            status: res.status,
            res: res,
            data: (data && typeof data === 'object') ? data : {}
        };
    }

    function parseSafeEmojiImgTag(attrStr) {
        if (!attrStr || typeof attrStr !== 'string') return null;
        var pos = 0;
        var len = attrStr.length;
        var attrs = {};
        var allowedAttrs = { src: true, alt: true, 'class': true, width: true, height: true, title: true };
        while (pos < len) {
            while (pos < len && /\s/.test(attrStr.charAt(pos))) pos++;
            if (pos >= len) break;
            var slice = attrStr.slice(pos);
            var m = slice.match(/^([a-zA-Z][a-zA-Z0-9_-]*)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([A-Za-z0-9_.:/-]+)))?/);
            if (!m) return null;
            var name = m[1].toLowerCase();
            if (/^on/i.test(name) || !allowedAttrs[name]) {
                return null;
            }
            var val = (m[2] !== undefined) ? m[2] : ((m[3] !== undefined) ? m[3] : (m[4] !== undefined ? m[4] : ''));
            attrs[name] = val;
            pos += m[0].length;
            if (pos < len && !/\s/.test(attrStr.charAt(pos))) {
                return null;
            }
        }
        var src = attrs.src || '';
        if (!src || src.indexOf('..') !== -1) return null;
        if (!/^\/static\/emojis\/[A-Za-z0-9_.-]+\.(png|gif|webp|jpg|jpeg)$/i.test(src)) {
            return null;
        }
        return '<img src="' + escapeHtml(src) + '" alt="' + escapeHtml(attrs.alt || '') + '" class="emoji-img">';
    }

    function renderChatHtml(raw) {
        if (raw == null || raw === '') return '';
        var str = String(raw);
        if (str.indexOf('<') === -1 && str.indexOf('>') === -1) {
            return escapeHtml(str);
        }
        var out = '';
        var lastIndex = 0;
        var imgRe = /<img\s+([^<>]*?)\s*\/?>/gi;
        var match;
        while ((match = imgRe.exec(str)) !== null) {
            if (match.index > lastIndex) {
                out += escapeHtml(str.slice(lastIndex, match.index));
            }
            var safeTag = parseSafeEmojiImgTag(match[1]);
            out += safeTag ? safeTag : escapeHtml(match[0]);
            lastIndex = imgRe.lastIndex;
        }
        if (lastIndex < str.length) {
            out += escapeHtml(str.slice(lastIndex));
        }
        return out;
    }

    function openBroadcastWindow(e, options) {
        var opts = options || {};
        if (opts.useMonitorLayout && global.LiveMonitorLayout && typeof global.LiveMonitorLayout.openBroadcastSingleWindow === 'function') {
            return global.LiveMonitorLayout.openBroadcastSingleWindow(e);
        }
        if (e) {
            if (typeof e.preventDefault === 'function') e.preventDefault();
            if (typeof e.stopPropagation === 'function') e.stopPropagation();
        }
        var width = opts.width || (global.screen && global.screen.availWidth) || 1920;
        var height = opts.height || (global.screen && global.screen.availHeight) || 1080;
        var left = opts.centered && global.screen ? Math.max(0, (global.screen.width - width) / 2) : 0;
        var top = opts.centered && global.screen ? Math.max(0, (global.screen.height - height) / 2) : 0;
        var target = opts.target || '_blank';
        var path = opts.path || '/broadcast?mode=window';
        var fullUrl = obsUrl(path);
        var features = 'width=' + width + ',height=' + height + ',left=' + left + ',top=' + top
            + ',menubar=no,toolbar=no,location=no,status=no,resizable=yes,scrollbars=yes';
        var win = global.open(fullUrl, target, features);
        if (win) {
            if (typeof win.focus === 'function') win.focus();
        } else {
            global.open(fullUrl, '_blank');
        }
        return win;
    }

    async function confirmOrder(orderId, btn, options) {
        var opts = options || {};
        var resetText = opts.resetText || (btn ? btn.innerText : '✅ 확인 및 차감');
        if (opts.confirmPrompt) {
            var msg = typeof opts.confirmPrompt === 'string'
                ? opts.confirmPrompt
                : ('주문 #' + orderId + '건을 확인하고 실시간 재고에서 수량을 차감하시겠습니까?');
            if (!global.confirm(msg)) return false;
        }
        if (btn) {
            btn.disabled = true;
            btn.innerText = opts.loadingText || '처리 중...';
        }
        try {
            var result = await studioFetchJson(obsUrl('/api/orders/confirm'), {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ order_id: Number(orderId) })
            });
            var data = result.data || {};
            if (result.ok && (data.status === 'ok' || data.success)) {
                if (typeof opts.onSuccess === 'function') {
                    opts.onSuccess(data, orderId, btn);
                }
                return true;
            }
            if (typeof opts.onError === 'function') {
                opts.onError(data.message || '확인 실패', data, btn, resetText);
            } else {
                global.alert('승인 실패: ' + (data.message || '알 수 없는 오류'));
                if (btn) {
                    btn.disabled = false;
                    btn.innerText = resetText;
                }
            }
            return false;
        } catch (err) {
            if (typeof opts.onError === 'function') {
                opts.onError(err && err.message ? err.message : '서버 통신 오류', null, btn, resetText);
            } else {
                global.alert('서버 통신 오류: ' + (err && err.message ? err.message : ''));
                if (btn) {
                    btn.disabled = false;
                    btn.innerText = resetText;
                }
            }
            return false;
        }
    }

    async function rejectOrder(orderId, btn, options) {
        var opts = options || {};
        var promptMsg = opts.confirmPrompt || ('주문 #' + orderId + '건을 반려(취소)하시겠습니까?\n(재고는 차감되지 않습니다)');
        if (!global.confirm(promptMsg)) return false;
        var resetText = opts.resetText || (btn ? btn.innerText : '❌ 반려');
        if (btn && opts.loadingText) {
            btn.disabled = true;
            btn.innerText = opts.loadingText;
        }
        try {
            var result = await studioFetchJson(obsUrl('/api/orders/reject'), {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ order_id: Number(orderId) })
            });
            var data = result.data || {};
            if (result.ok && (data.status === 'ok' || data.success)) {
                if (typeof opts.onSuccess === 'function') {
                    opts.onSuccess(data, orderId, btn);
                }
                return true;
            }
            if (typeof opts.onError === 'function') {
                opts.onError(data.message || '반려 실패', data, btn, resetText);
            } else {
                global.alert('반려 실패: ' + (data.message || '알 수 없는 오류'));
                if (btn) {
                    btn.disabled = false;
                    btn.innerText = resetText;
                }
            }
            return false;
        } catch (err) {
            if (typeof opts.onError === 'function') {
                opts.onError(err && err.message ? err.message : '서버 통신 오류', null, btn, resetText);
            } else {
                global.alert('오류: ' + (err && err.message ? err.message : ''));
                if (btn) {
                    btn.disabled = false;
                    btn.innerText = resetText;
                }
            }
            return false;
        }
    }

    async function openQrModal(options) {
        var opts = options || {};
        var endpoint = opts.endpoint || obsUrl('/api/camera/host-info');
        try {
            var result = await studioFetchJson(endpoint);
            if (!result.ok) return null;
            var data = result.data || {};
            var urlEl = document.getElementById(opts.urlId || 'qrUrl');
            var imgEl = document.getElementById(opts.imgId || 'qrImg');
            var modalEl = document.getElementById(opts.modalId || 'qrModal');
            if (urlEl && data.cam_url) urlEl.innerText = data.cam_url;
            if (imgEl && data.cam_url) {
                imgEl.src = 'https://api.qrserver.com/v1/create-qr-code/?size=250x250&data=' + encodeURIComponent(data.cam_url);
            }
            if (modalEl) modalEl.style.display = 'flex';
            return data;
        } catch (e) {
            console.warn('QR 코드 로드 실패:', e);
            return null;
        }
    }

    function closeQrModal(options) {
        var opts = options || {};
        var modalEl = document.getElementById(opts.modalId || 'qrModal');
        if (modalEl) modalEl.style.display = 'none';
    }

    async function createInviteCode(e, options) {
        if (e && typeof e.preventDefault === 'function') e.preventDefault();
        var opts = options || {};
        var endpoint = opts.endpoint || '/admin/api/invite-codes';
        var codeEl = document.getElementById(opts.codeInputId || 'invCode');
        var memoEl = document.getElementById(opts.memoInputId || 'invMemo');
        var maxEl = document.getElementById(opts.maxUsesInputId || 'invMaxUses');
        try {
            var result = await studioFetchJson(endpoint, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    code: codeEl ? codeEl.value.trim() : '',
                    memo: memoEl ? memoEl.value.trim() : '',
                    max_uses: Number((maxEl && maxEl.value) || 10)
                })
            });
            var data = result.data || {};
            if (result.ok && data.status === 'ok') {
                global.location.reload();
                return true;
            }
            global.alert(data.message || '초대 코드 생성 실패');
            return false;
        } catch (err) {
            global.alert('초대 코드 생성 오류: ' + (err && err.message ? err.message : ''));
            return false;
        }
    }

    async function toggleInvite(codeId, active, options) {
        var opts = options || {};
        var endpoint = opts.endpoint || '/admin/api/invite-codes/toggle';
        try {
            var result = await studioFetchJson(endpoint, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ code_id: Number(codeId), is_active: Boolean(active) })
            });
            if (result.ok) {
                global.location.reload();
                return true;
            }
            var data = result.data || {};
            global.alert(data.message || '상태 변경 실패');
            return false;
        } catch (err) {
            global.alert('상태 변경 오류: ' + (err && err.message ? err.message : ''));
            return false;
        }
    }

    var api = {
        escapeHtml: escapeHtml,
        getCsrfToken: getCsrfToken,
        getObsBase: getObsBaseUrl,
        getObsBaseUrl: getObsBaseUrl,
        obsUrl: obsUrl,
        parseDatasetJson: parseDatasetJson,
        studioFetchJson: studioFetchJson,
        renderChatHtml: renderChatHtml,
        openBroadcastWindow: openBroadcastWindow,
        confirmOrder: confirmOrder,
        rejectOrder: rejectOrder,
        openQrModal: openQrModal,
        closeQrModal: closeQrModal,
        createInviteCode: createInviteCode,
        toggleInvite: toggleInvite
    };

    global.StudioCommon = api;

    if (typeof global.escapeHtml !== 'function') global.escapeHtml = escapeHtml;
    if (typeof global.getCsrfToken !== 'function') global.getCsrfToken = getCsrfToken;
    if (typeof global.obsUrl !== 'function') global.obsUrl = obsUrl;
    if (typeof global.renderChatHtml !== 'function') global.renderChatHtml = renderChatHtml;
    if (typeof global.openBroadcastWindow !== 'function') global.openBroadcastWindow = openBroadcastWindow;
})(window);
