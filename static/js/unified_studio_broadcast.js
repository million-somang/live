/**
 * Live Bridge — 통합 스튜디오 좌측 웹방송 관제탑 모듈
 * - 실시간 채팅 스트림(증분 렌더링·필터·정렬·글자크기·무결성 점검)
 * - 직접 작성 컴포저·빠른 문구 관리·주문 확인/반려/결제안내(우측 재고 자동 연동)
 * - 쇼호스트 실시간 지시·코너 타이머·화면 전환·접속자 모달·댓글 추첨기·테스트 도구
 */
(function (global) {
    'use strict';

    const tKey = (k) => (typeof global.obsTenantStorageKey === 'function' ? global.obsTenantStorageKey(k) : k);
    const toast = (msg) => {
        if (typeof global.showToast === 'function') global.showToast(msg);
    };
    const syncChannel = global.__UNIFIED_SYNC_CHANNEL__ || {
        postMessage: function () {},
        addEventListener: function () {}
    };

    function getObsBase() {
        if (global.StudioCommon && typeof global.StudioCommon.getObsBase === 'function') {
            return global.StudioCommon.getObsBase();
        }
        return String(global.__OBS_BASE_URL__ || '').replace(/\/+$/, '');
    }

    async function safeFetchJson(url, options) {
        const opts = Object.assign({}, options || {});
        const timeoutMs = Number(opts.timeoutMs || 0);
        delete opts.timeoutMs;
        let ctrl = null;
        let timerId = null;
        if (timeoutMs > 0 && !opts.signal && typeof AbortController !== 'undefined') {
            ctrl = new AbortController();
            opts.signal = ctrl.signal;
            timerId = setTimeout(() => { try { ctrl.abort(); } catch (e) {} }, timeoutMs);
        }
        try {
            if (global.StudioCommon && typeof global.StudioCommon.studioFetchJson === 'function') {
                return await global.StudioCommon.studioFetchJson(url, opts);
            }
            const res = await global.fetch(url, opts);
            const ct = (res.headers && typeof res.headers.get === 'function' ? (res.headers.get('content-type') || '') : '').toLowerCase();
            let data = null;
            if (ct.includes('application/json')) {
                try {
                    data = await res.json();
                } catch (e) {
                    data = { status: 'error', message: `서버 응답 JSON 파싱 오류 (${res.status || 0})` };
                }
            } else {
                let text = '';
                try {
                    text = await res.text();
                } catch (e2) {
                    text = '';
                }
                if (text) {
                    try {
                        data = JSON.parse(text);
                    } catch (e3) {
                        const trimmed = text.trim();
                        data = {
                            status: 'error',
                            message: trimmed.startsWith('<') ? `서버 오류 (${res.status || 0})` : trimmed.slice(0, 200)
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
        } finally {
            if (timerId) clearTimeout(timerId);
        }
    }

    // 전역 상태 (인라인 핸들러 호환을 위해 window 프로퍼티와 동기화)
    let currentFilter = 'ALL';
    let currentPlatformFilter = 'ALL';
    let orderDirection = 'NEWEST_FIRST';
    let allChatsCache = [];
    let previousTotalOrders = 0;

    let lastRenderedFilter = null;
    let lastRenderedOrder = null;
    let lastPlatformHtml = '';
    let lastObsText = '';
    let lastBroadcastResetSeq = null;
    let currentBcUserFilter = null;

    global.latestBcYoutubeViewers = null;
    global.latestBcTiktokViewers = null;
    global.latestBcInstagramViewers = null;

    // ------------------------------------------------------------------
    // 1. 관제탑 내부 3단 메인 탭 전환 (chat | directing | tools)
    // ------------------------------------------------------------------
    function switchBroadcastMainTab(tabName) {
        const valid = ['chat', 'directing', 'tools'];
        const target = valid.includes(tabName) ? tabName : 'chat';
        document.querySelectorAll('[data-bc-tab-btn]').forEach((btn) => {
            btn.classList.toggle('active', btn.getAttribute('data-bc-tab-btn') === target);
        });
        document.querySelectorAll('[data-bc-view]').forEach((view) => {
            view.classList.toggle('active', view.getAttribute('data-bc-view') === target);
        });
        try {
            localStorage.setItem(tKey('bc_main_active_tab'), target);
        } catch (e) {}
    }

    function switchBroadcastSideTab(tabName) {
        const mapped = tabName === 'directing'
            ? 'directing'
            : ((tabName === 'members' || tabName === 'stock' || tabName === 'tools') ? 'tools' : 'chat');
        switchBroadcastMainTab(mapped);
    }

    // ------------------------------------------------------------------
    // 2. 사운드 큐 엔진
    // ------------------------------------------------------------------
    class LiveSoundEngine {
        constructor() {
            this.ctx = null;
            try {
                this.enabled = localStorage.getItem(tKey('live_sound_enabled')) !== 'false';
            } catch (e) {
                this.enabled = true;
            }
        }
        init() {
            const AudioCtx = global.AudioContext || global.webkitAudioContext;
            if (!AudioCtx) return;
            if (!this.ctx) this.ctx = new AudioCtx();
            if (this.ctx && this.ctx.state === 'suspended') {
                this.ctx.resume().catch(() => {});
            }
        }
        playOrderChime() {
            if (!this.enabled) return;
            const alertChk = document.getElementById('soundAlertCheck');
            if (alertChk && !alertChk.checked) return;
            try {
                this.init();
                if (!this.ctx) return;
                const now = this.ctx.currentTime;
                const osc1 = this.ctx.createOscillator();
                const osc2 = this.ctx.createOscillator();
                const gain = this.ctx.createGain();
                osc1.type = 'sine';
                osc1.frequency.setValueAtTime(659.25, now);
                osc1.frequency.exponentialRampToValueAtTime(987.77, now + 0.12);
                osc2.type = 'triangle';
                osc2.frequency.setValueAtTime(1318.5, now + 0.08);
                osc2.frequency.exponentialRampToValueAtTime(1975.5, now + 0.25);
                gain.gain.setValueAtTime(0.25, now);
                gain.gain.exponentialRampToValueAtTime(0.001, now + 0.7);
                osc1.connect(gain);
                osc2.connect(gain);
                gain.connect(this.ctx.destination);
                osc1.start(now);
                osc2.start(now + 0.08);
                osc1.stop(now + 0.7);
                osc2.stop(now + 0.7);
            } catch (e) {}
        }
        playWarningBeep() {
            if (!this.enabled) return;
            try {
                this.init();
                if (!this.ctx) return;
                const now = this.ctx.currentTime;
                const osc = this.ctx.createOscillator();
                const gain = this.ctx.createGain();
                osc.type = 'square';
                osc.frequency.setValueAtTime(880, now);
                gain.gain.setValueAtTime(0.2, now);
                gain.gain.exponentialRampToValueAtTime(0.001, now + 0.25);
                osc.connect(gain);
                gain.connect(this.ctx.destination);
                osc.start(now);
                osc.stop(now + 0.25);
            } catch (e) {}
        }
        playFanfare() {
            if (!this.enabled) return;
            try {
                this.init();
                if (!this.ctx) return;
                const now = this.ctx.currentTime;
                [523.25, 659.25, 783.99, 1046.5].forEach((f, i) => {
                    const osc = this.ctx.createOscillator();
                    const gain = this.ctx.createGain();
                    osc.type = 'sine';
                    osc.frequency.setValueAtTime(f, now + i * 0.08);
                    gain.gain.setValueAtTime(0.25, now + i * 0.08);
                    gain.gain.exponentialRampToValueAtTime(0.001, now + i * 0.08 + 0.6);
                    osc.connect(gain);
                    gain.connect(this.ctx.destination);
                    osc.start(now + i * 0.08);
                    osc.stop(now + i * 0.08 + 0.6);
                });
            } catch (e) {}
        }
        toggle() {
            this.enabled = !this.enabled;
            try {
                localStorage.setItem(tKey('live_sound_enabled'), String(this.enabled));
            } catch (e) {}
            return this.enabled;
        }
    }

    const soundEngine = new LiveSoundEngine();

    function syncSoundToggleBtnUI() {
        const btn = document.getElementById('soundToggleBtn');
        if (!btn) return;
        if (soundEngine.enabled) {
            btn.innerHTML = '<span>🔊 알림음 켜짐</span><span style="font-size:0.7rem; color:#059669;">켜짐</span>';
        } else {
            btn.innerHTML = '<span>🔇 알림음 꺼짐</span><span style="font-size:0.7rem; color:#dc2626;">꺼짐</span>';
        }
    }

    function toggleSound() {
        const isEnabled = soundEngine.toggle();
        syncSoundToggleBtnUI();
        if (isEnabled) {
            soundEngine.playOrderChime();
            toast('🔊 주문·채팅 알림음이 켜졌습니다.');
        } else {
            toast('🔇 알림음이 음소거되었습니다.');
        }
    }

    function playOrderChime() { soundEngine.playOrderChime(); }
    function playWarningBeep() { soundEngine.playWarningBeep(); }
    function playFanfare() { soundEngine.playFanfare(); }

    // ------------------------------------------------------------------
    // 3. 채팅 정렬, 글자 크기, 필터, 유틸리티
    // ------------------------------------------------------------------
    function toggleChatOrder() {
        orderDirection = (orderDirection === 'NEWEST_FIRST') ? 'OLDEST_FIRST' : 'NEWEST_FIRST';
        const btn = document.getElementById('orderToggleBtn');
        const scrollWrap = document.getElementById('autoScrollCheck');
        const scrollLabel = scrollWrap && scrollWrap.previousElementSibling ? scrollWrap.previousElementSibling : null;
        if (orderDirection === 'NEWEST_FIRST') {
            if (btn) btn.innerHTML = '<span>⬇️ 최신순</span>';
            if (scrollLabel) scrollLabel.innerText = '⚡ 상단 자동 고정';
        } else {
            if (btn) btn.innerHTML = '<span>⬆️ 과거순</span>';
            if (scrollLabel) scrollLabel.innerText = '⚡ 하단 자동 스크롤';
        }
        renderChatStream(true);
    }

    function setFontSize(size) {
        document.body.classList.remove('font-regular', 'font-large', 'font-xlarge');
        document.body.classList.add(`font-${size}`);
        document.querySelectorAll('.font-btn').forEach((btn) => {
            const txt = btn.innerText || '';
            const matched = (size === 'regular' && txt.includes('보통'))
                || (size === 'large' && txt.includes('크게'))
                || (size === 'xlarge' && txt.includes('특대'));
            btn.classList.toggle('active', matched);
        });
    }

    function setTextIfChanged(id, newText) {
        const el = document.getElementById(id);
        if (el && el.innerText != newText) {
            el.innerText = newText;
        }
    }

    function escapeHtml(text) {
        if (global.StudioCommon && typeof global.StudioCommon.escapeHtml === 'function') {
            return global.StudioCommon.escapeHtml(text);
        }
        return String(text == null ? '' : text)
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#39;');
    }

    function parseSafeEmojiImgTag(attrStr) {
        if (!attrStr || typeof attrStr !== 'string') return null;
        let pos = 0;
        const len = attrStr.length;
        const attrs = {};
        const allowedAttrs = { src: true, alt: true, 'class': true, width: true, height: true, title: true };
        while (pos < len) {
            while (pos < len && /\s/.test(attrStr.charAt(pos))) pos++;
            if (pos >= len) break;
            const slice = attrStr.slice(pos);
            const m = slice.match(/^([a-zA-Z][a-zA-Z0-9_-]*)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([A-Za-z0-9_.:/-]+)))?/);
            if (!m) return null;
            const name = m[1].toLowerCase();
            if (/^on/i.test(name) || !allowedAttrs[name]) {
                return null;
            }
            const val = (m[2] !== undefined) ? m[2] : ((m[3] !== undefined) ? m[3] : (m[4] !== undefined ? m[4] : ''));
            attrs[name] = val;
            pos += m[0].length;
            if (pos < len && !/\s/.test(attrStr.charAt(pos))) {
                return null;
            }
        }
        const src = attrs.src || '';
        if (!src || src.indexOf('..') !== -1) return null;
        if (!/^\/static\/emojis\/[A-Za-z0-9_.-]+\.(png|gif|webp|jpg|jpeg)$/i.test(src)) {
            return null;
        }
        return '<img src="' + escapeHtml(src) + '" alt="' + escapeHtml(attrs.alt || '') + '" class="emoji-img">';
    }

    function renderChatHtml(raw) {
        if (global.StudioCommon && typeof global.StudioCommon.renderChatHtml === 'function') {
            return global.StudioCommon.renderChatHtml(raw);
        }
        if (raw == null || raw === '') return '';
        const str = String(raw);
        if (str.indexOf('<') === -1 && str.indexOf('>') === -1) {
            return escapeHtml(str);
        }
        let out = '';
        let lastIndex = 0;
        const imgRe = /<img\s+([^<>]*?)\s*\/?>/gi;
        let match;
        while ((match = imgRe.exec(str)) !== null) {
            if (match.index > lastIndex) {
                out += escapeHtml(str.slice(lastIndex, match.index));
            }
            const safeTag = parseSafeEmojiImgTag(match[1]);
            out += safeTag ? safeTag : escapeHtml(match[0]);
            lastIndex = imgRe.lastIndex;
        }
        if (lastIndex < str.length) {
            out += escapeHtml(str.slice(lastIndex));
        }
        return out;
    }

    function matchesChatPlatformFilter(chat, platformFilter) {
        const target = String(platformFilter || 'ALL').trim().toUpperCase();
        if (!target || target === 'ALL') return true;
        const p = String((chat && chat.platform) || '').trim().toUpperCase();
        const targets = Array.isArray(chat && chat.target_platforms)
            ? chat.target_platforms.map((x) => String(x || '').trim().toUpperCase()).filter(Boolean)
            : [];
        if (p === target) return true;
        if (target === 'YOUTUBE' && p.includes('YOU')) return true;
        if (target === 'INSTAGRAM' && p.includes('INSTA')) return true;
        if (target === 'TIKTOK' && p.includes('TIK')) return true;
        if (targets.includes(target)) return true;
        if (p === 'ALL' && targets.length === 0) return true;
        return false;
    }

    function setChatPlatformFilter(platform) {
        const next = String(platform || 'ALL').trim().toUpperCase();
        currentPlatformFilter = (next === 'YOUTUBE' || next === 'TIKTOK' || next === 'INSTAGRAM') ? next : 'ALL';
        const group = document.getElementById('chatPlatformFilterGroup');
        if (group) {
            group.querySelectorAll('.platform-filter-btn').forEach((btn) => {
                const bp = String(btn.getAttribute('data-platform-filter') || '').toUpperCase();
                btn.classList.toggle('active', bp === currentPlatformFilter);
            });
        }
        renderChatStream(true);
    }

    function setChatFilter(filter) {
        currentFilter = filter;
        // 반드시 .filter-tabs 내부 버튼만 토글 (우측 OBS .studio-tabs .tab-btn 보호)
        document.querySelectorAll('.filter-tabs .tab-btn').forEach((btn) => {
            btn.classList.toggle('active', btn.getAttribute('data-filter') === filter);
        });
        renderChatStream(true);
    }

    // ------------------------------------------------------------------
    // 4. 새 방송 초기화 시 관제탑 UI 리셋
    // ------------------------------------------------------------------
    function resetBroadcastDashboardUI() {
        allChatsCache = [];
        previousTotalOrders = 0;
        lastRenderedFilter = null;
        lastPlatformHtml = '';
        lastObsText = '';
        currentBcUserFilter = null;
        global.latestBcYoutubeViewers = null;
        global.latestBcTiktokViewers = null;
        global.latestBcInstagramViewers = null;

        setTextIfChanged('statTotalChats', '0');
        setTextIfChanged('statTotalOrders', '0');
        setTextIfChanged('statTotalQuestions', '0');
        setTextIfChanged('statYoutubeMembers', '-');
        setTextIfChanged('statYoutubeConcurrent', '유튜브 -');
        setTextIfChanged('statTiktokMembersBadge', '틱톡 -');
        setTextIfChanged('statInstagramMembersBadge', '인스타 -');
        setTextIfChanged('badgeAll', '0');
        setTextIfChanged('badgeOrder', '0');
        setTextIfChanged('badgeQuestion', '0');
        setTextIfChanged('badgeChat', '0');

        const userFilterBadge = document.getElementById('bcSelectedUserFilterBadge');
        if (userFilterBadge) userFilterBadge.style.display = 'none';

        renderBroadcastYoutubeViewers(
            { is_connected: false, concurrent_viewers: 0, display_viewer_count: 0, connected_member_count: 0, online_member_count: 0, active_member_count: 0, viewer_source: '미연결', members: [] },
            { is_connected: false, concurrent_viewers: 0, display_viewer_count: 0, connected_member_count: 0, online_member_count: 0, active_member_count: 0, viewer_source: '미연결', members: [] },
            { is_connected: false, concurrent_viewers: 0, display_viewer_count: 0, connected_member_count: 0, online_member_count: 0, active_member_count: 0, viewer_source: '미연결', members: [] }
        );

        const listEl = document.getElementById('chatStreamList');
        if (listEl) {
            listEl.innerHTML = `
                <div class="empty-chat">
                    <div style="font-size: 2rem;">📡</div>
                    <div>시청자 댓글을 실시간으로 수신 대기 중입니다...</div>
                    <div style="font-size: 0.78rem; color: #64748b;">([👥 접속자 · 도구] 탭의 테스트 도구에서 가상 댓글을 보내 테스트할 수 있습니다)</div>
                </div>
            `;
        }

        const obsBox = document.getElementById('obsBannerBox');
        if (obsBox) {
            obsBox.innerText = '잠시 후 라이브 커머스 방송이 시작됩니다! 채팅창에 번호와 수량을 입력하여 간편하게 주문해 보세요.';
        }

        const cueRow = document.getElementById('activeCueRow');
        if (cueRow) cueRow.style.display = 'none';
        const qRow = document.getElementById('activeQuestionRow');
        if (qRow) qRow.style.display = 'none';
        const siteRow = document.getElementById('activeSiteMirrorRow');
        if (siteRow) siteRow.style.display = 'none';
        const idleText = document.getElementById('idleHostScreenText');
        if (idleText) idleText.style.display = 'block';
        const dot = document.getElementById('hostMonitorDot');
        if (dot) {
            dot.style.background = '#10b981';
            dot.style.boxShadow = 'none';
        }

        const pinSel = document.getElementById('pinProductSelect');
        if (pinSel) pinSel.value = '';
        const tipBanner = document.getElementById('studioChatTipBanner');
        if (tipBanner) tipBanner.style.display = 'none';
    }

    // ------------------------------------------------------------------
    // 5. 실시간 접속 회원 목록 & 모달 (Null-Safe 가드 적용)
    // ------------------------------------------------------------------
    function renderBroadcastYoutubeViewers(ytData, ttData = null, igData = null) {
        if (ytData) global.latestBcYoutubeViewers = ytData;
        if (ttData) global.latestBcTiktokViewers = ttData;
        if (igData) global.latestBcInstagramViewers = igData;
        const ytObj = global.latestBcYoutubeViewers || {};
        const ttObj = global.latestBcTiktokViewers || {};
        const igObj = global.latestBcInstagramViewers || {};

        const ytMembers = (Array.isArray(ytObj.members) ? ytObj.members : []).map((m) => ({ ...m, _platform: 'YOUTUBE' }));
        const ttMembers = (Array.isArray(ttObj.members) ? ttObj.members : []).map((m) => ({ ...m, _platform: 'TIKTOK' }));
        const igMembers = (Array.isArray(igObj.members) ? igObj.members : []).map((m) => ({ ...m, _platform: 'INSTAGRAM' }));
        const members = [...ytMembers, ...ttMembers, ...igMembers].sort((a, b) => (Number(b.last_seen_ts || 0) - Number(a.last_seen_ts || 0)));

        const _platMetrics = (obj) => {
            const p = obj || {};
            const isConn = Boolean(p.is_connected || p.is_live || p.poller_active);
            const chatCount = isConn ? Number(p.online_member_count ?? p.connected_member_count ?? 0) : 0;
            const conc = isConn ? Number(p.concurrent_viewers ?? 0) : 0;
            const disp = isConn
                ? Number(p.display_viewer_count ?? p.effective_viewer_count ?? Math.max(conc, chatCount))
                : 0;
            const src = isConn ? String(p.viewer_source || (chatCount > conc ? '채팅보정' : '라이브')) : '미연결';
            return { isConn, chatCount, conc, disp, src, updatedAt: String(p.updated_at || '') };
        };
        const ytM = _platMetrics(ytObj);
        const ttM = _platMetrics(ttObj);
        const igM = _platMetrics(igObj);
        const anyConnected = ytM.isConn || ttM.isConn || igM.isConn;
        const totalDisplay = ytM.disp + ttM.disp + igM.disp;
        const totalChat = ytM.chatCount + ttM.chatCount + igM.chatCount;

        setTextIfChanged('statYoutubeMembers', anyConnected ? `${totalDisplay}명` : '-');
        const mainNumEl = document.getElementById('statYoutubeMembers');
        if (mainNumEl) mainNumEl.style.color = anyConnected ? '#dc2626' : '#94a3b8';

        setTextIfChanged('statYoutubeConcurrent', ytM.isConn ? `유튜브 ${ytM.disp}` : '유튜브 -');
        const ytBadgeEl = document.getElementById('statYoutubeConcurrent');
        if (ytBadgeEl) ytBadgeEl.style.color = ytM.isConn ? '#b91c1c' : '#94a3b8';

        setTextIfChanged('statTiktokMembersBadge', ttM.isConn ? `틱톡 ${ttM.disp}` : '틱톡 -');
        const ttBadgeEl = document.getElementById('statTiktokMembersBadge');
        if (ttBadgeEl) ttBadgeEl.style.color = ttM.isConn ? '#0e7490' : '#94a3b8';

        setTextIfChanged('statInstagramMembersBadge', igM.isConn ? `인스타 ${igM.disp}` : '인스타 -');
        const igBadgeEl = document.getElementById('statInstagramMembersBadge');
        if (igBadgeEl) igBadgeEl.style.color = igM.isConn ? '#be185d' : '#94a3b8';

        const cardEl = mainNumEl ? mainNumEl.closest('.stat-card') : null;
        if (cardEl) {
            const fmtTip = (name, m) => m.isConn
                ? `${name}: ${m.disp}명 (실시간 시청 ${m.conc} · 최근3분 채팅ID ${m.chatCount} · ${m.src}${m.updatedAt ? ` · ${m.updatedAt}` : ''})`
                : `${name}: 미연결`;
            cardEl.title = [fmtTip('유튜브', ytM), fmtTip('틱톡', ttM), fmtTip('인스타', igM)].join('\n');
        }

        // 제거된 broadcastYtMembersBar 관련 ID는 Null-Safe 처리
        setTextIfChanged('bcBarMemberCount', ytM.isConn ? `유튜브 ${ytM.disp}명` : '유튜브 -');
        setTextIfChanged('bcBarTtMemberCount', ttM.isConn ? `틱톡 ${ttM.disp}명` : '틱톡 -');
        setTextIfChanged('bcBarIgMemberCount', igM.isConn ? `인스타 ${igM.disp}명` : '인스타 -');
        setTextIfChanged('bcBarConcurrentCount', anyConnected ? `합계 ${totalDisplay}명` : '합계 -');

        setTextIfChanged('sideYtMemberBadge', ytM.isConn ? `유튜브 ${ytM.disp}명` : '유튜브 -');
        setTextIfChanged('sideTtMemberBadge', ttM.isConn ? `틱톡 ${ttM.disp}명` : '틱톡 -');
        setTextIfChanged('sideIgMemberBadge', igM.isConn ? `인스타 ${igM.disp}명` : '인스타 -');
        setTextIfChanged('sideYtConcurrentBadge', anyConnected ? `합계 ${totalDisplay}명 (채팅ID ${totalChat})` : '방송 대기');

        const chipWrap = document.getElementById('bcBarMemberChips');
        if (chipWrap) {
            if (members.length === 0) {
                chipWrap.innerHTML = `<span style="color:#64748b; font-size:0.75rem;">접속/참여한 회원 아이디(@핸들)가 실시간으로 표시됩니다.</span>`;
            } else {
                chipWrap.innerHTML = members.map((m) => {
                    const cleanId = String(m.user || '시청자').replace(/^@+/, '');
                    const handleStr = '@' + cleanId;
                    const isSelected = currentBcUserFilter && currentBcUserFilter.toLowerCase() === cleanId.toLowerCase();
                    const dotCls = m.is_online ? 'bc-yt-dot-on' : 'bc-yt-dot-idle';
                    const platLabel = m._platform === 'TIKTOK' ? '틱톡' : (m._platform === 'INSTAGRAM' ? '인스타' : '유튜브');
                    const orderTag = m.order_count > 0 ? `<span style="color:#d97706; font-size:0.7rem;">🛒${m.order_count}</span>` : '';
                    const chatTag = m.chat_count > 1 ? `<span style="color:#64748b; font-size:0.68rem;">(${m.chat_count})</span>` : '';
                    return `
                        <button type="button" class="bc-yt-chip ${isSelected ? 'active-user' : ''}" data-user-id="${escapeHtml(cleanId)}" onclick="filterBroadcastChatByUser(this.dataset.userId)" title="${platLabel} ${escapeHtml(handleStr)}">
                            <span class="${dotCls}"></span>
                            <span>[${platLabel}] ${escapeHtml(handleStr)}</span>
                            ${orderTag}
                            ${chatTag}
                        </button>
                    `;
                }).join('');
            }
        }

        const sideList = document.getElementById('sideYtMembersList');
        if (sideList) {
            const searchEl = document.getElementById('sideYtSearchInput');
            const sideQuery = (searchEl ? searchEl.value : '').trim().toLowerCase();
            const filteredSide = members.filter((m) => {
                if (!sideQuery) return true;
                return String(m.handle || m.user || '').toLowerCase().includes(sideQuery)
                    || String(m.last_message || '').toLowerCase().includes(sideQuery);
            });

            if (filteredSide.length === 0) {
                sideList.innerHTML = `
                    <div style="color:#64748b; font-size:0.75rem; text-align:center; padding:12px;">
                        ${members.length === 0 ? '아직 확인된 접속 회원 아이디가 없습니다.' : '검색 조건에 맞는 회원 아이디가 없습니다.'}
                    </div>
                `;
            } else {
                sideList.innerHTML = filteredSide.map((m) => {
                    const cleanId = String(m.user || '시청자').replace(/^@+/, '');
                    const handleStr = '@' + cleanId;
                    const dotColor = m.is_online ? '#10b981' : '#f59e0b';
                    const platLabel = m._platform === 'TIKTOK' ? '틱톡' : (m._platform === 'INSTAGRAM' ? '인스타' : '유튜브');
                    const platColor = m._platform === 'TIKTOK' ? '#0e7490' : (m._platform === 'INSTAGRAM' ? '#be185d' : '#b91c1c');
                    return `
                        <div style="display:flex; justify-content:space-between; align-items:center; gap:6px; background:#f8fafc; border:1px solid #e2e8f0; border-radius:8px; padding:6px 9px;">
                            <div data-user-id="${escapeHtml(cleanId)}" onclick="filterBroadcastChatByUser(this.dataset.userId)" style="display:flex; align-items:center; gap:6px; min-width:0; flex:1; cursor:pointer;" title="클릭 시 ${escapeHtml(handleStr)}님의 채팅만 모아보기">
                                <span style="width:7px; height:7px; border-radius:50%; background:${dotColor}; flex-shrink:0;"></span>
                                <span style="font-size:0.66rem; font-weight:800; color:${platColor}; flex-shrink:0;">${platLabel}</span>
                                <strong style="color:#0f172a; font-size:0.78rem; font-weight:800; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">${escapeHtml(handleStr)}</strong>
                                ${m.order_count > 0 ? `<span style="color:#d97706; font-size:0.68rem; font-weight:800;">🛒${Number(m.order_count)}</span>` : ''}
                                <span style="color:#64748b; font-size:0.68rem; flex-shrink:0;">💬${Number(m.chat_count || 1)}</span>
                            </div>
                            <div style="display:flex; align-items:center; gap:4px; flex-shrink:0;">
                                <span style="color:#64748b; font-size:0.66rem;">${escapeHtml(m.time_str || '')}</span>
                                <button type="button" data-user-id="${escapeHtml(cleanId)}" data-platform="${escapeHtml(m._platform)}" onclick="sendHostGreetingForMember(this.dataset.userId, this.dataset.platform)" style="background:#fdf2f8; border:1px solid #f9a8d4; color:#be185d; font-size:0.67rem; font-weight:800; padding:2px 7px; border-radius:5px; cursor:pointer;" title="쇼호스트 화면에 환영 인사 지시 보내기">🗣️인사</button>
                            </div>
                        </div>
                    `;
                }).join('');
            }
        }

        const modal = document.getElementById('broadcastYtMembersModal');
        if (modal && modal.style.display === 'flex') {
            renderBroadcastYoutubeModalList();
        }
    }

    function filterBroadcastChatByUser(userId) {
        const clean = userId ? String(userId).replace(/^@+/, '').trim() : null;
        if (clean && currentBcUserFilter && currentBcUserFilter.toLowerCase() === clean.toLowerCase()) {
            currentBcUserFilter = null;
        } else {
            currentBcUserFilter = clean;
        }
        const badge = document.getElementById('bcSelectedUserFilterBadge');
        if (badge) {
            if (currentBcUserFilter) {
                badge.style.display = 'inline-flex';
                badge.innerText = `🔎 @${currentBcUserFilter} 필터 중 (✕ 해제)`;
            } else {
                badge.style.display = 'none';
            }
        }
        if (global.latestBcYoutubeViewers || global.latestBcTiktokViewers || global.latestBcInstagramViewers) {
            renderBroadcastYoutubeViewers(global.latestBcYoutubeViewers, global.latestBcTiktokViewers, global.latestBcInstagramViewers);
        }
        renderChatStream(true);
    }

    function toggleBroadcastYtMembersModal(forceState) {
        const modal = document.getElementById('broadcastYtMembersModal');
        if (!modal) return;
        const nextOpen = typeof forceState === 'boolean' ? forceState : (modal.style.display !== 'flex');
        modal.style.display = nextOpen ? 'flex' : 'none';
        if (nextOpen) {
            renderBroadcastYoutubeModalList();
        }
    }

    function renderBroadcastYoutubeModalList() {
        const body = document.getElementById('bcModalMembersBody');
        if (!body) return;
        const ytData = global.latestBcYoutubeViewers || {};
        const ttData = global.latestBcTiktokViewers || {};
        const igData = global.latestBcInstagramViewers || {};
        const ytMembers = (Array.isArray(ytData.members) ? ytData.members : []).map((m) => ({ ...m, _platform: 'YOUTUBE' }));
        const ttMembers = (Array.isArray(ttData.members) ? ttData.members : []).map((m) => ({ ...m, _platform: 'TIKTOK' }));
        const igMembers = (Array.isArray(igData.members) ? igData.members : []).map((m) => ({ ...m, _platform: 'INSTAGRAM' }));
        const members = [...ytMembers, ...ttMembers, ...igMembers].sort((a, b) => (Number(b.last_seen_ts || 0) - Number(a.last_seen_ts || 0)));

        const _mInfo = (obj) => {
            const p = obj || {};
            const isConn = Boolean(p.is_connected || p.is_live || p.poller_active);
            const chat = isConn ? Number(p.online_member_count ?? p.connected_member_count ?? 0) : 0;
            const conc = isConn ? Number(p.concurrent_viewers ?? 0) : 0;
            const disp = isConn
                ? Number(p.display_viewer_count ?? p.effective_viewer_count ?? Math.max(conc, chat))
                : 0;
            const src = isConn ? String(p.viewer_source || (chat > conc ? '채팅보정' : '라이브')) : '미연결';
            return { isConn, chat, conc, disp, src };
        };
        const ytM = _mInfo(ytData);
        const ttM = _mInfo(ttData);
        const igM = _mInfo(igData);
        const anyConn = ytM.isConn || ttM.isConn || igM.isConn;
        const totalDisp = ytM.disp + ttM.disp + igM.disp;
        const totalChat = ytM.chat + ttM.chat + igM.chat;

        setTextIfChanged('bcModalMemberCount', ytM.isConn ? `유튜브 ${ytM.disp}명 (시청 ${ytM.conc}·채팅 ${ytM.chat}·${ytM.src})` : '유튜브 미연결');
        setTextIfChanged('bcModalTtMemberCount', ttM.isConn ? `틱톡 ${ttM.disp}명 (시청 ${ttM.conc}·채팅 ${ttM.chat}·${ttM.src})` : '틱톡 미연결');
        setTextIfChanged('bcModalIgMemberCount', igM.isConn ? `인스타 ${igM.disp}명 (시청 ${igM.conc}·채팅 ${igM.chat}·${igM.src})` : '인스타 미연결');
        setTextIfChanged('bcModalConcurrentCount', anyConn ? `합계 ${totalDisp}명 (채팅ID ${totalChat})` : '합계 -');
        [
            ['bcModalMemberCount', ytM.isConn, '#b91c1c'],
            ['bcModalTtMemberCount', ttM.isConn, '#0e7490'],
            ['bcModalIgMemberCount', igM.isConn, '#be185d'],
            ['bcModalConcurrentCount', anyConn, '#047857']
        ].forEach(([id, conn, activeColor]) => {
            const el = document.getElementById(id);
            if (el) el.style.color = conn ? activeColor : '#94a3b8';
        });

        const searchEl = document.getElementById('bcModalSearchInput');
        const q = (searchEl ? searchEl.value : '').trim().toLowerCase();
        const filtered = members.filter((m) => {
            if (!q) return true;
            return String(m.handle || m.user || '').toLowerCase().includes(q)
                || String(m.last_message || '').toLowerCase().includes(q);
        });

        if (filtered.length === 0) {
            body.innerHTML = `<div style="color:#64748b; font-size:0.86rem; text-align:center; padding:24px;">표시할 접속 회원이 없습니다.</div>`;
            return;
        }

        body.innerHTML = filtered.map((m, idx) => {
            const cleanId = String(m.user || '시청자').replace(/^@+/, '');
            const handleStr = '@' + cleanId;
            const platBadge = m._platform === 'TIKTOK'
                ? `<span style="background:#ecfeff; color:#0e7490; border:1px solid #a5f3fc; font-size:0.7rem; font-weight:800; padding:2px 7px; border-radius:999px;">틱톡</span>`
                : (m._platform === 'INSTAGRAM'
                    ? `<span style="background:#fdf2f8; color:#be185d; border:1px solid #f9a8d4; font-size:0.7rem; font-weight:800; padding:2px 7px; border-radius:999px;">인스타</span>`
                    : `<span style="background:#fef2f2; color:#b91c1c; border:1px solid #fecaca; font-size:0.7rem; font-weight:800; padding:2px 7px; border-radius:999px;">유튜브</span>`);
            const statusBadge = m.is_online
                ? `<span style="background:#ecfdf5; color:#047857; border:1px solid #a7f3d0; font-size:0.7rem; font-weight:800; padding:2px 7px; border-radius:999px;">🟢 접속 중</span>`
                : `<span style="background:#f1f5f9; color:#64748b; border:1px solid #cbd5e1; font-size:0.7rem; font-weight:800; padding:2px 7px; border-radius:999px;">⚪ 비활성</span>`;
            return `
                <div style="background:#f8fafc; border:1px solid #e2e8f0; border-radius:10px; padding:9px 12px; display:flex; justify-content:space-between; align-items:center; gap:10px; flex-wrap:wrap;">
                    <div data-user-id="${escapeHtml(cleanId)}" onclick="filterBroadcastChatByUser(this.dataset.userId); toggleBroadcastYtMembersModal(false);" style="display:flex; align-items:center; gap:7px; min-width:0; flex:1; cursor:pointer; flex-wrap:wrap;">
                        <span style="background:#e2e8f0; color:#334155; font-size:0.72rem; font-weight:900; padding:2px 6px; border-radius:5px;">#${idx + 1}</span>
                        ${platBadge}
                        ${statusBadge}
                        <strong style="font-size:0.9rem; color:#0f172a; font-weight:900;">${escapeHtml(handleStr)}</strong>
                        ${m.order_count > 0 ? `<span style="background:#fffbeb; color:#b45309; border:1px solid #fde68a; font-size:0.72rem; font-weight:800; padding:1px 6px; border-radius:5px;">🛒 주문 ${Number(m.order_count)}건</span>` : ''}
                        <span style="color:#64748b; font-size:0.74rem;">채팅 ${Number(m.chat_count || 1)}회</span>
                        <span style="color:#475569; font-size:0.76rem; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; max-width:220px;">"${escapeHtml(m.last_message || '-')}"</span>
                    </div>
                    <div style="display:flex; align-items:center; gap:6px; flex-shrink:0;">
                        <span style="color:#64748b; font-size:0.72rem;">${escapeHtml(m.time_str || '')}</span>
                        <button type="button" data-user-id="${escapeHtml(cleanId)}" data-platform="${escapeHtml(m._platform)}" onclick="sendHostGreetingForMember(this.dataset.userId, this.dataset.platform)" style="background:#fdf2f8; border:1px solid #f9a8d4; color:#be185d; font-size:0.73rem; font-weight:800; padding:4px 9px; border-radius:6px; cursor:pointer;">🗣️ 인사 보내기</button>
                    </div>
                </div>
            `;
        }).join('');
    }

    async function sendHostGreetingForMember(userId, platform = 'YOUTUBE') {
        const cleanId = String(userId || '시청자').replace(/^@+/, '');
        const platName = platform === 'TIKTOK' ? '틱톡' : (platform === 'INSTAGRAM' ? '인스타' : '유튜브');
        const cueText = `👋 지금 ${platName}에 접속하신 @${cleanId}님 반갑습니다! 이름 불러드리며 환영 인사 부탁드려요!`;
        try {
            const { ok, data } = await safeFetchJson('/api/host/cue', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ cue_text: cueText, priority: 'NORMAL' })
            });
            if (!ok) {
                toast(data.message || '환영 인사 전송에 실패했습니다.');
                return;
            }
            toast(`🗣️ @${cleanId}님 환영 인사를 쇼호스트 화면에 전송했습니다.`);
            syncHostStudioMonitor();
        } catch (e) {
            toast('환영 인사 전송 오류: ' + (e && e.message ? e.message : ''));
        }
    }

    // ------------------------------------------------------------------
    // 6. 채팅 스트림 렌더링 & 무결성 검증
    // ------------------------------------------------------------------
    function getCanonicalChatId(chat) {
        if (!chat) return '';
        if (chat.db_id !== undefined && chat.db_id !== null) return `db_${chat.db_id}`;
        if (chat.id !== undefined && chat.id !== null) return String(chat.id);
        return `${chat.time || ''}_${chat.user || ''}_${chat.message || ''}`;
    }

    function getNumericDbId(chat) {
        if (!chat) return 0;
        if (typeof chat.db_id === 'number') return chat.db_id;
        const cid = String(chat.id || '');
        if (cid.startsWith('db_')) {
            const n = parseInt(cid.slice(3), 10);
            if (!isNaN(n)) return n;
        }
        return 0;
    }

    const OUTBOUND_SNS_LIST = ['YOUTUBE', 'TIKTOK', 'INSTAGRAM'];
    const OUTBOUND_LABEL_MAP = { YOUTUBE: '유튜브', TIKTOK: '틱톡', INSTAGRAM: '인스타', LIVE: '공식 안내' };
    const OUTBOUND_ICON_MAP = { YOUTUBE: '▶️', TIKTOK: '🎵', INSTAGRAM: '📸', LIVE: '📡' };
    let selectedChatTargets = new Set(OUTBOUND_SNS_LIST);
    let latestOutboundChannels = {
        YOUTUBE: { state: 'NOT_CONNECTED', connected: false, label: '미연결' },
        TIKTOK: { state: 'NOT_CONNECTED', connected: false, label: '미연결' },
        INSTAGRAM: { state: 'NOT_CONNECTED', connected: false, label: '미연결' },
    };

    function loadSavedChatTargets() {
        try {
            const raw = localStorage.getItem(tKey('live_chat_target_platforms'));
            if (!raw) return;
            const parsed = JSON.parse(raw);
            if (Array.isArray(parsed)) {
                const valid = parsed.map((x) => String(x || '').trim().toUpperCase()).filter((x) => OUTBOUND_SNS_LIST.includes(x));
                if (valid.length > 0) {
                    selectedChatTargets = new Set(valid);
                }
            }
        } catch (e) {}
    }

    function saveChatTargets() {
        try {
            localStorage.setItem(tKey('live_chat_target_platforms'), JSON.stringify(Array.from(selectedChatTargets)));
        } catch (e) {}
    }

    function syncChatTargetChipsUI() {
        const allSelected = OUTBOUND_SNS_LIST.every((p) => selectedChatTargets.has(p));
        const btnAll = document.getElementById('btnChatTargetAll');
        const btnYt = document.getElementById('btnChatTargetYoutube');
        const btnTt = document.getElementById('btnChatTargetTiktok');
        const btnIg = document.getElementById('btnChatTargetInstagram');
        if (btnAll) btnAll.classList.toggle('is-selected', allSelected);
        if (btnYt) btnYt.classList.toggle('is-selected', selectedChatTargets.has('YOUTUBE'));
        if (btnTt) btnTt.classList.toggle('is-selected', selectedChatTargets.has('TIKTOK'));
        if (btnIg) btnIg.classList.toggle('is-selected', selectedChatTargets.has('INSTAGRAM'));

        const platSelect = document.getElementById('liveChatPlatformSelect');
        if (platSelect && platSelect.value !== 'LIVE') {
            if (allSelected) {
                platSelect.value = 'ALL';
            } else if (selectedChatTargets.size === 1) {
                platSelect.value = Array.from(selectedChatTargets)[0];
            } else {
                platSelect.value = 'ALL';
            }
        }
        updateChatTargetConnectHintVisibility();
    }

    function updateChatTargetConnectHintVisibility() {
        const hintBtn = document.getElementById('btnChatTargetConnectHint');
        if (!hintBtn) return;
        const missing = Array.from(selectedChatTargets).filter((p) => {
            const st = latestOutboundChannels && latestOutboundChannels[p];
            return !st || !st.connected;
        });
        if (missing.length > 0) {
            hintBtn.style.display = 'inline-flex';
            if (missing.includes('YOUTUBE')) {
                const ytState = String((latestOutboundChannels && latestOutboundChannels.YOUTUBE && latestOutboundChannels.YOUTUBE.state) || 'NOT_CONNECTED').toUpperCase();
                hintBtn.innerText = ytState === 'LOGIN_REQUIRED'
                    ? '🔑 PC 유튜브 로그인 열기'
                    : (missing.length === 1 ? '🔑 PC 유튜브 연결' : `🔑 PC ${missing.map((p) => OUTBOUND_LABEL_MAP[p] || p).join('·')} 연결`);
            } else {
                const names = missing.map((p) => OUTBOUND_LABEL_MAP[p] || p).join('·');
                hintBtn.innerText = `🔌 ${names} 연결`;
            }
        } else {
            hintBtn.style.display = 'none';
        }
    }

    let autoIncludedYoutubeThisSession = false;
    function ensureYoutubeTargetIfActive(isYtActive) {
        if (!isYtActive) {
            autoIncludedYoutubeThisSession = false;
            return;
        }
        if (autoIncludedYoutubeThisSession) return;
        if (selectedChatTargets.has('YOUTUBE')) {
            autoIncludedYoutubeThisSession = true;
            return;
        }
        const hasAnyReadySelected = Array.from(selectedChatTargets).some((p) => {
            const st = latestOutboundChannels && latestOutboundChannels[p];
            return !!(st && st.connected);
        });
        if (!hasAnyReadySelected) {
            selectedChatTargets.add('YOUTUBE');
            autoIncludedYoutubeThisSession = true;
            saveChatTargets();
            syncChatTargetChipsUI();
            if (typeof toast === 'function') {
                toast('▶️ 유튜브 라이브가 활성화되어 채팅 발송 대상에 유튜브를 자동 포함했습니다.');
            }
        }
    }

    let ytModalPollTimer = null;
    let ytModalAwaitingConnect = false;
    let ytModalPrevConnected = false;

    function getYoutubeModalSuppressFlag() {
        try {
            return sessionStorage.getItem('yt_outbound_modal_suppress') === '1';
        } catch (e) {
            return false;
        }
    }

    function toggleYtModalSuppressAuto(checked) {
        try {
            if (checked) {
                sessionStorage.setItem('yt_outbound_modal_suppress', '1');
            } else {
                sessionStorage.removeItem('yt_outbound_modal_suppress');
            }
        } catch (e) {}
    }

    function syncYoutubeOutboundModalStatusUI() {
        const ytInfo = (latestOutboundChannels && latestOutboundChannels.YOUTUBE) || {};
        const st = String(ytInfo.state || 'NOT_CONNECTED').toUpperCase();
        const isConn = !!(ytInfo.connected || st === 'READY');
        const pendingCnt = Number(ytInfo.pending_retry_count || 0);

        const stEl = document.getElementById('ytModalConnStatusText');
        if (stEl) {
            stEl.classList.remove('is-off', 'is-login', 'is-ready');
            if (isConn) {
                stEl.classList.add('is-ready');
                if (ytInfo.via === 'social_stream_ninja') {
                    stEl.innerText = '✅ Social Stream Ninja 연동됨 (즉시 전송)';
                } else if (ytInfo.via === 'youtube_oauth_api') {
                    stEl.innerText = '✅ YouTube API 연동됨';
                } else {
                    stEl.innerText = '✅ 이 PC Chrome 연결됨';
                }
            } else if (st === 'LOGIN_REQUIRED') {
                stEl.classList.add('is-login');
                stEl.innerText = '🟡 로그인 대기 중 (Ninja 설정 또는 로그인 완료해 주세요)';
            } else {
                stEl.classList.add('is-off');
                stEl.innerText = '⚪ 미연결 (관리자 채팅이 유튜브에 전송되지 않음)';
            }
        }

        const pcSub = document.getElementById('ytModalPcLoginSub');
        if (pcSub) {
            if (ytInfo.same_pc_agent === false) {
                pcSub.innerText = '⚠️ 현재 접속하신 PC에는 로컬 에이전트가 없어 다른 PC에 창을 열지 않습니다. 위의 Ninja를 사용해 주세요.';
            } else {
                pcSub.innerText = '현재 접속하신 PC에 로컬 에이전트가 실행 중일 때만 로그인 창을 엽니다.';
            }
        }

        const ninjaBtn = document.getElementById('btnChatNinjaConfig');
        if (ninjaBtn) {
            const ninjaOn = !!(ytInfo.ninja_connected || ytInfo.via === 'social_stream_ninja');
            ninjaBtn.classList.toggle('is-active', ninjaOn);
            ninjaBtn.innerText = ninjaOn ? '🥷 Ninja 연결됨' : '🥷 Ninja 설정';
        }

        const pendEl = document.getElementById('ytModalPendingCount');
        if (pendEl) {
            if (pendingCnt > 0) {
                pendEl.style.display = 'inline-flex';
                pendEl.innerText = `⏳ 자동 재전송 대기 ${pendingCnt}건`;
            } else {
                pendEl.style.display = 'none';
            }
        }

        const chk = document.getElementById('chkYtModalSuppressAuto');
        if (chk) chk.checked = getYoutubeModalSuppressFlag();

        const modal = document.getElementById('ytOutboundConnectModal');
        const modalOpen = !!(modal && modal.classList.contains('active'));
        if (modalOpen && isConn && (ytModalAwaitingConnect || !ytModalPrevConnected)) {
            ytModalAwaitingConnect = false;
            closeYoutubeOutboundConnectModal();
            if (typeof toast === 'function') {
                toast('✅ 유튜브 연결 완료! 대기 중이던 관리자 채팅을 자동 전송했습니다.');
            }
            scheduleFastOutboundStatusRefresh();
        }
        ytModalPrevConnected = isConn;
    }

    async function loadNinjaOutboundConfigForModal() {
        const inp = document.getElementById('ytModalNinjaSessionInput');
        const chk = document.getElementById('chkYtModalNinjaEnabled');
        const fb = document.getElementById('ytModalNinjaFeedback');
        if (fb) fb.style.display = 'none';
        try {
            const { ok, data } = await safeFetchJson('/api/chat/outbound/ninja');
            if (ok && data && data.status === 'ok') {
                if (inp && !inp.value.trim()) inp.value = data.session_id || '';
                if (chk) chk.checked = data.session_id ? !!data.enabled : true;
                if (data.outbound_channels) updateChatOutboundChannelDots(data.outbound_channels);
            }
        } catch (e) {}
    }

    async function saveNinjaOutboundFromModal(sendTest) {
        const inp = document.getElementById('ytModalNinjaSessionInput');
        const chk = document.getElementById('chkYtModalNinjaEnabled');
        const fb = document.getElementById('ytModalNinjaFeedback');
        const saveBtn = document.getElementById('btnYtModalSaveNinja');
        const testBtn = document.getElementById('btnYtModalTestNinja');
        const rawSid = inp ? inp.value.trim() : '';
        const enabled = sendTest ? true : (chk ? !!chk.checked : true);
        if (enabled && !rawSid) {
            if (fb) {
                fb.style.display = 'block';
                fb.innerText = '⚠️ Social Stream Ninja 세션 ID 또는 Dock URL을 입력해 주세요.';
            }
            if (inp) inp.focus();
            return;
        }
        if (saveBtn) saveBtn.disabled = true;
        if (testBtn) testBtn.disabled = true;
        try {
            const payload = { session_id: rawSid, enabled: enabled };
            if (sendTest) {
                payload.test_message = '📢 [테스트] Social Stream Ninja 채팅 연동 확인!';
                payload.target = 'YOUTUBE';
            }
            const { ok, data } = await safeFetchJson('/api/chat/outbound/ninja', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload),
            });
            if (!ok || !data || data.status !== 'ok') {
                const msg = (data && data.message) || 'Ninja 설정 저장에 실패했습니다.';
                if (fb) { fb.style.display = 'block'; fb.innerText = '⚠️ ' + msg; }
                toast(msg);
                return;
            }
            if (inp) inp.value = data.session_id || '';
            if (chk) chk.checked = !!data.enabled;
            if (data.outbound_channels) updateChatOutboundChannelDots(data.outbound_channels);
            if (Array.isArray(data.recent_chats)) {
                mergeChatsIntoCache(data.recent_chats);
                renderChatStream(true);
            }
            const flushedN = Number(data.flushed || 0);
            if (sendTest) {
                if (data.test_ok) {
                    const msg = '✅ 테스트 메시지를 유튜브로 전송했습니다!' + (flushedN > 0 ? ` (대기 ${flushedN}건 자동 전송)` : '');
                    if (fb) { fb.style.display = 'block'; fb.innerText = msg; }
                    toast(msg);
                } else {
                    const errMsg = '⚠️ ' + (data.test_detail || '테스트 전송 실패 (확장에서 Remote API Control을 켜 주세요)');
                    if (fb) { fb.style.display = 'block'; fb.innerText = errMsg; }
                    toast(errMsg);
                }
            } else if (data.connected) {
                const msg = flushedN > 0
                    ? `✅ Social Stream Ninja 연동 완료! 대기 채팅 ${flushedN}건을 자동 전송했습니다.`
                    : '✅ Social Stream Ninja 연동 완료! 이제 관리자 채팅이 바로 전송됩니다.';
                if (fb) { fb.style.display = 'block'; fb.innerText = msg; }
                toast(msg);
                closeYoutubeOutboundConnectModal();
            } else {
                if (fb) { fb.style.display = 'block'; fb.innerText = 'Social Stream Ninja 송출이 비활성화되었습니다.'; }
                toast('Social Stream Ninja 송출이 비활성화되었습니다.');
            }
        } catch (err) {
            if (fb) { fb.style.display = 'block'; fb.innerText = '오류: ' + err.message; }
            toast('Ninja 연결 오류: ' + err.message);
        } finally {
            if (saveBtn) saveBtn.disabled = false;
            if (testBtn) testBtn.disabled = false;
        }
    }

    function openYoutubeOutboundConnectModal(reason) {
        const modal = document.getElementById('ytOutboundConnectModal');
        if (!modal) return;
        const ytInfo = (latestOutboundChannels && latestOutboundChannels.YOUTUBE) || {};
        ytModalPrevConnected = !!(ytInfo.connected || String(ytInfo.state || '').toUpperCase() === 'READY');
        if (reason === 'LOGIN_REQUIRED') ytModalAwaitingConnect = true;
        syncYoutubeOutboundModalStatusUI();
        loadNinjaOutboundConfigForModal();
        modal.classList.add('active');
        modal.style.display = 'flex';
        if (ytModalPollTimer) {
            clearInterval(ytModalPollTimer);
            ytModalPollTimer = null;
        }
        ytModalPollTimer = setInterval(() => {
            const m = document.getElementById('ytOutboundConnectModal');
            if (!m || !m.classList.contains('active')) {
                clearInterval(ytModalPollTimer);
                ytModalPollTimer = null;
                return;
            }
            fetchDashboardData(true);
        }, 1500);
    }

    function closeYoutubeOutboundConnectModal() {
        const modal = document.getElementById('ytOutboundConnectModal');
        if (modal) {
            modal.classList.remove('active');
            modal.style.display = 'none';
        }
        if (ytModalPollTimer) {
            clearInterval(ytModalPollTimer);
            ytModalPollTimer = null;
        }
    }

    async function triggerYoutubePcChromeLoginFromModal() {
        const btn = document.getElementById('btnYtModalPcLogin');
        if (btn) btn.disabled = true;
        ytModalAwaitingConnect = true;
        try {
            const { ok, data } = await safeFetchJson('/api/chat/outbound/connect', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ platforms: ['YOUTUBE'] }),
            });
            if (ok && data.status === 'remote_agent_mismatch') {
                ytModalAwaitingConnect = false;
                if (data.outbound_channels) updateChatOutboundChannelDots(data.outbound_channels);
                toast(data.message || '현재 PC에는 로컬 에이전트가 없어 다른 PC에 창을 열지 않았습니다. 위의 Social Stream Ninja를 사용해 주세요.');
                const nInp = document.getElementById('ytModalNinjaSessionInput');
                if (nInp) nInp.focus();
            } else if (ok && data.status === 'ok') {
                if (data.outbound_channels) updateChatOutboundChannelDots(data.outbound_channels);
                toast(data.message || '🖥️ 이 PC Chrome 유튜브 로그인 창을 열었습니다. 로그인 완료 시 대기 채팅이 자동 전송됩니다.');
            } else {
                toast((data && data.message) || 'PC Chrome 유튜브 로그인 창 열기에 실패했습니다.');
            }
        } catch (err) {
            toast('PC Chrome 연결 오류: ' + err.message);
        } finally {
            if (btn) btn.disabled = false;
        }
    }

    async function triggerYoutubeOAuthFromModal() {
        const btn = document.getElementById('btnYtModalOAuth');
        if (btn) btn.disabled = true;
        try {
            const { ok, data } = await safeFetchJson('/api/youtube/oauth/config');
            if (ok && data && data.status === 'ok' && data.configured) {
                ytModalAwaitingConnect = true;
                if (typeof global.startYouTubeOAuthFlow === 'function') {
                    global.startYouTubeOAuthFlow();
                    toast('☁️ Google OAuth 인증 창을 열었습니다. 완료 즉시 대기 채팅이 자동 전송됩니다.');
                    return;
                }
            }
        } catch (e) {} finally {
            if (btn) btn.disabled = false;
        }
        closeYoutubeOutboundConnectModal();
        const acc = document.getElementById('ytOAuthAccordion');
        if (acc) {
            acc.open = true;
            try {
                acc.scrollIntoView({ behavior: 'smooth', block: 'center' });
            } catch (e) {}
        }
        toast('🔑 Google OAuth Client ID·Secret을 1회 저장한 뒤 [구글 계정 1회 인증]을 눌러 주세요.');
    }

    async function retryOutboundChat(chatId, platform) {
        const plat = String(platform || 'YOUTUBE').toUpperCase();
        const body = { platform: plat };
        if (chatId !== undefined && chatId !== null && String(chatId).trim() !== '') {
            const nId = Number(chatId);
            if (Number.isFinite(nId) && nId > 0) body.chat_id = nId;
        }
        try {
            const { ok, data } = await safeFetchJson('/api/chat/outbound/retry', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(body),
            });
            if (!ok || data.status === 'error') {
                toast((data && data.message) || '재전송 요청에 실패했습니다.');
                return;
            }
            if (data.outbound_channels) updateChatOutboundChannelDots(data.outbound_channels);
            if (Array.isArray(data.recent_chats)) {
                mergeChatsIntoCache(data.recent_chats);
                renderChatStream(true);
            }
            if (data.retried) {
                toast(`⏳ ${OUTBOUND_LABEL_MAP[plat] || plat} 채팅을 다시 전송하고 있습니다.`);
                scheduleFastOutboundStatusRefresh();
            } else if (Array.isArray(data.unconnected_platforms) && data.unconnected_platforms.includes('YOUTUBE')) {
                toast('⚠️ 유튜브가 아직 미연결 상태입니다. 먼저 로그인 또는 OAuth를 연결해 주세요.');
                openYoutubeOutboundConnectModal('NOT_CONNECTED');
            } else {
                toast('재전송 요청이 처리되었습니다.');
            }
        } catch (err) {
            toast('재전송 오류: ' + err.message);
        }
    }

    function updateChatOutboundChannelDots(outboundChannels) {
        if (!outboundChannels || typeof outboundChannels !== 'object') return;
        latestOutboundChannels = outboundChannels;
        const dotMap = {
            YOUTUBE: 'dotChatTargetYoutube',
            TIKTOK: 'dotChatTargetTiktok',
            INSTAGRAM: 'dotChatTargetInstagram',
        };
        OUTBOUND_SNS_LIST.forEach((p) => {
            const info = outboundChannels[p] || {};
            const dot = document.getElementById(dotMap[p]);
            if (!dot) return;
            const st = String(info.state || 'NOT_CONNECTED').toUpperCase();
            dot.classList.remove('is-ready', 'is-login', 'is-off');
            if (st === 'READY') {
                dot.classList.add('is-ready');
                dot.title = `${OUTBOUND_LABEL_MAP[p]} 연결됨`;
            } else if (st === 'LOGIN_REQUIRED') {
                dot.classList.add('is-login');
                dot.title = `${OUTBOUND_LABEL_MAP[p]} 로그인 필요`;
            } else {
                dot.classList.add('is-off');
                dot.title = `${OUTBOUND_LABEL_MAP[p]} 브라우저 미연결`;
            }
        });
        updateChatTargetConnectHintVisibility();
        syncYoutubeOutboundModalStatusUI();
    }

    function toggleChatTargetPlatform(target) {
        const key = String(target || '').trim().toUpperCase();
        if (key === 'ALL') {
            selectedChatTargets = new Set(OUTBOUND_SNS_LIST);
        } else if (OUTBOUND_SNS_LIST.includes(key)) {
            if (selectedChatTargets.has(key)) {
                if (selectedChatTargets.size <= 1) {
                    toast('최소 1개 이상의 발송 SNS를 선택해 주세요.');
                    return;
                }
                selectedChatTargets.delete(key);
            } else {
                selectedChatTargets.add(key);
            }
        }
        saveChatTargets();
        syncChatTargetChipsUI();
    }

    function onLiveChatPlatformSelectChange(val) {
        const upper = String(val || '').trim().toUpperCase();
        if (upper === 'ALL') {
            selectedChatTargets = new Set(OUTBOUND_SNS_LIST);
        } else if (OUTBOUND_SNS_LIST.includes(upper)) {
            selectedChatTargets = new Set([upper]);
        }
        saveChatTargets();
        syncChatTargetChipsUI();
    }

    async function connectUnconnectedChatTargets() {
        const missing = Array.from(selectedChatTargets).filter((p) => {
            const st = latestOutboundChannels && latestOutboundChannels[p];
            return !st || !st.connected;
        });
        if (missing.includes('YOUTUBE') && missing.length === 1) {
            const ytState = String((latestOutboundChannels && latestOutboundChannels.YOUTUBE && latestOutboundChannels.YOUTUBE.state) || 'NOT_CONNECTED').toUpperCase();
            openYoutubeOutboundConnectModal(ytState);
            return;
        }
        const targets = missing.length > 0 ? missing : Array.from(OUTBOUND_SNS_LIST);
        const hintBtn = document.getElementById('btnChatTargetConnectHint');
        if (hintBtn) hintBtn.disabled = true;
        try {
            const { ok, data } = await safeFetchJson('/api/chat/outbound/connect', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ platforms: targets }),
            });
            if (ok && data.status === 'ok') {
                if (data.outbound_channels) updateChatOutboundChannelDots(data.outbound_channels);
                toast(`🔌 ${targets.map((p) => OUTBOUND_LABEL_MAP[p] || p).join('·')} 내장 브라우저를 열었습니다. 로그인 후 채팅방이 열리면 즉시 발송됩니다.`);
            } else {
                toast(data.message || '내장 브라우저 연결에 실패했습니다.');
            }
        } catch (err) {
            toast('브라우저 연결 오류: ' + err.message);
        } finally {
            if (hintBtn) hintBtn.disabled = false;
        }
    }

    function renderOutboundStatusBadgesHtml(outboundStatus, chatId) {
        if (!outboundStatus || typeof outboundStatus !== 'object') return '';
        const entries = Object.entries(outboundStatus).filter(([k, v]) => k && v && typeof v === 'object');
        if (entries.length === 0) return '';
        const numericId = Number(chatId);
        const safeChatIdArg = (Number.isFinite(numericId) && numericId > 0) ? String(numericId) : 'null';
        return entries.map(([pKey, info]) => {
            const plat = String(pKey).toUpperCase();
            const icon = OUTBOUND_ICON_MAP[plat] || '📡';
            const name = OUTBOUND_LABEL_MAP[plat] || plat;
            const st = String(info.status || '').toUpperCase();
            let cls = 'chat-outbound-pill';
            let badgeText = info.detail || st;
            let clickAttr = '';
            if (st === 'SENT') {
                cls += ' is-sent';
                const latStr = (typeof info.latency_ms === 'number' && !isNaN(info.latency_ms)) ? ` ${Math.round(info.latency_ms)}ms` : '';
                badgeText = `✅ ${name} 전송됨${latStr}`;
            } else if (st === 'QUEUED') {
                cls += ' is-queued';
                badgeText = `⏳ ${name} 전송중`;
            } else if (st === 'LOGIN_REQUIRED') {
                cls += ' is-login-wait is-actionable';
                if (plat === 'YOUTUBE') {
                    badgeText = '🟡 유튜브 로그인 대기 · 클릭';
                    clickAttr = ` onclick="openYoutubeOutboundConnectModal('LOGIN_REQUIRED')"`;
                } else {
                    badgeText = `🟡 ${name} 로그인 필요`;
                }
            } else if (st === 'NOT_CONNECTED') {
                cls += ' is-unconnected is-actionable';
                if (plat === 'YOUTUBE') {
                    badgeText = '⚠️ 유튜브 미전송 · 연결 필요';
                    clickAttr = ` onclick="openYoutubeOutboundConnectModal('NOT_CONNECTED')"`;
                } else {
                    badgeText = `⚪ ${name} 미연결`;
                }
            } else if (st === 'FAILED') {
                cls += ' is-failed is-actionable';
                badgeText = `❌ ${name} 전송 실패 · 재시도`;
                clickAttr = ` onclick="retryOutboundChat(${safeChatIdArg}, '${escapeHtml(plat)}')"`;
            } else {
                badgeText = `${icon} ${name} ${badgeText}`;
            }
            const titleAttr = escapeHtml(info.detail || badgeText);
            return `<span class="${cls}" title="${titleAttr}"${clickAttr}>${escapeHtml(badgeText)}</span>`;
        }).join('');
    }

    function scheduleFastOutboundStatusRefresh() {
        setTimeout(() => { fetchDashboardData(true); }, 350);
    }

    function formatPlatformLabel(chat) {
        const rawName = String(chat.platform_name || chat.platform || '').trim();
        const upper = String(chat.platform || rawName).toUpperCase();
        const targets = Array.isArray(chat.target_platforms) ? chat.target_platforms.map((x) => String(x || '').toUpperCase()).filter((x) => OUTBOUND_SNS_LIST.includes(x)) : [];
        if (upper === 'ALL' || targets.length > 1) {
            if (targets.length === 3) return '🌐 전체(3사)';
            if (targets.length > 1) return `🌐 ${targets.map((p) => OUTBOUND_LABEL_MAP[p] || p).join('·')}`;
            return '🌐 전체(3사)';
        }
        if (upper.includes('YOU')) return '유튜브';
        if (upper.includes('INSTA')) return '인스타';
        if (upper.includes('TIK')) return '틱톡';
        if (upper.includes('FACE')) return '페이스북';
        if (upper === 'LIVE') return '공식 안내';
        return rawName || '라이브';
    }

    function buildChatRowElement(chat, isNew = false) {
        const chatId = getCanonicalChatId(chat);
        const catLower = (chat.category || 'CHAT').toLowerCase();
        let badgeClass = 'badge-other';
        const pUpper = (chat.platform || '').toUpperCase();
        if (pUpper === 'ALL') badgeClass = 'badge-all';
        else if (pUpper.includes('YOU')) badgeClass = 'badge-youtube';
        else if (pUpper.includes('INSTA')) badgeClass = 'badge-instagram';
        else if (pUpper.includes('TIK')) badgeClass = 'badge-tiktok';
        else if (pUpper.includes('FACE')) badgeClass = 'badge-facebook';

        const userStr = String(chat.user || '시청자');
        const isOfficialChat = userStr.startsWith('📢') || userStr.startsWith('🎤');
        let catLabel = isOfficialChat ? '📢 공식채팅' : '일반';
        if (chat.category === 'ORDER') catLabel = '🛒 주문';
        else if (chat.category === 'QUESTION') catLabel = '❓ 문의';

        let replyBlock = '';
        const safeChatAttrId = escapeHtml(chatId);
        const safeRuleNameEsc = escapeHtml(chat.matched_rule_name || '');
        if (chat.reply) {
            const isAdmin = chat.reply_by === 'ADMIN';
            const isAuto = chat.reply_by === 'AUTO' || chat.reply_status === 'AUTO_SENT';
            const replyIcon = isAdmin ? '💬' : (isAuto ? '⚡' : '🤖');
            const ruleBadgeSuffix = (isAuto && safeRuleNameEsc) ? ` · ${safeRuleNameEsc}` : '';
            const replyTitle = isAdmin
                ? '<strong style="color: #047857;">[관리자 직접 답변]</strong>'
                : (isAuto
                    ? `<strong style="color: #3730a3;">[자동답변${ruleBadgeSuffix}]</strong>`
                    : '<strong style="color: #0284c7;">[자동 안내]</strong>');
            const replyClass = isAdmin ? 'chat-row-reply admin-reply' : (isAuto ? 'chat-row-reply auto-reply' : 'chat-row-reply');
            replyBlock = `
                <div class="${replyClass}" id="replyDisplay_${safeChatAttrId}">
                    <span>${replyIcon}</span>
                    <div>${replyTitle} ${escapeHtml(chat.reply)}</div>
                </div>
            `;
        } else {
            replyBlock = `<div id="replyDisplay_${safeChatAttrId}"></div>`;
        }

        let suggestionBlock = '';
        if (!chat.reply && chat.suggested_reply && chat.reply_status === 'SUGGESTED') {
            const safeSugText = escapeHtml(chat.suggested_reply);
            const safeRuleIdAttr = chat.matched_rule_id != null ? String(chat.matched_rule_id) : '';
            const safeUserForSug = escapeHtml(chat.user || '시청자');
            const safeMsgForSug = escapeHtml(String(chat.message || '').replace(/\r?\n/g, ' '));
            suggestionBlock = `
                <div class="chat-suggestion-box" id="suggestionBox_${safeChatAttrId}">
                    <div class="chat-suggestion-header">
                        <span>💡 추천 답변${safeRuleNameEsc ? ' · ' + safeRuleNameEsc : ''}</span>
                        <span style="font-size:0.68rem; color:#6366f1;">승인 전 미발송</span>
                    </div>
                    <div class="chat-suggestion-text">${safeSugText}</div>
                    <div class="chat-suggestion-actions">
                        <button type="button" class="btn-suggestion-approve" data-chat-id="${safeChatAttrId}" data-rule-id="${escapeHtml(safeRuleIdAttr)}" data-user="${safeUserForSug}" data-msg="${safeMsgForSug}" data-reply="${safeSugText}" onclick="approveSuggestedReply(this.dataset.chatId, this.dataset.reply, this.dataset.user, this.dataset.msg, this.dataset.ruleId)">⚡ 바로 전송</button>
                        <button type="button" class="btn-suggestion-edit" data-chat-id="${safeChatAttrId}" data-reply="${safeSugText}" onclick="editSuggestedReply(this.dataset.chatId, this.dataset.reply)">✏️ 수정 후 전송</button>
                        <button type="button" class="btn-suggestion-dismiss" data-chat-id="${safeChatAttrId}" onclick="dismissSuggestedReply(this.dataset.chatId)">✕ 무시</button>
                    </div>
                </div>
            `;
        }

        let orderActionBlock = '';
        if (chat.category === 'ORDER' && chat.order_id) {
            const safeOrderId = Number(chat.order_id);
            const safeBuyerAttr = escapeHtml(chat.user || '시청자');
            const safeItemAttr = escapeHtml(chat.item_name || '상품');
            const safeColorAttr = escapeHtml(chat.color || '-');
            const safeSizeAttr = escapeHtml(chat.size || '-');
            const safeQtyVal = Number(chat.quantity || 1);
            const safeTotalVal = Number(chat.total_price || 0);

            const copyBtn = `
                <button type="button" data-buyer="${safeBuyerAttr}" data-item="${safeItemAttr}" data-color="${safeColorAttr}" data-size="${safeSizeAttr}" data-qty="${safeQtyVal}" data-total="${safeTotalVal}" onclick="copyPaymentGuide(this.dataset.buyer, this.dataset.item, this.dataset.color, this.dataset.size, Number(this.dataset.qty), Number(this.dataset.total))" style="background:#eef2ff; color:#3730a3; border:1px solid #c7d2fe; padding:4px 8px; border-radius:6px; font-size:0.72rem; cursor:pointer; font-weight:700;">
                    📋 결제안내 복사
                </button>
            `;

            if (chat.order_status === 'CONFIRMED') {
                orderActionBlock = `
                    <div style="margin-top: 8px; display: flex; align-items: center; justify-content: space-between; background: #ecfdf5; border: 1px solid #6ee7b7; border-radius: 8px; padding: 6px 10px; gap:6px; flex-wrap:wrap;">
                        <span style="font-size: 0.78rem; color: #047857; font-weight: 800;">✅ 관리자 확인 완료 (재고 차감됨)</span>
                        <div style="display: flex; gap: 5px; align-items: center; flex-wrap: wrap;">
                            ${copyBtn}
                            <button type="button" onclick="updateOrderStatus(${safeOrderId}, 'PAID')" style="background:#d1fae5; color:#065f46; border:1px solid #10b981; padding:4px 8px; border-radius:6px; font-size:0.72rem; font-weight:700; cursor:pointer;">
                                💰 입금확인
                            </button>
                            <span style="font-size: 0.72rem; color: #64748b;">#${safeOrderId}</span>
                        </div>
                    </div>
                `;
            } else if (chat.order_status === 'REJECTED') {
                orderActionBlock = `
                    <div style="margin-top: 8px; display: flex; align-items: center; justify-content: space-between; background: #fef2f2; border: 1px solid #fecaca; border-radius: 8px; padding: 6px 10px;">
                        <span style="font-size: 0.78rem; color: #b91c1c; font-weight: 700;">❌ 주문 반려됨 (재고 유지)</span>
                        <span style="font-size: 0.72rem; color: #64748b;">주문번호 #${safeOrderId}</span>
                    </div>
                `;
            } else {
                orderActionBlock = `
                    <div style="margin-top: 8px; display: flex; align-items: center; justify-content: space-between; background: #fffbeb; border: 1px solid #fcd34d; border-radius: 8px; padding: 6px 10px; gap: 8px; flex-wrap: wrap;">
                        <span style="font-size: 0.78rem; color: #b45309; font-weight: 800;">⏳ 주문 대기 중 (재고 미차감)</span>
                        <div style="display: flex; gap: 6px; flex-wrap: wrap;">
                            ${copyBtn}
                            <button type="button" onclick="confirmOrderFromChat(${safeOrderId}, this)" style="background: linear-gradient(135deg, #10b981, #059669); color: #fff; border: none; padding: 5px 12px; border-radius: 6px; font-size: 0.76rem; font-weight: 800; cursor: pointer;">
                                ✅ 확인 및 재고 차감
                            </button>
                            <button type="button" onclick="rejectOrderFromChat(${safeOrderId}, this)" style="background: #fef2f2; color: #b91c1c; border: 1px solid #fca5a5; padding: 5px 9px; border-radius: 6px; font-size: 0.75rem; font-weight: 700; cursor: pointer;">
                                ❌ 반려
                            </button>
                        </div>
                    </div>
                `;
            }
        }

        const newestTag = isNew ? '<span style="background:#fef2f2; color:#dc2626; border:1px solid #fecaca; font-size:0.65rem; font-weight:900; padding:1px 5px; border-radius:4px;">새 댓글</span>' : '';
        const officialBadge = isOfficialChat
            ? '<span style="background:#ecfdf5; border:1px solid #6ee7b7; color:#047857; font-size:0.68rem; font-weight:800; padding:1px 6px; border-radius:4px;">📢 공식</span>'
            : '';

        const row = document.createElement('div');
        row.className = `chat-row ${catLower} ${isOfficialChat ? 'official-chat' : ''} ${isNew ? 'chat-row-enter' : ''}`;
        row.setAttribute('data-chat-id', chatId);

        const safeUserAttr = escapeHtml(chat.user || '시청자');
        const safeMsgAttr = escapeHtml(String(chat.message || '').replace(/\r?\n/g, ' '));
        const originPlatUp = String(chat.platform || '').toUpperCase();
        const originTargetText = OUTBOUND_SNS_LIST.includes(originPlatUp)
            ? ` · ${OUTBOUND_ICON_MAP[originPlatUp]} ${OUTBOUND_LABEL_MAP[originPlatUp]}로 발송`
            : '';
        const outboundBadgesInner = renderOutboundStatusBadgesHtml(chat.outbound_status, chat.db_id || chat.id);
        const outboundBadgesBlock = `<div class="chat-outbound-badges" id="outboundBadges_${safeChatAttrId}"${outboundBadgesInner ? '' : ' style="display:none;"'}>${outboundBadgesInner}</div>`;
        const inlineReplyBlock = `
            <div id="replyBox_${safeChatAttrId}" class="inline-reply-box" style="display: none;">
                <div style="display:flex; justify-content:space-between; align-items:center;">
                    <span style="font-size:0.75rem; color:#2563eb; font-weight:800;">
                        💬 @${escapeHtml(chat.user)}님에게 바로 답변${originTargetText}
                    </span>
                    <span style="font-size:0.72rem; color:#64748b; cursor:pointer;" data-chat-id="${safeChatAttrId}" onclick="toggleInlineReply(this.dataset.chatId, event)">✕ 닫기</span>
                </div>
                <div class="quick-chips-row">
                    <button type="button" class="quick-chip" data-chat-id="${safeChatAttrId}" onclick="applyQuickChip(this.dataset.chatId, '방송 특가 할인 혜택이 적용됩니다! 지금 주문하세요!')">⚡ 방송 특가</button>
                    <button type="button" class="quick-chip" data-chat-id="${safeChatAttrId}" onclick="applyQuickChip(this.dataset.chatId, '주문 확인 완료되었습니다. 방송 후 즉시 출고됩니다!')">📦 주문 확인</button>
                    <button type="button" class="quick-chip" data-chat-id="${safeChatAttrId}" onclick="applyQuickChip(this.dataset.chatId, '평소 착용하시는 정사이즈로 주문하시는 것을 추천드립니다!')">📏 정사이즈 추천</button>
                    <button type="button" class="quick-chip" data-chat-id="${safeChatAttrId}" onclick="applyQuickChip(this.dataset.chatId, '실시간 잔여 재고가 얼마 남지 않았으니 서둘러 주세요!')">🚨 품절 임박</button>
                </div>
                <div class="reply-input-group">
                    <input type="text" id="replyInput_${safeChatAttrId}" class="reply-input form-control" placeholder="답변 내용을 입력하고 Enter를 누르세요..." data-chat-id="${safeChatAttrId}" data-user="${safeUserAttr}" data-msg="${safeMsgAttr}" onkeydown="handleReplyKey(event, this.dataset.chatId, this.dataset.user, this.dataset.msg)">
                    <button type="button" class="btn-reply-submit" id="replySubmitBtn_${safeChatAttrId}" data-chat-id="${safeChatAttrId}" data-user="${safeUserAttr}" data-msg="${safeMsgAttr}" onclick="submitDirectReply(this.dataset.chatId, this.dataset.user, this.dataset.msg)">
                        전송 ↵
                    </button>
                    <button type="button" class="btn-learn-rule-mini" data-chat-id="${safeChatAttrId}" data-msg="${safeMsgAttr}" onclick="openLearnRuleFromChat(this.dataset.chatId, this.dataset.msg)" title="질문과 답변을 자동 답변 규칙으로 저장">
                        💾 규칙저장
                    </button>
                </div>
            </div>
        `;

        row.innerHTML = `
            <div class="chat-row-header">
                <div class="chat-row-user">
                    <span class="platform-badge ${escapeHtml(badgeClass)}">${escapeHtml(formatPlatformLabel(chat))}</span>
                    <span class="chat-username">${escapeHtml(chat.user)}</span>
                    <span class="chat-time">${escapeHtml(chat.time)}</span>
                    ${newestTag}
                </div>
                <div class="chat-row-actions">
                    <button type="button" class="btn-reply-trigger" style="background:#fdf2f8; border-color:#f9a8d4; color:#be185d;" data-user="${safeUserAttr}" data-msg="${safeMsgAttr}" data-platform="${escapeHtml(chat.platform || 'LIVE')}" onclick="pushQuestionToHost(this.dataset.user, this.dataset.msg, this.dataset.platform)" title="쇼호스트 화면에 이 질문 크게 띄우기">
                        📱 호스트 전달
                    </button>
                    <button type="button" class="btn-reply-trigger" data-chat-id="${safeChatAttrId}" onclick="toggleInlineReply(this.dataset.chatId, event)">
                        💬 바로 답변
                    </button>
                    <span class="cat-tag cat-${escapeHtml(catLower)}">${catLabel}</span>
                </div>
            </div>
            <div class="chat-row-body">
                <div class="chat-row-message">${renderChatHtml(chat.message)}</div>
                ${outboundBadgesBlock}
            </div>
            ${replyBlock}
            ${suggestionBlock}
            ${orderActionBlock}
            ${inlineReplyBlock}
        `;
        return row;
    }

    function mergeChatsIntoCache(incomingChats) {
        if (!Array.isArray(incomingChats) || incomingChats.length === 0) return;
        const existingMap = new Map();
        allChatsCache.forEach((c) => existingMap.set(getCanonicalChatId(c), c));

        const newlyAdded = [];
        let changedExisting = false;
        incomingChats.forEach((c) => {
            const cid = getCanonicalChatId(c);
            c.id = cid;
            if (existingMap.has(cid)) {
                const prev = existingMap.get(cid);
                if (c.reply && c.reply !== prev.reply) {
                    prev.reply = c.reply;
                    prev.reply_by = c.reply_by || prev.reply_by;
                    prev.suggested_reply = '';
                    changedExisting = true;
                }
                if (c.reply_status && c.reply_status !== prev.reply_status) {
                    prev.reply_status = c.reply_status;
                    if (c.reply_status === 'DISMISSED' || c.reply_status === 'ADMIN_SENT') {
                        prev.suggested_reply = '';
                    }
                    changedExisting = true;
                }
                if (c.suggested_reply !== undefined && c.suggested_reply !== prev.suggested_reply && !prev.reply) {
                    prev.suggested_reply = c.suggested_reply;
                    changedExisting = true;
                }
                if (c.matched_rule_id !== undefined) prev.matched_rule_id = c.matched_rule_id;
                if (c.matched_rule_name !== undefined) prev.matched_rule_name = c.matched_rule_name;
                if (c.order_status && c.order_status !== prev.order_status) {
                    prev.order_status = c.order_status;
                    changedExisting = true;
                }
                if (Array.isArray(c.target_platforms) && c.target_platforms.length > 0) {
                    prev.target_platforms = c.target_platforms;
                }
                if (c.outbound_status && typeof c.outbound_status === 'object') {
                    const prevJson = JSON.stringify(prev.outbound_status || {});
                    const nextJson = JSON.stringify(c.outbound_status);
                    if (prevJson !== nextJson) {
                        prev.outbound_status = c.outbound_status;
                        const badgeContainer = document.getElementById(`outboundBadges_${cid}`);
                        if (badgeContainer) {
                            const html = renderOutboundStatusBadgesHtml(c.outbound_status, c.db_id || c.id || cid);
                            badgeContainer.innerHTML = html;
                            badgeContainer.style.display = html ? 'inline-flex' : 'none';
                        } else {
                            changedExisting = true;
                        }
                    }
                }
            } else {
                existingMap.set(cid, c);
                newlyAdded.push(c);
            }
        });
        if (changedExisting && newlyAdded.length === 0) {
            setTimeout(() => renderChatStream(true), 0);
        }

        if (newlyAdded.length > 0) {
            allChatsCache = [...newlyAdded, ...allChatsCache];
            allChatsCache.sort((a, b) => {
                const idA = getNumericDbId(a);
                const idB = getNumericDbId(b);
                if (idA > 0 && idB > 0 && idA !== idB) return idB - idA;
                return 0;
            });
            if (allChatsCache.length > 500) {
                allChatsCache = allChatsCache.slice(0, 500);
            }
        }
    }

    function renderChatStream(forceFullReset = false) {
        const listEl = document.getElementById('chatStreamList');
        if (!listEl) return;
        const autoScrollEl = document.getElementById('autoScrollCheck');
        const shouldScroll = autoScrollEl ? autoScrollEl.checked : false;

        const filtered = allChatsCache.filter((chat) => {
            if (currentBcUserFilter) {
                const uClean = String(chat.user || chat.sender || '').replace(/^@+/, '').trim().toLowerCase();
                if (uClean !== currentBcUserFilter.toLowerCase()) return false;
            }
            if (!matchesChatPlatformFilter(chat, currentPlatformFilter)) return false;
            if (currentFilter === 'ALL') return true;
            return chat.category === currentFilter;
        });

        const filterStateKey = `${currentFilter}|${currentPlatformFilter}|${currentBcUserFilter || ''}`;
        const existingRows = listEl.querySelectorAll('.chat-row');

        if (filtered.length === 0) {
            if (forceFullReset || existingRows.length === 0 || lastRenderedFilter !== filterStateKey) {
                const filterLabelMap = { ALL: '전체', ORDER: '주문', QUESTION: '문의', CHAT: '일반' };
                const platLabelPart = currentPlatformFilter !== 'ALL' ? `${OUTBOUND_LABEL_MAP[currentPlatformFilter] || currentPlatformFilter} / ` : '';
                listEl.innerHTML = `
                    <div class="empty-chat">
                        <div style="font-size: 2rem;">💬</div>
                        <div>선택된 [${currentBcUserFilter ? '@' + escapeHtml(currentBcUserFilter) + ' / ' : ''}${escapeHtml(platLabelPart)}${filterLabelMap[currentFilter] || currentFilter}] 조건의 채팅이 아직 없습니다.</div>
                    </div>
                `;
                lastRenderedFilter = filterStateKey;
                lastRenderedOrder = orderDirection;
            }
            return;
        }

        if (forceFullReset || lastRenderedFilter !== filterStateKey || lastRenderedOrder !== orderDirection) {
            lastRenderedFilter = filterStateKey;
            lastRenderedOrder = orderDirection;
            const displayList = orderDirection === 'NEWEST_FIRST' ? [...filtered] : [...filtered].reverse();
            listEl.innerHTML = '';
            displayList.forEach((chat, idx) => {
                const isNewest = (orderDirection === 'NEWEST_FIRST' && idx === 0);
                listEl.appendChild(buildChatRowElement(chat, isNewest));
            });
            if (shouldScroll) {
                listEl.scrollTop = orderDirection === 'NEWEST_FIRST' ? 0 : listEl.scrollHeight;
            }
            return;
        }

        if (existingRows.length === 0) {
            renderChatStream(true);
            return;
        }

        const existingIds = new Set();
        existingRows.forEach((r) => existingIds.add(r.getAttribute('data-chat-id')));
        const displayList = orderDirection === 'NEWEST_FIRST' ? [...filtered] : [...filtered].reverse();

        let insertedAny = false;
        displayList.forEach((chat, targetIdx) => {
            const id = getCanonicalChatId(chat);
            if (!existingIds.has(id)) {
                const row = buildChatRowElement(chat, true);
                const refNode = listEl.children[targetIdx] || null;
                if (refNode) listEl.insertBefore(row, refNode);
                else listEl.appendChild(row);
                existingIds.add(id);
                insertedAny = true;
            }
        });

        if (!insertedAny) return;

        if (shouldScroll) {
            listEl.scrollTop = orderDirection === 'NEWEST_FIRST' ? 0 : listEl.scrollHeight;
        }
        while (listEl.children.length > 500) {
            if (orderDirection === 'NEWEST_FIRST') listEl.lastElementChild.remove();
            else listEl.firstElementChild.remove();
        }
    }

    let latestChatIntegrity = null;
    function updateChatIntegrityBadge(integrity, totalChats) {
        if (integrity) latestChatIntegrity = integrity;
        const badgeEl = document.getElementById('chatIntegrityBadge');
        if (!badgeEl) return;
        const info = integrity || latestChatIntegrity || {};
        const dbCount = Number(info.db_total_count ?? totalChats ?? allChatsCache.length ?? 0);
        const domRows = document.querySelectorAll('#chatStreamList .chat-row').length;
        const pillEl = badgeEl.closest('.chat-integrity-pill');
        if (currentFilter === 'ALL' && currentPlatformFilter === 'ALL' && !currentBcUserFilter) {
            const healedTotal = Number(info.healed_count ?? 0);
            const healSuffix = healedTotal > 0 ? ` · 복구 ${healedTotal}건` : '';
            const detailMsg = `실시간 채팅 무결성: DB ${dbCount} = 화면 ${domRows}${healSuffix}`;
            badgeEl.innerText = healedTotal > 0 ? `🟢 복구 ${healedTotal}건` : '🟢 누락 0건';
            badgeEl.title = detailMsg;
            if (pillEl) pillEl.title = detailMsg;
        } else {
            const detailMsg = `필터 보기: 전체 ${dbCount}건 중 ${domRows}건 표시`;
            badgeEl.innerText = `🟢 ${domRows}/${dbCount}`;
            badgeEl.title = detailMsg;
            if (pillEl) pillEl.title = detailMsg;
        }
    }

    async function verifyChatIntegrityNow() {
        const btn = document.getElementById('btnVerifyChatSync');
        if (btn) {
            btn.disabled = true;
            btn.innerText = '⏳';
        }
        try {
            const { ok, data } = await safeFetchJson('/api/chat/verify-sync?limit=500', { method: 'POST' });
            if (ok) {
                if (Array.isArray(data.recent_chats)) {
                    mergeChatsIntoCache(data.recent_chats);
                    renderChatStream(false);
                }
                updateChatIntegrityBadge(data.chat_integrity, data.stats ? data.stats.total : allChatsCache.length);
                toast('🟢 실시간 채팅 수신 무결성 점검이 완료되었습니다.');
            } else {
                toast(data.message || '채팅 무결성 점검에 실패했습니다.');
            }
        } catch (e) {
            toast('채팅 무결성 점검 중 오류가 발생했습니다.');
        } finally {
            if (btn) {
                btn.disabled = false;
                btn.innerText = '🔄';
            }
        }
    }

    // ------------------------------------------------------------------
    // 7. 대시보드 폴링 (부분 실패 격리)
    // ------------------------------------------------------------------
    let isFetchingDashboard = false;
    let pendingDashboardRefresh = false;

    async function fetchDashboardData(forceImmediate = false) {
        if (isFetchingDashboard) {
            if (forceImmediate) pendingDashboardRefresh = true;
            return;
        }
        isFetchingDashboard = true;
        try {
            const { ok, data } = await safeFetchJson('/api/dashboard-summary?limit=500', { timeoutMs: 4500 });
            if (!ok) return;

            let didForceReset = false;
            if (data.broadcast_reset_seq !== undefined) {
                if (lastBroadcastResetSeq !== null && data.broadcast_reset_seq !== lastBroadcastResetSeq) {
                    resetBroadcastDashboardUI();
                    didForceReset = true;
                }
                lastBroadcastResetSeq = data.broadcast_reset_seq;
            }

            const stats = data.stats || {};
            const totalChats = stats.total || (data.recent_chats ? data.recent_chats.length : 0);
            const totalOrders = stats.order || 0;
            const totalQuestions = stats.question || 0;
            const totalChatOnly = stats.chat || 0;

            setTextIfChanged('statTotalChats', totalChats);
            setTextIfChanged('statTotalOrders', totalOrders);
            setTextIfChanged('statTotalQuestions', totalQuestions);
            if (data.total_stock !== undefined) {
                setTextIfChanged('statTotalStock', data.total_stock);
            }

            setTextIfChanged('badgeAll', totalChats);
            setTextIfChanged('badgeOrder', totalOrders);
            setTextIfChanged('badgeQuestion', totalQuestions);
            setTextIfChanged('badgeChat', totalChatOnly);

            if (data.youtube_viewers || data.tiktok_viewers || data.instagram_viewers) {
                renderBroadcastYoutubeViewers(data.youtube_viewers, data.tiktok_viewers, data.instagram_viewers);
            }

            if (totalOrders > previousTotalOrders && previousTotalOrders !== 0) {
                playOrderChime();
            }
            previousTotalOrders = totalOrders;

            const obsBox = document.getElementById('obsBannerBox');
            if (obsBox && data.obs_reply && data.obs_reply.trim() && data.obs_reply !== lastObsText) {
                obsBox.innerText = data.obs_reply;
                lastObsText = data.obs_reply;
            }

            const platEl = document.getElementById('platformMiniList');
            if (platEl && data.platforms) {
                let pRows = '';
                for (const [, p] of Object.entries(data.platforms)) {
                    const isAct = p.status === 'ACTIVE';
                    const dotClass = isAct ? 'status-dot active' : 'status-dot';
                    pRows += `
                        <div class="platform-mini-row">
                            <span class="platform-mini-name">
                                <span class="${dotClass}"></span>
                                <span style="color:${escapeHtml(p.color || '#0f172a')};">${escapeHtml(p.display_name || '')}</span>
                            </span>
                            <span style="font-weight:700;">${p.chat_count || 0}건 (${escapeHtml(p.time_str || '-')})</span>
                        </div>
                    `;
                }
                if (pRows !== lastPlatformHtml) {
                    platEl.innerHTML = pRows;
                    lastPlatformHtml = pRows;
                }
            }

            // 제거된 stockQuickList / pinProductSelect 접근 시 Null-Safe 가드
            const stockListEl = document.getElementById('stockQuickList');
            if (stockListEl && data.inventory_items) {
                stockListEl.innerHTML = '';
            }
            const pinSel = document.getElementById('pinProductSelect');
            if (pinSel && data.inventory_items) {
                const currentVal = pinSel.value;
                const countKey = data.inventory_items.map((p) => `${p.id}_${p.name}_${p.total_stock}`).join('|');
                if (pinSel.dataset.lastItems !== countKey) {
                    let opts = '<option value="">-- 상품 선택 --</option>';
                    data.inventory_items.forEach((p) => {
                        const isSel = String(currentVal) === String(p.id) ? 'selected' : '';
                        opts += `<option value="${escapeHtml(p.id)}" ${isSel}>${Number(p.num)}번 ${escapeHtml(p.name)}</option>`;
                    });
                    pinSel.innerHTML = opts;
                    pinSel.dataset.lastItems = countKey;
                }
            }

            if (data.youtube_chat_popout_url) latestYoutubePopoutUrl = data.youtube_chat_popout_url;
            if (data.tiktok_chat_popout_url) latestTiktokPopoutUrl = data.tiktok_chat_popout_url;
            if (data.instagram_chat_popout_url) latestInstagramPopoutUrl = data.instagram_chat_popout_url;
            if (data.outbound_channels) updateChatOutboundChannelDots(data.outbound_channels);
            if (Array.isArray(data.quick_chat_phrases)) {
                syncQuickChatPhrases(data.quick_chat_phrases);
            }

            const incomingChats = data.recent_chats || [];
            const hasExistingRows = document.querySelectorAll('#chatStreamList .chat-row').length > 0;
            if (didForceReset || (totalChats === 0 && incomingChats.length === 0 && (allChatsCache.length > 0 || hasExistingRows))) {
                allChatsCache = [];
                renderChatStream(true);
            } else {
                mergeChatsIntoCache(incomingChats);
                renderChatStream(false);
            }

            updateChatIntegrityBadge(data.chat_integrity, totalChats);
            if (Object.prototype.hasOwnProperty.call(data, 'host_tip')) {
                renderStudioChatTipBanner(data.host_tip);
            }
        } catch (err) {
            console.error('관제탑 대시보드 동기화 실패:', err);
        } finally {
            isFetchingDashboard = false;
            if (pendingDashboardRefresh) {
                pendingDashboardRefresh = false;
                fetchDashboardData(false);
            }
        }
    }

    // ------------------------------------------------------------------
    // 8. 실시간 채팅 직접 작성 & 빠른 문구 관리
    // ------------------------------------------------------------------
    let latestYoutubePopoutUrl = 'https://www.youtube.com/live';
    let latestTiktokPopoutUrl = 'https://www.tiktok.com/live';
    let latestInstagramPopoutUrl = 'https://www.instagram.com/';

    function onLiveChatRoleChange() {
        const roleSel = document.getElementById('liveChatRoleSelect');
        const senderIn = document.getElementById('liveChatSenderInput');
        if (!roleSel || !senderIn) return;
        const role = roleSel.value;
        if (role === 'ADMIN') senderIn.value = '방송관리자';
        else if (role === 'HOST') senderIn.value = '쇼호스트';
        else if (role === 'VIEWER' && (senderIn.value === '방송관리자' || senderIn.value === '쇼호스트')) {
            senderIn.value = '시청자';
        }
    }

    function handleLiveChatInputKey(event) {
        if (event.isComposing || event.keyCode === 229) return;
        if (event.key === 'Enter') {
            event.preventDefault();
            sendLiveChatFromControlTower();
        }
    }

    function setQuickLiveChat(text, sendImmediately = false) {
        const inputEl = document.getElementById('liveChatMessageInput');
        if (!inputEl) return;
        inputEl.value = text;
        if (sendImmediately) sendLiveChatFromControlTower();
        else inputEl.focus();
    }

    let quickChatPhrasesList = [
        { id: 'qp_welcome', label: '👋 환영인사 즉시전송', message: '👋 어서오세요! 라이브 방송 오신 분들 환영합니다~ 궁금한 점 편하게 채팅 남겨주세요!', color: 'default' },
        { id: 'qp_order_guide', label: '🛒 주문방법 안내', message: '🛒 주문은 채팅창에 [상품번호 + 색상/사이즈 + 수량]을 적어주시면 실시간 자동 접수됩니다!', color: 'default' },
        { id: 'qp_special_price', label: '⚡ 방송특가 안내', message: '⚡ 라이브 방송 중 주문 고객님께만 특별 할인가 & 당일 발송 혜택이 적용됩니다!', color: 'default' },
        { id: 'qp_soldout_soon', label: '🚨 품절임박 안내', message: '🚨 인기 옵션 잔여 수량이 얼마 남지 않았습니다! 품절 전 서둘러 주세요!', color: 'red' },
        { id: 'qp_shipping_today', label: '📦 당일출고 안내', message: '📦 입금 확인 완료된 주문 건은 방송 종료 후 오늘 바로 출고됩니다! 감사합니다.', color: 'green' }
    ];
    let quickPhraseEditMode = false;
    let lastQuickPhrasesSignature = '';

    function syncQuickChatPhrases(serverPhrases, forceRender = false) {
        if (!Array.isArray(serverPhrases)) return;
        const sig = JSON.stringify(serverPhrases) + '|' + (quickPhraseEditMode ? 'EDIT' : 'VIEW');
        if (!forceRender && sig === lastQuickPhrasesSignature) return;
        quickChatPhrasesList = serverPhrases;
        lastQuickPhrasesSignature = sig;
        renderQuickChatPhrases();
    }

    function renderQuickChatPhrases() {
        const container = document.getElementById('quickChatPhrasesContainer');
        if (!container) return;
        if (!quickChatPhrasesList || quickChatPhrasesList.length === 0) {
            container.innerHTML = `<span style="font-size:0.72rem; color:#64748b;">등록된 빠른 문구가 없습니다. [➕ 추가]를 눌러 등록해 보세요.</span>`;
            return;
        }
        container.innerHTML = quickChatPhrasesList.map((item, idx) => {
            const colorClass = item.color && item.color !== 'default' ? `color-${escapeHtml(item.color)}` : '';
            const safeLabel = escapeHtml(item.label || '');
            const safeMsg = escapeHtml(item.message || '');
            const editActionsHtml = quickPhraseEditMode
                ? `<button type="button" class="quick-chip-action" onclick="openQuickPhraseEditor('edit', ${idx})" title="이 문구 수정">✏️</button>`
                  + `<button type="button" class="quick-chip-action del" onclick="deleteQuickPhraseItem(${idx})" title="이 문구 삭제">✕</button>`
                : '';
            return `
                <span class="quick-chip-item ${colorClass}">
                    <button type="button" class="quick-chip-btn" onclick="triggerQuickPhraseByIndex(${idx})" title="클릭 시 즉시 송출: ${safeMsg}">${safeLabel}</button>
                    ${editActionsHtml}
                </span>
            `;
        }).join('');
    }

    function triggerQuickPhraseByIndex(idx) {
        const item = quickChatPhrasesList[idx];
        if (!item || !item.message) return;
        setQuickLiveChat(item.message, true);
    }

    function toggleQuickPhraseEditMode() {
        quickPhraseEditMode = !quickPhraseEditMode;
        const btn = document.getElementById('btnToggleQuickPhraseEdit');
        if (btn) {
            if (quickPhraseEditMode) {
                btn.innerText = '✅ 편집 완료';
                btn.style.background = '#ecfdf5';
                btn.style.borderColor = '#10b981';
                btn.style.color = '#047857';
            } else {
                btn.innerText = '✏️ 편집';
                btn.style.background = '';
                btn.style.borderColor = '';
                btn.style.color = '';
                closeQuickPhraseEditor();
            }
        }
        lastQuickPhrasesSignature = '';
        renderQuickChatPhrases();
    }

    function openQuickPhraseEditor(mode, idx = -1) {
        const box = document.getElementById('quickPhraseEditorBox');
        const titleEl = document.getElementById('quickPhraseEditorTitle');
        const idInput = document.getElementById('qpEditId');
        const labelInput = document.getElementById('qpLabelInput');
        const msgInput = document.getElementById('qpMessageInput');
        const colorSel = document.getElementById('qpColorSelect');
        if (!box || !idInput || !labelInput || !msgInput || !colorSel) return;

        if (!quickPhraseEditMode) toggleQuickPhraseEditMode();
        box.style.display = 'flex';
        if (mode === 'edit' && idx >= 0 && quickChatPhrasesList[idx]) {
            const target = quickChatPhrasesList[idx];
            if (titleEl) titleEl.innerText = `✏️ 빠른 문구 수정: [${target.label}]`;
            idInput.value = target.id || '';
            labelInput.value = target.label || '';
            msgInput.value = target.message || '';
            colorSel.value = target.color || 'default';
        } else {
            if (titleEl) titleEl.innerText = '➕ 새 빠른 문구 추가';
            idInput.value = '';
            labelInput.value = '';
            msgInput.value = '';
            colorSel.value = 'default';
        }
        setTimeout(() => labelInput.focus(), 30);
    }

    function closeQuickPhraseEditor() {
        const box = document.getElementById('quickPhraseEditorBox');
        if (box) box.style.display = 'none';
    }

    async function saveQuickPhraseItem() {
        const idInput = document.getElementById('qpEditId');
        const labelInput = document.getElementById('qpLabelInput');
        const msgInput = document.getElementById('qpMessageInput');
        const colorSel = document.getElementById('qpColorSelect');
        const btn = document.getElementById('btnSaveQuickPhrase');

        const editId = idInput ? idInput.value.trim() : '';
        const label = labelInput ? labelInput.value.trim() : '';
        const message = msgInput ? msgInput.value.trim() : '';
        const color = colorSel ? colorSel.value : 'default';

        if (!label) {
            toast('버튼 이름을 입력해 주세요. (예: 🎁 사은품 안내)');
            if (labelInput) labelInput.focus();
            return;
        }
        if (!message) {
            toast('버튼 클릭 시 송출될 채팅 문구를 입력해 주세요.');
            if (msgInput) msgInput.focus();
            return;
        }
        if (btn) {
            btn.disabled = true;
            btn.innerText = '저장 중...';
        }
        try {
            const { ok, data } = await safeFetchJson('/api/chat/quick-phrases', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    action: editId ? 'update' : 'add',
                    id: editId,
                    label: label,
                    message: message,
                    color: color
                })
            });
            if (!ok || data.status !== 'ok') {
                toast(data.message || '빠른 문구 저장에 실패했습니다.');
                return;
            }
            syncQuickChatPhrases(data.phrases, true);
            closeQuickPhraseEditor();
            toast('💾 빠른 문구가 저장되었습니다.');
        } catch (e) {
            toast('빠른 문구 저장 오류: ' + e.message);
        } finally {
            if (btn) {
                btn.disabled = false;
                btn.innerText = '💾 저장';
            }
        }
    }

    async function deleteQuickPhraseItem(idx) {
        const target = quickChatPhrasesList[idx];
        if (!target) return;
        if (!confirm(`[${target.label}] 빠른 문구 버튼을 삭제하시겠습니까?`)) return;
        try {
            const { ok, data } = await safeFetchJson('/api/chat/quick-phrases', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ action: 'delete', id: target.id })
            });
            if (ok && data.status === 'ok') {
                syncQuickChatPhrases(data.phrases, true);
                toast('빠른 문구가 삭제되었습니다.');
            } else {
                toast(data.message || '삭제에 실패했습니다.');
            }
        } catch (e) {
            toast('빠른 문구 삭제 오류: ' + e.message);
        }
    }

    async function resetQuickPhrasesToDefault() {
        if (!confirm('빠른 문구 목록을 초기 기본 5개 문구로 복원하시겠습니까?')) return;
        try {
            const { ok, data } = await safeFetchJson('/api/chat/quick-phrases', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ action: 'reset' })
            });
            if (ok && data.status === 'ok') {
                syncQuickChatPhrases(data.phrases, true);
                closeQuickPhraseEditor();
                toast('↺ 기본 빠른 문구 5개로 복원되었습니다.');
            } else {
                toast(data.message || '기본값 복원에 실패했습니다.');
            }
        } catch (e) {
            toast('기본값 복원 오류: ' + e.message);
        }
    }

    function openYoutubeLiveChatPopout() {
        const inputEl = document.getElementById('liveChatMessageInput');
        const msg = inputEl ? inputEl.value.trim() : '';
        if (msg && navigator.clipboard) navigator.clipboard.writeText(msg).catch(() => {});
        global.open(latestYoutubePopoutUrl || 'https://www.youtube.com/live', 'yt_live_chat_popout', 'width=440,height=680,menubar=no,toolbar=no,location=no,status=no');
    }

    function openTiktokLiveChatPopout() {
        const inputEl = document.getElementById('liveChatMessageInput');
        const msg = inputEl ? inputEl.value.trim() : '';
        if (msg && navigator.clipboard) navigator.clipboard.writeText(msg).catch(() => {});
        global.open(latestTiktokPopoutUrl || 'https://www.tiktok.com/live', 'tt_live_chat_popout', 'width=480,height=740,menubar=no,toolbar=no,location=no,status=no');
    }

    function openInstagramLiveChatPopout() {
        const inputEl = document.getElementById('liveChatMessageInput');
        const msg = inputEl ? inputEl.value.trim() : '';
        if (msg && navigator.clipboard) navigator.clipboard.writeText(msg).catch(() => {});
        global.open(latestInstagramPopoutUrl || 'https://www.instagram.com/', 'ig_live_chat_popout', 'width=480,height=740,menubar=no,toolbar=no,location=no,status=no');
    }

    let isSendingLiveChat = false;
    async function sendLiveChatFromControlTower() {
        if (isSendingLiveChat) return;
        const msgInput = document.getElementById('liveChatMessageInput');
        const senderInput = document.getElementById('liveChatSenderInput');
        const roleSelect = document.getElementById('liveChatRoleSelect');
        const platSelect = document.getElementById('liveChatPlatformSelect');
        const obsCheck = document.getElementById('liveChatObsCheck');
        const hostCueCheck = document.getElementById('liveChatHostCueCheck');
        const btn = document.getElementById('btnSendLiveChat');
        if (!msgInput) return;

        const message = msgInput.value.trim();
        if (!message) {
            msgInput.focus();
            return;
        }

        const mode = roleSelect ? roleSelect.value : 'ADMIN';
        const selectVal = platSelect ? platSelect.value : 'ALL';
        const isInternalOnly = (selectVal === 'LIVE');
        const targetPlatforms = isInternalOnly ? [] : Array.from(selectedChatTargets);
        const platform = isInternalOnly
            ? 'LIVE'
            : (targetPlatforms.length === 1 ? targetPlatforms[0] : 'ALL');
        const sender = senderInput ? senderInput.value.trim() : '';
        const broadcastObs = obsCheck ? obsCheck.checked : false;
        const sendHostCue = hostCueCheck ? hostCueCheck.checked : false;

        isSendingLiveChat = true;
        msgInput.value = '';
        if (btn) {
            btn.disabled = true;
            btn.innerText = '전송 중...';
        }

        try {
            const { ok, data } = await safeFetchJson('/api/chat/send', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    mode: mode,
                    platform: platform,
                    target_platforms: targetPlatforms,
                    sender: sender,
                    message: message,
                    broadcast_obs: broadcastObs,
                    send_host_cue: sendHostCue
                })
            });
            if (!ok || data.status === 'error') {
                msgInput.value = message;
                toast(data.message || '채팅 전송에 실패했습니다.');
                return;
            }
            msgInput.focus();

            if (data.outbound_channels) {
                updateChatOutboundChannelDots(data.outbound_channels);
            }
            const unconn = Array.isArray(data.unconnected_platforms) ? data.unconnected_platforms : [];
            const queuedCount = (Array.isArray(data.target_platforms) ? data.target_platforms.length : 0) - unconn.length;
            if (unconn.length > 0 && mode !== 'VIEWER') {
                const unconnNames = unconn.map((p) => OUTBOUND_LABEL_MAP[p] || p).join('·');
                if (unconn.includes('YOUTUBE')) {
                    const ytReason = String((data.outbound_status && data.outbound_status.YOUTUBE && data.outbound_status.YOUTUBE.status) || 'NOT_CONNECTED').toUpperCase();
                    toast(`⚠️ 유튜브 미전송 — 연결 완료 시 방금 보낸 채팅이 자동 재전송됩니다.`);
                    if (!getYoutubeModalSuppressFlag()) {
                        openYoutubeOutboundConnectModal(ytReason);
                    }
                } else if (queuedCount > 0) {
                    toast(`✅ ${queuedCount}개 SNS 발송 중 · ${unconnNames}는 미연결로 건너뛰었습니다. (상단 연결 버튼 클릭)`);
                } else {
                    toast(`ℹ️ 내부 채팅 기록 완료 · ${unconnNames} 내장 브라우저가 미연결 상태입니다.`);
                }
            }
            if (queuedCount > 0) {
                scheduleFastOutboundStatusRefresh();
            }

            if (currentFilter !== 'ALL' && data.chat && data.chat.category !== currentFilter) {
                setChatFilter('ALL');
            }
            if (currentBcUserFilter) {
                filterBroadcastChatByUser(null);
            }

            if (Array.isArray(data.recent_chats)) {
                mergeChatsIntoCache(data.recent_chats);
                renderChatStream(false);
            }
            if (data.stats) {
                const st = data.stats;
                setTextIfChanged('statTotalChats', st.total || 0);
                setTextIfChanged('statTotalOrders', st.order || 0);
                setTextIfChanged('statTotalQuestions', st.question || 0);
                setTextIfChanged('badgeAll', st.total || 0);
                setTextIfChanged('badgeOrder', st.order || 0);
                setTextIfChanged('badgeQuestion', st.question || 0);
                setTextIfChanged('badgeChat', st.chat || 0);
            }
            if (data.obs_reply) {
                const obsBox = document.getElementById('obsBannerBox');
                if (obsBox) obsBox.innerText = data.obs_reply;
                lastObsText = data.obs_reply;
            }
            if (data.youtube_chat_popout_url) {
                latestYoutubePopoutUrl = data.youtube_chat_popout_url;
            }
            updateChatIntegrityBadge(data.chat_integrity, data.stats ? data.stats.total : allChatsCache.length);

            if (global.UnifiedStudio && typeof global.UnifiedStudio.onChatSent === 'function') {
                global.UnifiedStudio.onChatSent();
            } else {
                try { syncChannel.postMessage({ type: 'LIVE_CHAT_SENT', timestamp: Date.now() }); } catch (err) {}
            }
            if (sendHostCue) syncHostStudioMonitor();
        } catch (e) {
            msgInput.value = message;
            toast('채팅 전송 오류: ' + e.message);
        } finally {
            isSendingLiveChat = false;
            if (btn) {
                btn.disabled = false;
                btn.innerText = '💬 전송 ↵';
            }
        }
    }

    // ------------------------------------------------------------------
    // 9. 테스트 도구 (가상 댓글 시뮬레이터 · 채팅 비우기)
    // ------------------------------------------------------------------
    function setPreset(text) {
        const simMsg = document.getElementById('simMessage');
        if (simMsg) simMsg.value = text;
    }

    let isSendingSimChat = false;
    async function sendSimulatorChat() {
        if (isSendingSimChat) return;
        const simUserEl = document.getElementById('simUser');
        const simPlatEl = document.getElementById('simPlatform');
        const simMsgInput = document.getElementById('simMessage');
        const btn = document.getElementById('btnTestSend');

        const user = (simUserEl ? simUserEl.value.trim() : '') || '시청자';
        const platform = simPlatEl ? simPlatEl.value : 'youtube';
        const message = simMsgInput ? simMsgInput.value.trim() : '';

        if (!message) {
            toast('테스트할 가상 댓글 내용을 입력해 주세요.');
            if (simMsgInput) simMsgInput.focus();
            return;
        }

        isSendingSimChat = true;
        if (simMsgInput) simMsgInput.value = '';
        if (btn) {
            btn.disabled = true;
            btn.innerText = '전송 중...';
        }

        try {
            const simId = 'sim_' + Date.now() + '_' + Math.random().toString(36).slice(2, 8);
            const { ok, data } = await safeFetchJson('/chat', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    id: simId,
                    source: 'simulator',
                    is_test: true,
                    type: platform,
                    chatname: user,
                    chatmessage: message,
                    bot: false
                })
            });
            if (!ok) {
                if (simMsgInput) simMsgInput.value = message;
                toast(data.message || '테스트 댓글 전송에 실패했습니다.');
                return;
            }
            await fetchDashboardData(true);
            toast('🚀 테스트 댓글이 전송되었습니다.');
        } catch (e) {
            if (simMsgInput) simMsgInput.value = message;
            toast('테스트 댓글 전송 오류: ' + e.message);
        } finally {
            isSendingSimChat = false;
            if (btn) {
                btn.disabled = false;
                btn.innerText = '🚀 테스트 댓글 전송';
            }
        }
    }

    async function clearChatHistory() {
        if (!confirm('현재 화면의 모든 채팅 내역과 통계 카운트를 깨끗하게 초기화하시겠습니까?')) {
            return;
        }
        try {
            const { ok, data } = await safeFetchJson('/api/clear-all', { method: 'POST' });
            if (!ok) {
                toast(data.message || '채팅 초기화에 실패했습니다.');
                return;
            }
            resetBroadcastDashboardUI();
            if (global.UnifiedStudio && typeof global.UnifiedStudio.onBroadcastReset === 'function') {
                global.UnifiedStudio.onBroadcastReset({});
            } else {
                try { syncChannel.postMessage({ type: 'NEW_BROADCAST_RESET', timestamp: Date.now() }); } catch (err) {}
            }
            await fetchDashboardData(true);
            toast('🧹 채팅 내역이 모두 비워졌습니다.');
        } catch (e) {
            toast('초기화 실패: ' + e.message);
        }
    }

    // ------------------------------------------------------------------
    // 10. 주문 확정 / 반려 / 상태 변경 / 결제 안내 & 우측 재고 교차 동기화
    // ------------------------------------------------------------------
    async function confirmOrderFromChat(orderId, btn) {
        if (btn) {
            btn.disabled = true;
            btn.innerText = '차감 중...';
        }
        try {
            const { ok, data } = await safeFetchJson('/api/orders/confirm', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ order_id: orderId })
            });
            if (ok && data.status === 'ok') {
                const ord = data.order || {};
                if (ord.just_sold_out) {
                    toast(`🚨 [전량 품절] ${ord.item_name} (${ord.color}/${ord.size}) 옵션이 방금 품절되었습니다!`);
                } else {
                    toast(`✅ ${ord.buyer_name || '고객'}님 주문 확정 · 재고 ${ord.quantity || 1}개 차감 완료 (잔여: ${ord.remaining_stock ?? '-'}개)`);
                }
                await fetchDashboardData(true);
                if (global.UnifiedStudio && typeof global.UnifiedStudio.onStockChanged === 'function') {
                    global.UnifiedStudio.onStockChanged();
                }
            } else {
                toast('주문 승인 실패: ' + (data.message || '오류'));
                if (btn) {
                    btn.disabled = false;
                    btn.innerText = '✅ 확인 및 재고 차감';
                }
            }
        } catch (err) {
            toast('통신 오류: ' + err.message);
            if (btn) {
                btn.disabled = false;
                btn.innerText = '✅ 확인 및 재고 차감';
            }
        }
    }

    async function rejectOrderFromChat(orderId, btn) {
        if (!confirm('이 주문을 반려(취소)하시겠습니까?\n반려 시 재고는 차감되지 않습니다.')) return;
        if (btn) {
            btn.disabled = true;
            btn.innerText = '취소 중...';
        }
        try {
            const { ok, data } = await safeFetchJson('/api/orders/reject', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ order_id: orderId })
            });
            if (ok && data.status === 'ok') {
                toast('❌ 주문이 반려되었습니다. (재고 유지)');
                await fetchDashboardData(true);
                if (global.UnifiedStudio && typeof global.UnifiedStudio.onStockChanged === 'function') {
                    global.UnifiedStudio.onStockChanged();
                }
            } else {
                toast('반려 실패: ' + (data.message || '오류'));
                if (btn) {
                    btn.disabled = false;
                    btn.innerText = '❌ 반려';
                }
            }
        } catch (err) {
            toast('통신 오류: ' + err.message);
            if (btn) {
                btn.disabled = false;
                btn.innerText = '❌ 반려';
            }
        }
    }

    async function copyTextToClipboardSafe(text) {
        if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
            await navigator.clipboard.writeText(text);
            return true;
        }
        const ta = document.createElement('textarea');
        ta.value = text;
        ta.setAttribute('readonly', '');
        ta.style.position = 'fixed';
        ta.style.opacity = '0';
        document.body.appendChild(ta);
        ta.select();
        try {
            document.execCommand('copy');
        } finally {
            ta.remove();
        }
        return true;
    }

    async function copyPaymentGuide(buyer, itemName, color, size, qty, total) {
        const fallbackText = `[라이브 주문안내]\n구매자: ${buyer}님\n주문상품: ${itemName} (${color}/${size}) ${qty}개\n결제금액: ${Number(total).toLocaleString()}원\n* 입금 확인 후 순차 출고됩니다!`;
        try {
            const headers = { 'Content-Type': 'application/json' };
            const csrfTok = global.__CSRF_TOKEN__ || (document.querySelector('meta[name="csrf-token"]')?.getAttribute('content') || '');
            if (csrfTok) headers['X-CSRF-Token'] = csrfTok;
            const { ok, data } = await safeFetchJson('/api/payment-template', {
                method: 'POST',
                headers: headers,
                body: JSON.stringify({
                    buyer: buyer,
                    item_name: itemName,
                    color: color,
                    size: size,
                    quantity: qty,
                    total_price: total
                })
            });
            const textToCopy = (ok && data.status === 'ok' && data.template) ? data.template : fallbackText;
            await copyTextToClipboardSafe(textToCopy);
            toast(`📋 ${buyer}님 맞춤 결제 안내문이 클립보드에 복사되었습니다!`);
        } catch (e) {
            try {
                await copyTextToClipboardSafe(fallbackText);
            } catch (err) {}
            toast(`📋 ${buyer}님 주문 안내문이 복사되었습니다!`);
        }
    }

    async function updateOrderStatus(orderId, status) {
        const statusLabel = status === 'PAID' ? '입금완료' : status;
        if (!confirm(`주문번호 #${orderId} 상태를 [${statusLabel}] 상태로 변경하시겠습니까?`)) return;
        try {
            const { ok, data } = await safeFetchJson('/api/orders/update-status', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ order_id: orderId, status: status })
            });
            if (ok && data.status === 'ok') {
                toast(`✅ 주문 #${orderId} [${statusLabel}] 처리가 완료되었습니다.`);
                await fetchDashboardData(true);
            } else {
                toast('상태 변경 실패: ' + (data.message || '오류'));
            }
        } catch (e) {
            toast('통신 오류: ' + e.message);
        }
    }

    // ------------------------------------------------------------------
    // 11. 인라인 바로 답변
    // ------------------------------------------------------------------
    function toggleInlineReply(chatId, event) {
        if (event) {
            event.preventDefault();
            event.stopPropagation();
        }
        const box = document.getElementById(`replyBox_${chatId}`);
        if (!box) return;
        const isHidden = (box.style.display === 'none' || !box.style.display);
        box.style.display = isHidden ? 'flex' : 'none';
        if (isHidden) {
            const input = document.getElementById(`replyInput_${chatId}`);
            if (input) setTimeout(() => input.focus(), 50);
        }
    }

    function applyQuickChip(chatId, text) {
        const input = document.getElementById(`replyInput_${chatId}`);
        if (input) {
            input.value = text;
            input.focus();
        }
    }

    function handleReplyKey(event, chatId, userName, message) {
        if (event.key === 'Enter' && !event.isComposing) {
            event.preventDefault();
            submitDirectReply(chatId, userName, message);
        }
    }

    let isSubmittingReply = false;
    async function submitDirectReply(chatId, userName, message) {
        if (isSubmittingReply) return;
        const input = document.getElementById(`replyInput_${chatId}`);
        const btn = document.getElementById(`replySubmitBtn_${chatId}`);
        if (!input) return;

        const replyText = input.value.trim();
        if (!replyText) {
            toast('답변할 내용을 입력해 주세요.');
            input.focus();
            return;
        }

        isSubmittingReply = true;
        input.value = '';
        if (btn) {
            btn.disabled = true;
            btn.innerText = '전송 중...';
        }

        try {
            const origChat = allChatsCache.find((c) => getCanonicalChatId(c) === String(chatId));
            const originPlatform = origChat && OUTBOUND_SNS_LIST.includes(String(origChat.platform || '').toUpperCase())
                ? String(origChat.platform).toUpperCase()
                : undefined;
            const { ok, data } = await safeFetchJson('/api/chat/reply', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    chat_id: chatId,
                    platform: originPlatform,
                    user: userName,
                    message: message,
                    reply_text: replyText,
                    broadcast_obs: true
                })
            });
            if (ok && data.status === 'ok') {
                const dispEl = document.getElementById(`replyDisplay_${chatId}`);
                if (dispEl) {
                    dispEl.className = 'chat-row-reply admin-reply';
                    dispEl.innerHTML = `
                        <span>💬</span>
                        <div><strong style="color:#047857;">[관리자 직접 답변]</strong> ${escapeHtml(replyText)}</div>
                    `;
                }
                for (const c of allChatsCache) {
                    if (getCanonicalChatId(c) === String(chatId)) {
                        c.reply = replyText;
                        c.reply_by = 'ADMIN';
                        if (data.outbound_status) c.outbound_status = data.outbound_status;
                        break;
                    }
                }
                if (data.outbound_channels) updateChatOutboundChannelDots(data.outbound_channels);
                const badgeContainer = document.getElementById(`outboundBadges_${chatId}`);
                if (badgeContainer && data.outbound_status) {
                    const bHtml = renderOutboundStatusBadgesHtml(data.outbound_status, chatId);
                    badgeContainer.innerHTML = bHtml;
                    badgeContainer.style.display = bHtml ? 'inline-flex' : 'none';
                }
                if (data.obs_reply) {
                    const obsBox = document.getElementById('obsBannerBox');
                    if (obsBox) obsBox.innerText = data.obs_reply;
                    lastObsText = data.obs_reply;
                }
                const box = document.getElementById(`replyBox_${chatId}`);
                if (box) box.style.display = 'none';
                const unconn = Array.isArray(data.unconnected_platforms) ? data.unconnected_platforms : [];
                if (unconn.length > 0) {
                    toast(`💬 내부 답변 기록됨 · ${unconn.map((p) => OUTBOUND_LABEL_MAP[p] || p).join('·')} 미연결`);
                } else {
                    toast('💬 관리자 답변이 전송되었습니다.');
                    scheduleFastOutboundStatusRefresh();
                }
                fetchDashboardData();
            } else {
                input.value = replyText;
                toast('답변 전송 실패: ' + (data.message || '오류 발생'));
            }
        } catch (err) {
            input.value = replyText;
            toast('통신 오류: ' + err.message);
        } finally {
            isSubmittingReply = false;
            if (btn) {
                btn.disabled = false;
                btn.innerText = '전송 ↵';
            }
        }
    }

    // ------------------------------------------------------------------
    // 12. 쇼호스트 실시간 지시 & 화면 구성 제어
    // ------------------------------------------------------------------
    let hostSitePopupWin = null;

    async function sendPDCue() {
        const input = document.getElementById('pdCueInput');
        const priorityElem = document.getElementById('pdCuePriority');
        const btn = document.getElementById('btnSendPDCue');
        if (!input) return;
        const msg = input.value.trim();
        const priority = priorityElem ? priorityElem.value : 'NORMAL';
        if (!msg) {
            input.focus();
            return;
        }
        try {
            if (btn) {
                btn.innerText = '전송중...';
                btn.disabled = true;
            }
            const { ok, data } = await safeFetchJson('/api/host/cue', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ cue_text: msg, priority: priority })
            });
            if (ok && data.status === 'ok') {
                input.value = '';
                toast('📢 쇼호스트에게 실시간 지시를 전달했습니다.');
                if (btn) {
                    btn.innerText = '전송됨 ✓';
                    setTimeout(() => {
                        btn.innerText = '전송 ↵';
                        btn.disabled = false;
                    }, 800);
                }
                syncHostStudioMonitor();
            } else {
                toast(data.message || '지시 전송에 실패했습니다.');
                if (btn) {
                    btn.innerText = '전송 ↵';
                    btn.disabled = false;
                }
            }
        } catch (e) {
            console.error('지시 전송 오류:', e);
            if (btn) {
                btn.innerText = '전송 ↵';
                btn.disabled = false;
            }
        }
    }

    function setQuickCue(text, priority = 'NORMAL') {
        const input = document.getElementById('pdCueInput');
        const priorityElem = document.getElementById('pdCuePriority');
        if (input) input.value = text;
        if (priorityElem) priorityElem.value = priority;
        sendPDCue();
    }

    async function pushQuestionToHost(user, message, platform) {
        try {
            const { ok, data } = await safeFetchJson('/api/host/pin-question', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    user: user,
                    question: message,
                    platform: platform || 'LIVE'
                })
            });
            if (ok && data.status === 'ok') {
                toast(`📱 @${user}님의 질문을 쇼호스트 화면에 띄웠습니다.`);
                syncHostStudioMonitor();
            } else {
                toast(data.message || '질문 전달에 실패했습니다.');
            }
        } catch (e) {
            console.error('질문 전달 오류:', e);
        }
    }

    function notifyHostPromptCleared() {
        try {
            if (typeof syncChannel !== 'undefined' && syncChannel) {
                syncChannel.postMessage({ type: 'HOST_PROMPT_CLEARED' });
            } else if (typeof BroadcastChannel !== 'undefined') {
                const ch = new BroadcastChannel('obs_overlay_sync');
                ch.postMessage({ type: 'HOST_PROMPT_CLEARED' });
                ch.close();
            }
        } catch (err) {}
    }

    async function clearOnlyPDCue() {
        try {
            const { ok, data } = await safeFetchJson('/api/host/clear-cues', { method: 'POST' });
            if (!ok) {
                toast(data.message || '지시 내리기에 실패했습니다.');
                return;
            }
            notifyHostPromptCleared();
            syncHostStudioMonitor();
            toast('지시 멘트를 내렸습니다.');
        } catch (e) {}
    }

    async function clearOnlyHostQuestion() {
        try {
            const { ok, data } = await safeFetchJson('/api/host/clear-question', { method: 'POST' });
            if (!ok) {
                toast(data.message || '질문 닫기에 실패했습니다.');
                return;
            }
            notifyHostPromptCleared();
            syncHostStudioMonitor();
            toast('질문 카드를 닫았습니다.');
        } catch (e) {}
    }

    async function clearAllHostScreen() {
        try {
            if (hostSitePopupWin && !hostSitePopupWin.closed) {
                try { hostSitePopupWin.close(); } catch (e) {}
            }
            await Promise.all([
                safeFetchJson('/api/host/clear-cues', { method: 'POST' }),
                safeFetchJson('/api/host/clear-question', { method: 'POST' }),
                safeFetchJson('/api/host/view-mode', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ mode: 'MONITOR', sub_mode: 'LIVE' })
                })
            ]);
            try {
                syncChannel.postMessage({ type: 'HOST_VIEW_MODE_UPDATE', mode: 'MONITOR', sub_mode: 'LIVE' });
            } catch (err) {}
            notifyHostPromptCleared();
            syncHostStudioMonitor();
            toast('🧹 쇼호스트 화면의 지시와 질문을 모두 지웠습니다.');
        } catch (e) {}
    }

    function updateHostModeButtonsUI(activeMode) {
        const raw = (activeMode || 'MONITOR').toUpperCase();
        const mode = (raw === 'DEFAULT' || raw === 'PRODUCTS') ? 'MONITOR' : raw;
        const styles = {
            MONITOR: {
                activeBg: 'linear-gradient(135deg,#2563eb,#1d4ed8)',
                activeBorder: '1.5px solid #1d4ed8',
                activeColor: '#ffffff',
                idleBg: '#f8fafc',
                idleBorder: '1px solid #cbd5e1',
                idleColor: '#334155'
            },
            YOUTUBE: {
                activeBg: 'linear-gradient(135deg,#ef4444,#b91c1c)',
                activeBorder: '1.5px solid #dc2626',
                activeColor: '#ffffff',
                idleBg: '#fef2f2',
                idleBorder: '1px solid #fecaca',
                idleColor: '#b91c1c'
            },
            TIKTOK: {
                activeBg: 'linear-gradient(135deg,#06b6d4,#0284c7)',
                activeBorder: '1.5px solid #0284c7',
                activeColor: '#ffffff',
                idleBg: '#ecfeff',
                idleBorder: '1px solid #a5f3fc',
                idleColor: '#0e7490'
            },
            INSTAGRAM: {
                activeBg: 'linear-gradient(135deg,#ec4899,#be185d)',
                activeBorder: '1.5px solid #be185d',
                activeColor: '#ffffff',
                idleBg: '#fdf2f8',
                idleBorder: '1px solid #fbcfe8',
                idleColor: '#be185d'
            }
        };
        ['MONITOR', 'YOUTUBE', 'TIKTOK', 'INSTAGRAM'].forEach((m) => {
            const btn = document.getElementById(`btnHostMode_${m}`);
            if (!btn) return;
            const s = styles[m];
            const isAct = (m === mode);
            btn.classList.toggle('btn-primary', isAct && m === 'MONITOR');
            btn.style.background = isAct ? s.activeBg : s.idleBg;
            btn.style.border = isAct ? s.activeBorder : s.idleBorder;
            btn.style.color = isAct ? s.activeColor : s.idleColor;
        });
    }

    async function selectHostLeftViewMode(mode) {
        try {
            const rawMode = String(mode || 'MONITOR').toUpperCase();
            const normMode = (rawMode === 'DEFAULT') ? 'MONITOR' : rawMode;
            const subMode = (normMode === 'MONITOR') ? 'LIVE' : (normMode === 'PRODUCTS' ? 'PRODUCTS' : 'WEB');
            updateHostModeButtonsUI(normMode);
            const { ok, data } = await safeFetchJson('/api/host/view-mode', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ mode: normMode, sub_mode: subMode })
            });
            if (!ok) {
                toast(data.message || '쇼호스트 화면 모드 변경 실패');
                return;
            }
            try {
                syncChannel.postMessage({
                    type: 'HOST_VIEW_MODE_UPDATE',
                    mode: normMode,
                    host_view_mode: data.host_view_mode,
                    platform_screens: data.platform_screens
                });
            } catch (err) {}
            syncHostStudioMonitor();
            toast('📺 쇼호스트 화면 모드가 변경되었습니다.');
        } catch (e) {
            console.error('쇼호스트 화면 전환 오류:', e);
        }
    }

    function openHostSiteControllerFromBroadcast() {
        const base = getObsBase();
        const url = base ? `${base}/host/site-controller` : '/host/site-controller';
        hostSitePopupWin = global.open(
            url,
            'HostSiteControllerWindow',
            'width=1360,height=920,menubar=no,toolbar=no,location=no,status=no,resizable=yes,scrollbars=yes'
        );
    }

    async function stopHostSiteMirror() {
        await selectHostLeftViewMode('MONITOR');
    }

    async function reloadHostPrompterView() {
        const btn = document.getElementById('btnReloadHostView');
        try {
            if (btn) {
                btn.innerText = '⏳ 새로고침 중...';
                btn.disabled = true;
            }
            const { ok, data } = await safeFetchJson('/api/host/reload', { method: 'POST' });
            if (!ok) {
                toast(data.message || '호스트 새로고침 요청 실패');
                if (btn) {
                    btn.innerText = '🔄 호스트 새로고침';
                    btn.disabled = false;
                }
                return;
            }
            try {
                syncChannel.postMessage({ type: 'RELOAD_HOST_VIEW', seq: data.host_reload_seq || Date.now() });
            } catch (err) {}
            toast('🔄 쇼호스트 화면에 새로고침 신호를 보냈습니다.');
            if (btn) {
                btn.innerText = '✅ 완료';
                setTimeout(() => {
                    btn.innerText = '🔄 호스트 새로고침';
                    btn.disabled = false;
                }, 1000);
            }
        } catch (e) {
            if (btn) {
                btn.innerText = '🔄 호스트 새로고침';
                btn.disabled = false;
            }
        }
    }

    async function startHostTimer(minutes) {
        try {
            const { ok, data } = await safeFetchJson('/api/host/timer', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ action: 'start', minutes: minutes, label: `⚡ ${minutes}분 코너 진행` })
            });
            if (!ok) {
                toast(data.message || '쇼호스트 코너 타이머 시작 실패');
                return;
            }
            toast(`⏳ 쇼호스트 코너 타이머 ${minutes}분이 시작되었습니다.`);
        } catch (e) {
            console.error('타이머 오류:', e);
        }
    }

    async function stopHostTimer() {
        try {
            const { ok, data } = await safeFetchJson('/api/host/timer', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ action: 'stop' })
            });
            if (!ok) {
                toast(data.message || '쇼호스트 코너 타이머 종료 실패');
                return;
            }
            toast('⏹️ 쇼호스트 코너 타이머가 종료되었습니다.');
        } catch (e) {
            console.error('타이머 종료 오류:', e);
        }
    }

    let dismissedStudioTipId = '';

    function dismissStudioChatTip() {
        const banner = document.getElementById('studioChatTipBanner');
        if (!banner) return;
        const curId = banner.dataset.tipId || '';
        if (curId) dismissedStudioTipId = curId;
        banner.style.display = 'none';
    }

    function renderStudioChatTipBanner(tip) {
        const banner = document.getElementById('studioChatTipBanner');
        if (!banner) return;
        if (!tip || !tip.has_tip) {
            banner.style.display = 'none';
            banner.dataset.tipId = '';
            return;
        }
        const tipId = String(tip.tip_id || '');
        if (tipId && dismissedStudioTipId && tipId === dismissedStudioTipId) {
            banner.style.display = 'none';
            return;
        }
        banner.dataset.tipId = tipId;
        const textEl = document.getElementById('studioChatTipText');
        const detailEl = document.getElementById('studioChatTipDetail');
        if (textEl) {
            textEl.innerText = tip.badge_text || '';
            if (detailEl) detailEl.innerText = tip.detail_text || '';
        } else {
            banner.innerHTML = `
                <div style="display:flex; align-items:center; gap:8px; min-width:0; flex:1;">
                    <span style="font-weight:800; color:#3730a3; font-size:0.8rem;">${escapeHtml(tip.badge_text || '')}</span>
                    ${tip.detail_text ? `<span style="font-size:0.74rem; color:#475569; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">${escapeHtml(tip.detail_text)}</span>` : ''}
                </div>
                <button type="button" onclick="dismissStudioChatTip()" aria-label="팁 닫기" style="background:transparent; border:none; color:#64748b; cursor:pointer; font-weight:800; padding:2px 6px;">✕</button>
            `;
        }
        banner.classList.toggle('is-urgent', tip.priority === 'URGENT');
        banner.style.display = 'flex';
    }

    let isSyncingHostMonitor = false;
    async function syncHostStudioMonitor() {
        if (isSyncingHostMonitor) return;
        isSyncingHostMonitor = true;
        try {
            const { ok, data } = await safeFetchJson('/api/host/data?source=studio', { timeoutMs: 4500 });
            if (!ok) return;

            if (Object.prototype.hasOwnProperty.call(data, 'host_tip')) {
                renderStudioChatTipBanner(data.host_tip);
            }

            const cueRow = document.getElementById('activeCueRow');
            const cueText = document.getElementById('activeCueText');
            const qRow = document.getElementById('activeQuestionRow');
            const qText = document.getElementById('activeQuestionText');
            const idleText = document.getElementById('idleHostScreenText');
            const dot = document.getElementById('hostMonitorDot');

            let hasActive = false;

            if (data.latest_cue && data.latest_cue.cue_text) {
                hasActive = true;
                if (cueRow) cueRow.style.display = 'flex';
                if (cueText) {
                    const pri = data.latest_cue.priority || 'NORMAL';
                    const priKr = pri === 'URGENT' ? '긴급' : (pri === 'WARNING' ? '주의' : (pri === 'PRAISE' ? '칭찬' : '일반'));
                    cueText.innerText = `[${priKr}] ${data.latest_cue.cue_text}`;
                }
            } else if (cueRow) {
                cueRow.style.display = 'none';
            }

            if (data.pinned_question && data.pinned_question.question) {
                hasActive = true;
                if (qRow) qRow.style.display = 'flex';
                if (qText) qText.innerText = `⭐ @${data.pinned_question.user}: "${data.pinned_question.question}"`;
            } else if (qRow) {
                qRow.style.display = 'none';
            }

            const siteRow = document.getElementById('activeSiteMirrorRow');
            const siteText = document.getElementById('activeSiteMirrorText');
            const siteBadge = document.getElementById('hostSiteMirrorStatusBadge');
            const studioModeBadge = document.getElementById('studioHostModeBadge');
            const viewModeObj = data.host_view_mode || { mode: 'MONITOR', sub_mode: 'LIVE' };
            let curMode = (viewModeObj.mode || 'MONITOR').toUpperCase();
            if (curMode === 'DEFAULT' || curMode === 'PRODUCTS') curMode = 'MONITOR';
            updateHostModeButtonsUI(curMode);

            const modeLabelMap = {
                YOUTUBE: '▶️ 유튜브 실시간 화면',
                TIKTOK: '🎵 틱톡 실시간 화면',
                INSTAGRAM: '📸 인스타 실시간 화면'
            };
            if (curMode !== 'MONITOR' && modeLabelMap[curMode]) {
                hasActive = true;
                if (siteRow) siteRow.style.display = 'flex';
                if (siteText) siteText.innerText = `📺 쇼호스트 표시 중: ${modeLabelMap[curMode]}`;
                if (siteBadge) {
                    siteBadge.innerText = modeLabelMap[curMode];
                    siteBadge.style.color = '#0284c7';
                }
                if (studioModeBadge) studioModeBadge.innerText = modeLabelMap[curMode];
            } else {
                if (siteRow) siteRow.style.display = 'none';
                if (siteBadge) {
                    siteBadge.innerText = '📺 3분할 기본';
                    siteBadge.style.color = '#047857';
                }
                if (studioModeBadge) studioModeBadge.innerText = '📺 3분할 기본';
            }

            if (idleText) idleText.style.display = hasActive ? 'none' : 'block';
            if (dot) {
                dot.style.background = hasActive ? '#ef4444' : '#10b981';
                dot.style.boxShadow = hasActive ? '0 0 8px #ef4444' : 'none';
            }
        } catch (e) {} finally {
            isSyncingHostMonitor = false;
        }
    }

    // ------------------------------------------------------------------
    // 13. 실시간 댓글 행운권 추첨기 모달
    // ------------------------------------------------------------------
    let currentCandidates = [];

    function openLotteryModal() {
        const modal = document.getElementById('lotteryModal');
        if (modal) modal.style.display = 'flex';
        refreshLotteryCandidates();
    }

    function closeLotteryModal() {
        const modal = document.getElementById('lotteryModal');
        if (modal) modal.style.display = 'none';
    }

    async function refreshLotteryCandidates() {
        const kwInput = document.getElementById('lotteryKeywordInput');
        const kw = (kwInput ? kwInput.value.trim() : '') || '추첨';
        const countEl = document.getElementById('lotteryCandidateCount');
        const listEl = document.getElementById('lotteryCandidateChips');
        if (countEl) countEl.innerText = '집계 중...';
        if (listEl) listEl.innerHTML = '<span style="color:#64748b; font-size:0.75rem;">댓글 목록을 검색하는 중...</span>';

        try {
            const { ok, data } = await safeFetchJson(`/api/lottery/candidates?keyword=${encodeURIComponent(kw)}`);
            if (ok && data.status === 'ok') {
                currentCandidates = data.candidates || [];
                if (countEl) countEl.innerText = `${currentCandidates.length}명 참여 중`;
                if (listEl) {
                    if (currentCandidates.length === 0) {
                        listEl.innerHTML = `<span style="color:#dc2626; font-size:0.75rem;">'${escapeHtml(kw)}' 키워드가 포함된 댓글 작성자가 아직 없습니다.</span>`;
                    } else {
                        listEl.innerHTML = currentCandidates.slice(0, 30).map((c) => `
                            <span style="background:#ffffff; border:1px solid #cbd5e1; padding:2px 8px; border-radius:12px; font-size:0.72rem; color:#0f172a; font-weight:700;">
                                ${escapeHtml(c.user)} <span style="color:#64748b; font-size:0.65rem;">(${escapeHtml(c.platform)})</span>
                            </span>
                        `).join('') + (currentCandidates.length > 30 ? `<span style="color:#b45309; font-size:0.72rem; font-weight:700;"> 외 ${currentCandidates.length - 30}명</span>` : '');
                    }
                }
            }
        } catch (e) {
            if (countEl) countEl.innerText = '오류';
            if (listEl) listEl.innerHTML = '<span style="color:#dc2626; font-size:0.75rem;">후보 목록 조회 실패</span>';
        }
    }

    async function executeLotteryDraw() {
        if (currentCandidates.length === 0) {
            toast('추첨 후보 대상자가 없습니다. 먼저 키워드를 확인하고 [새로고침]을 눌러주세요.');
            return;
        }
        const prizeInput = document.getElementById('lotteryPrizeInput');
        const kwInput = document.getElementById('lotteryKeywordInput');
        const prize = (prizeInput ? prizeInput.value.trim() : '') || '🎁 라이브 특별 사은품';
        const kw = (kwInput ? kwInput.value.trim() : '') || '추첨';
        const winnerBox = document.getElementById('lotteryWinnerResult');
        const winnerNameEl = document.getElementById('lotteryWinnerName');
        const drawBtn = document.getElementById('lotteryDrawBtn');

        if (drawBtn) {
            drawBtn.disabled = true;
            drawBtn.innerText = '🎲 추첨 진행 중...';
        }

        let rollCount = 0;
        const rollInterval = setInterval(() => {
            const randomCand = currentCandidates[Math.floor(Math.random() * currentCandidates.length)];
            if (winnerNameEl) {
                winnerNameEl.innerHTML = `<div style="font-size:1.25rem; color:#b45309; font-weight:900;">🎰 ${escapeHtml(randomCand.user)} (${escapeHtml(randomCand.platform)})</div>`;
            }
            if (winnerBox) winnerBox.style.display = 'block';
            rollCount++;
            if (rollCount > 15) clearInterval(rollInterval);
        }, 90);

        try {
            const { ok, data } = await safeFetchJson('/api/lottery/draw', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    keyword: kw,
                    prize_name: prize,
                    candidates: currentCandidates
                })
            });

            setTimeout(() => {
                clearInterval(rollInterval);
                if (drawBtn) {
                    drawBtn.disabled = false;
                    drawBtn.innerText = '🎲 다시 추첨하기';
                }
                const winner = data.winner || (data.winners && data.winners[0]);
                if (ok && data.status === 'ok' && winner) {
                    if (winnerBox) winnerBox.style.display = 'block';
                    if (winnerNameEl) {
                        winnerNameEl.innerHTML = `
                            <div style="font-size:1.45rem; color:#b45309; font-weight:900; margin-bottom:4px;">
                                🎉 ${escapeHtml(winner.user)} 님! 🎉
                            </div>
                            <div style="font-size:0.85rem; color:#334155;">
                                플랫폼: <strong>${escapeHtml(winner.platform)}</strong> | 상품: <strong style="color:#047857;">${escapeHtml(data.prize_name || prize)}</strong>
                            </div>
                            <div style="font-size:0.75rem; color:#64748b; margin-top:4px;">
                                "${escapeHtml(winner.message || '')}"
                            </div>
                        `;
                    }
                    soundEngine.playFanfare();
                    safeFetchJson('/api/host/cue', {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({
                            cue_text: `🎉 [추첨 당첨] '${winner.user}'님 축하합니다! (${data.prize_name || prize})`,
                            priority: 'URGENT'
                        })
                    }).catch(() => {});
                } else {
                    toast(data.message || '추첨 처리 중 오류가 발생했습니다.');
                }
            }, 1500);
        } catch (e) {
            clearInterval(rollInterval);
            if (drawBtn) {
                drawBtn.disabled = false;
                drawBtn.innerText = '🎲 행운의 당첨자 추첨하기';
            }
            toast('추첨 오류: ' + e.message);
        }
    }

    // ------------------------------------------------------------------
    // 14. 보기 설정 팝오버 / 작성 옵션 드로어
    // ------------------------------------------------------------------
    function clampChatViewPopover() {
        const wrap = document.getElementById('chatViewSettingsWrap');
        const pop = document.getElementById('chatViewPopover');
        if (!pop) return;
        pop.style.left = '';
        pop.style.right = '';
        if (!pop.classList.contains('open')) return;
        const vw = global.innerWidth || document.documentElement.clientWidth || 0;
        if (!vw) return;
        const rect = pop.getBoundingClientRect();
        if (rect.left < 8 || rect.right > vw - 8) {
            const refEl = wrap || pop.parentElement;
            const refRect = refEl ? refEl.getBoundingClientRect() : { left: 0, right: vw };
            const popW = rect.width || pop.offsetWidth || 210;
            let desiredLeft = refRect.right - popW;
            if (desiredLeft + popW > vw - 8) {
                desiredLeft = vw - popW - 8;
            }
            if (desiredLeft < 8) {
                desiredLeft = 8;
            }
            pop.style.left = `${Math.round(desiredLeft - refRect.left)}px`;
            pop.style.right = 'auto';
        }
    }

    function toggleChatViewPopover(forceState) {
        const pop = document.getElementById('chatViewPopover');
        if (!pop) return;
        const shouldOpen = typeof forceState === 'boolean' ? forceState : !pop.classList.contains('open');
        pop.classList.toggle('open', shouldOpen);
        clampChatViewPopover();
    }

    global.addEventListener('resize', () => {
        const pop = document.getElementById('chatViewPopover');
        if (pop && pop.classList.contains('open')) {
            clampChatViewPopover();
        }
    });

    document.addEventListener('click', (e) => {
        const wrap = document.getElementById('chatViewSettingsWrap');
        const pop = document.getElementById('chatViewPopover');
        if (wrap && pop && pop.classList.contains('open') && !wrap.contains(e.target)) {
            toggleChatViewPopover(false);
        }
    });

    function toggleComposerOptions(forceState) {
        const drawer = document.getElementById('composerOptionsDrawer');
        const btn = document.getElementById('btnToggleComposerOptions');
        if (!drawer) return;
        const shouldOpen = typeof forceState === 'boolean' ? forceState : !drawer.classList.contains('open');
        drawer.classList.toggle('open', shouldOpen);
        if (btn) {
            btn.style.background = shouldOpen ? '#eef2ff' : '';
            btn.style.borderColor = shouldOpen ? '#6366f1' : '';
            btn.style.color = shouldOpen ? '#3730a3' : '';
        }
    }

    // ------------------------------------------------------------------
    // 15. BroadcastChannel 리스너 & window 전역 노출 & 폴링 시작
    // ------------------------------------------------------------------
    if (syncChannel && typeof syncChannel.addEventListener === 'function') {
        syncChannel.addEventListener('message', (ev) => {
            const msg = (ev && ev.data) ? ev.data : {};
            if (msg.type === 'NEW_BROADCAST_RESET' || msg.type === 'RESTORE_BROADCAST') {
                resetBroadcastDashboardUI();
                fetchDashboardData(true);
                syncHostStudioMonitor();
            } else if (msg.type === 'LIVE_CHAT_SENT') {
                fetchDashboardData(true);
            } else if (msg.type === 'HOST_VIEW_MODE_UPDATE') {
                const nextMode = msg.mode || (msg.host_view_mode && msg.host_view_mode.mode);
                if (nextMode) updateHostModeButtonsUI(nextMode);
                syncHostStudioMonitor();
            }
        });
    }

    // window.* 명시 노출 (인라인 핸들러 및 테스트 호환성)
    Object.assign(global, {
        switchBroadcastMainTab,
        switchBroadcastSideTab,
        toggleSound,
        playOrderChime,
        playWarningBeep,
        playFanfare,
        toggleChatOrder,
        setFontSize,
        setChatFilter,
        setChatPlatformFilter,
        matchesChatPlatformFilter,
        verifyChatIntegrityNow,
        toggleChatViewPopover,
        toggleComposerOptions,
        toggleChatTargetPlatform,
        ensureYoutubeTargetIfActive,
        onLiveChatPlatformSelectChange,
        connectUnconnectedChatTargets,
        openYoutubeOutboundConnectModal,
        closeYoutubeOutboundConnectModal,
        triggerYoutubePcChromeLoginFromModal,
        triggerYoutubeOAuthFromModal,
        retryOutboundChat,
        toggleYtModalSuppressAuto,
        loadNinjaOutboundConfigForModal,
        saveNinjaOutboundFromModal,
        onLiveChatRoleChange,
        handleLiveChatInputKey,
        setQuickLiveChat,
        openQuickPhraseEditor,
        closeQuickPhraseEditor,
        toggleQuickPhraseEditMode,
        triggerQuickPhraseByIndex,
        saveQuickPhraseItem,
        deleteQuickPhraseItem,
        resetQuickPhrasesToDefault,
        openYoutubeLiveChatPopout,
        openTiktokLiveChatPopout,
        openInstagramLiveChatPopout,
        sendLiveChatFromControlTower,
        toggleBroadcastYtMembersModal,
        filterBroadcastChatByUser,
        renderBroadcastYoutubeViewers,
        renderBroadcastYoutubeModalList,
        sendHostGreetingForMember,
        setPreset,
        sendSimulatorChat,
        clearChatHistory,
        confirmOrderFromChat,
        rejectOrderFromChat,
        copyPaymentGuide,
        updateOrderStatus,
        toggleInlineReply,
        applyQuickChip,
        handleReplyKey,
        submitDirectReply,
        sendPDCue,
        setQuickCue,
        pushQuestionToHost,
        clearOnlyPDCue,
        clearOnlyHostQuestion,
        clearAllHostScreen,
        clearPDCue: clearAllHostScreen,
        selectHostLeftViewMode,
        openHostSiteControllerFromBroadcast,
        stopHostSiteMirror,
        reloadHostPrompterView,
        startHostTimer,
        stopHostTimer,
        syncHostStudioMonitor,
        openLotteryModal,
        closeLotteryModal,
        refreshLotteryCandidates,
        executeLotteryDraw,
        resetBroadcastDashboardUI,
        fetchDashboardData,
        renderStudioChatTipBanner,
        dismissStudioChatTip,
        setAutoReplyMode,
        openAutoReplyQuickModal,
        closeAutoReplyQuickModal,
        saveAutoReplyQuickConfig,
        saveAutoReplyRuleFromModal,
        editAutoReplyRuleInModal,
        toggleAutoReplyRuleEnabled,
        deleteAutoReplyRuleFromModal,
        resetAutoReplyQuickForm,
        resetAutoReplyPresets,
        insertAutoReplyVar,
        approveSuggestedReply,
        editSuggestedReply,
        dismissSuggestedReply,
        openLearnRuleFromChat
    });

    // ==========================================
    // ⚡ 비용 0원 문맥 자동 답변 컨트롤러
    // ==========================================
    let autoReplyConfigCache = { mode: 'AUTO', enable_question: true, enable_order: true, enable_greeting: false, default_cooldown_sec: 15, user_cooldown_sec: 10, context_memory_sec: 60 };
    let autoReplyRulesCache = [];
    let autoReplyVarsCache = [
        { key: 'user', label: '시청자' },
        { key: 'product', label: '상품명' },
        { key: 'live_price', label: '라이브특가' },
        { key: 'price', label: '정가' },
        { key: 'option_name', label: '옵션' },
        { key: 'option_stock', label: '옵션재고' },
        { key: 'available_options', label: '구매가능옵션' },
        { key: 'specs', label: '사양/스펙' },
        { key: 'shipping_info', label: '배송안내' },
        { key: 'exchange_info', label: '교환/반품' },
        { key: 'as_info', label: 'A/S안내' },
    ];

    function syncAutoReplyModeButtonsUI(mode) {
        const eff = String(mode || 'AUTO').toUpperCase();
        document.querySelectorAll('.auto-reply-mode-btn').forEach((btn) => {
            btn.classList.toggle('is-active', btn.dataset.mode === eff);
        });
    }

    function syncAutoReplyConfigFormUI() {
        syncAutoReplyModeButtonsUI(autoReplyConfigCache.mode);
        const setChk = (id, v) => { const el = document.getElementById(id); if (el) el.checked = !!v; };
        const setVal = (id, v) => { const el = document.getElementById(id); if (el) el.value = (v === undefined || v === null) ? '' : v; };
        setChk('arCfgQuestion', autoReplyConfigCache.enable_question);
        setChk('arCfgOrder', autoReplyConfigCache.enable_order);
        setChk('arCfgGreeting', autoReplyConfigCache.enable_greeting);
        setVal('arCfgCooldown', autoReplyConfigCache.default_cooldown_sec ?? 15);
        setVal('arCfgUserCooldown', autoReplyConfigCache.user_cooldown_sec ?? 10);
        setVal('arCfgMemorySec', autoReplyConfigCache.context_memory_sec ?? 60);

        setChk('arCfgNewUserWelcome', autoReplyConfigCache.enable_new_user_welcome !== false);
        setVal('arCfgWelcomeTemplate', autoReplyConfigCache.welcome_message_template || '');
        setChk('arCfgPurchaseReply', autoReplyConfigCache.enable_purchase_reply !== false);
        setVal('arCfgPurchaseLink', autoReplyConfigCache.purchase_link_url || '');
        setVal('arCfgPurchaseTemplate', autoReplyConfigCache.purchase_reply_template || '');
        setVal('arCfgProductTarget', autoReplyConfigCache.product_reply_target || 'PROMPTER');
        setChk('arCfgPolicyFaq', autoReplyConfigCache.enable_policy_faq !== false);
        setVal('arCfgShippingPolicyReply', autoReplyConfigCache.shipping_policy_reply || '');
        setVal('arCfgExchangePolicyReply', autoReplyConfigCache.exchange_policy_reply || '');
        setChk('arCfgPraiseReply', autoReplyConfigCache.enable_praise_reply !== false);
        setVal('arCfgPraiseTemplate', autoReplyConfigCache.praise_reply_template || '');
        setVal('arCfgPraiseCooldown', autoReplyConfigCache.praise_cooldown_sec ?? 25);
    }

    function renderAutoReplyVarChips() {
        const box = document.getElementById('arVarChipsBox');
        if (!box) return;
        box.innerHTML = autoReplyVarsCache.map((v) =>
            `<button type="button" class="auto-reply-var-chip" onclick="insertAutoReplyVar('${escapeHtml(v.key)}')">{${escapeHtml(v.key)}} · ${escapeHtml(v.label)}</button>`
        ).join('');
    }

    function insertAutoReplyVar(varKey) {
        const ta = document.getElementById('arRuleTemplate');
        if (!ta) return;
        const token = `{${varKey}}`;
        const start = ta.selectionStart ?? ta.value.length;
        const end = ta.selectionEnd ?? ta.value.length;
        ta.value = ta.value.slice(0, start) + token + ta.value.slice(end);
        ta.focus();
        ta.setSelectionRange(start + token.length, start + token.length);
    }

    async function loadAutoReplyState() {
        try {
            const { ok, data } = await safeFetchJson('/api/auto-reply/rules');
            if (ok && data.status === 'ok') {
                autoReplyRulesCache = Array.isArray(data.rules) ? data.rules : [];
                if (data.config) autoReplyConfigCache = data.config;
                if (Array.isArray(data.template_variables) && data.template_variables.length > 0) {
                    autoReplyVarsCache = data.template_variables;
                }
                syncAutoReplyConfigFormUI();
                renderAutoReplyVarChips();
                renderAutoReplyQuickRulesList();
            }
        } catch (e) {}
    }

    async function setAutoReplyMode(mode) {
        const norm = String(mode || '').toUpperCase();
        if (!['OFF', 'ASSIST', 'AUTO'].includes(norm)) return;
        try {
            const { ok, data } = await safeFetchJson('/api/auto-reply/config', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ mode: norm }),
            });
            if (ok && data.status === 'ok') {
                autoReplyConfigCache = data.config || { ...autoReplyConfigCache, mode: norm };
                syncAutoReplyConfigFormUI();
                const labels = {
                    OFF: '⏸ 자동 답변이 꺼졌습니다.',
                    ASSIST: '💡 추천 초안 모드로 전환되었습니다. (클릭 승인 후 전송)',
                    AUTO: '⚡ 완전 자동 답변 모드로 전환되었습니다. (비용 0원)',
                };
                if (typeof toast === 'function') toast(labels[norm]);
            }
        } catch (e) {}
    }

    async function saveAutoReplyQuickConfig(explicitSave = false) {
        const getChk = (id, fb) => { const el = document.getElementById(id); return el ? !!el.checked : fb; };
        const getStr = (id) => { const el = document.getElementById(id); return el ? String(el.value || '').trim() : ''; };
        const payload = {
            enable_question: getChk('arCfgQuestion', true),
            enable_order: getChk('arCfgOrder', true),
            enable_greeting: getChk('arCfgGreeting', false),
            default_cooldown_sec: Number(document.getElementById('arCfgCooldown')?.value || 15),
            user_cooldown_sec: Number(document.getElementById('arCfgUserCooldown')?.value || 10),
            context_memory_sec: Number(document.getElementById('arCfgMemorySec')?.value || 60),
            enable_new_user_welcome: getChk('arCfgNewUserWelcome', true),
            welcome_message_template: getStr('arCfgWelcomeTemplate'),
            enable_purchase_reply: getChk('arCfgPurchaseReply', true),
            purchase_link_url: getStr('arCfgPurchaseLink'),
            purchase_reply_template: getStr('arCfgPurchaseTemplate'),
            product_reply_target: getStr('arCfgProductTarget') || 'PROMPTER',
            enable_policy_faq: getChk('arCfgPolicyFaq', true),
            shipping_policy_reply: getStr('arCfgShippingPolicyReply'),
            exchange_policy_reply: getStr('arCfgExchangePolicyReply'),
            enable_praise_reply: getChk('arCfgPraiseReply', true),
            praise_reply_template: getStr('arCfgPraiseTemplate'),
            praise_cooldown_sec: Number(document.getElementById('arCfgPraiseCooldown')?.value ?? 25),
        };
        try {
            const { ok, data } = await safeFetchJson('/api/auto-reply/config', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload),
            });
            if (ok && data.status === 'ok') {
                autoReplyConfigCache = data.config;
                if (typeof toast === 'function') {
                    toast(explicitSave ? '💾 핵심 자동 답변 설정이 저장되었습니다.' : '⚙️ 자동 답변 설정이 저장되었습니다.');
                }
            }
        } catch (e) {}
    }

    function openAutoReplyQuickModal() {
        const modal = document.getElementById('autoReplyQuickModal');
        if (modal) {
            modal.classList.add('open');
            modal.style.display = 'flex';
        }
        loadAutoReplyState();
    }

    function closeAutoReplyQuickModal() {
        const modal = document.getElementById('autoReplyQuickModal');
        if (modal) {
            modal.classList.remove('open');
            modal.style.display = 'none';
        }
    }

    function renderAutoReplyQuickRulesList() {
        const listEl = document.getElementById('arQuickRulesList');
        const cntEl = document.getElementById('arRuleCount');
        if (cntEl) cntEl.innerText = String(autoReplyRulesCache.length);
        if (!listEl) return;
        if (autoReplyRulesCache.length === 0) {
            listEl.innerHTML = '<div style="text-align:center; padding:18px; color:#64748b; font-size:0.8rem;">등록된 자동 답변 규칙이 없습니다.</div>';
            return;
        }
        listEl.innerHTML = autoReplyRulesCache.map((r) => {
            const kwHtml = (r.keywords || []).slice(0, 6).map((k) => `<span class="auto-reply-kw-chip">${escapeHtml(k)}</span>`).join(' ');
            return `
                <div class="auto-reply-rule-row ${r.is_enabled ? '' : 'is-disabled'}">
                    <div style="display:flex; justify-content:space-between; align-items:center; gap:8px; flex-wrap:wrap;">
                        <div style="display:flex; align-items:center; gap:6px; flex-wrap:wrap;">
                            <label class="switch" title="규칙 활성화 토글">
                                <input type="checkbox" role="switch" aria-label="${escapeHtml(r.name)} 활성화" ${r.is_enabled ? 'checked' : ''} onchange="toggleAutoReplyRuleEnabled(${Number(r.id)}, this.checked)">
                                <span class="slider"></span>
                            </label>
                            <strong style="font-size:0.82rem; color:#0f172a;">${escapeHtml(r.name)}</strong>
                            <span style="font-size:0.68rem; font-weight:800; padding:1px 6px; border-radius:4px; background:#e0e7ff; color:#3730a3;">${escapeHtml(r.category)}</span>
                            <span style="font-size:0.68rem; color:#64748b;">적중 ${Number(r.hit_count || 0)}회 · 쿨다운 ${Number(r.cooldown_sec || 0)}초</span>
                        </div>
                        <div style="display:flex; gap:4px;">
                            <button type="button" class="btn-guide-mini" onclick="editAutoReplyRuleInModal(${Number(r.id)})">수정</button>
                            <button type="button" class="btn-guide-mini" style="color:#b91c1c;" onclick="deleteAutoReplyRuleFromModal(${Number(r.id)})">삭제</button>
                        </div>
                    </div>
                    <div style="display:flex; gap:4px; flex-wrap:wrap;">${kwHtml}</div>
                    <div style="font-size:0.76rem; color:#334155;">${escapeHtml(r.reply_template)}</div>
                </div>
            `;
        }).join('');
    }

    function resetAutoReplyQuickForm() {
        document.getElementById('arRuleId').value = '';
        document.getElementById('arFormTitle').innerText = '➕ 새 자동 답변 규칙 추가';
        document.getElementById('arRuleName').value = '';
        document.getElementById('arRuleCategory').value = 'QUESTION';
        document.getElementById('arRuleMatchMode').value = 'ANY';
        document.getElementById('arRuleCooldown').value = '15';
        document.getElementById('arRuleKeywords').value = '';
        document.getElementById('arRuleExcludes').value = '';
        document.getElementById('arRuleTemplate').value = '';
        document.getElementById('arRuleFallback').value = '';
    }

    function editAutoReplyRuleInModal(ruleId) {
        const r = autoReplyRulesCache.find((x) => Number(x.id) === Number(ruleId));
        if (!r) return;
        document.getElementById('arRuleId').value = String(r.id);
        document.getElementById('arFormTitle').innerText = `✏️ 규칙 수정: ${r.name}`;
        document.getElementById('arRuleName').value = r.name || '';
        document.getElementById('arRuleCategory').value = r.category || 'QUESTION';
        document.getElementById('arRuleMatchMode').value = r.match_mode || 'ANY';
        document.getElementById('arRuleCooldown').value = String(r.cooldown_sec ?? 15);
        document.getElementById('arRuleKeywords').value = (r.keywords || []).join(', ');
        document.getElementById('arRuleExcludes').value = (r.exclude_keywords || []).join(', ');
        document.getElementById('arRuleTemplate').value = r.reply_template || '';
        document.getElementById('arRuleFallback').value = r.fallback_reply || '';
        document.getElementById('arRuleName').focus();
    }

    async function saveAutoReplyRuleFromModal() {
        const rid = document.getElementById('arRuleId').value.trim();
        const payload = {
            name: document.getElementById('arRuleName').value.trim(),
            category: document.getElementById('arRuleCategory').value,
            match_mode: document.getElementById('arRuleMatchMode').value,
            cooldown_sec: Number(document.getElementById('arRuleCooldown').value || 15),
            keywords: document.getElementById('arRuleKeywords').value.split(',').map((s) => s.trim()).filter(Boolean),
            exclude_keywords: document.getElementById('arRuleExcludes').value.split(',').map((s) => s.trim()).filter(Boolean),
            reply_template: document.getElementById('arRuleTemplate').value.trim(),
            fallback_reply: document.getElementById('arRuleFallback').value.trim(),
        };
        if (!payload.name || !payload.reply_template) {
            alert('규칙 이름과 답변 문구를 모두 입력해 주세요.');
            return;
        }
        const url = rid ? `/api/auto-reply/rules/${rid}` : '/api/auto-reply/rules';
        const method = rid ? 'PUT' : 'POST';
        const { ok, data } = await safeFetchJson(url, {
            method,
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload),
        });
        if (ok && data.status === 'ok') {
            autoReplyRulesCache = Array.isArray(data.rules) ? data.rules : autoReplyRulesCache;
            renderAutoReplyQuickRulesList();
            resetAutoReplyQuickForm();
            if (typeof toast === 'function') toast(rid ? '✅ 자동 답변 규칙이 수정되었습니다.' : '✅ 새 자동 답변 규칙이 추가되었습니다.');
        } else {
            alert('저장 실패: ' + (data.message || '오류'));
        }
    }

    async function toggleAutoReplyRuleEnabled(ruleId, enabled) {
        const { ok, data } = await safeFetchJson(`/api/auto-reply/rules/${ruleId}`, {
            method: 'PATCH',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ is_enabled: !!enabled }),
        });
        if (ok && data.status === 'ok') {
            autoReplyRulesCache = Array.isArray(data.rules) ? data.rules : autoReplyRulesCache;
            renderAutoReplyQuickRulesList();
        }
    }

    async function deleteAutoReplyRuleFromModal(ruleId) {
        if (!confirm('이 자동 답변 규칙을 삭제하시겠습니까?')) return;
        const { ok, data } = await safeFetchJson(`/api/auto-reply/rules/${ruleId}`, { method: 'DELETE' });
        if (ok && data.status === 'ok') {
            autoReplyRulesCache = Array.isArray(data.rules) ? data.rules : autoReplyRulesCache;
            renderAutoReplyQuickRulesList();
            if (typeof toast === 'function') toast('🗑️ 규칙이 삭제되었습니다.');
        }
    }

    async function resetAutoReplyPresets() {
        if (!confirm('기본 프리셋 8종을 복원하시겠습니까? (직접 추가한 규칙은 유지됩니다)')) return;
        const { ok, data } = await safeFetchJson('/api/auto-reply/rules/reset-presets', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ keep_custom: true }),
        });
        if (ok && data.status === 'ok') {
            autoReplyRulesCache = Array.isArray(data.rules) ? data.rules : [];
            renderAutoReplyQuickRulesList();
            if (typeof toast === 'function') toast('↺ 기본 프리셋 8종이 복원되었습니다.');
        }
    }

    async function approveSuggestedReply(chatId, replyText, user, msg, ruleId) {
        const origChat = allChatsCache.find((c) => getCanonicalChatId(c) === String(chatId));
        const originPlatform = origChat && OUTBOUND_SNS_LIST.includes(String(origChat.platform || '').toUpperCase())
            ? String(origChat.platform).toUpperCase()
            : undefined;
        const { ok, data } = await safeFetchJson('/api/auto-reply/suggestion/action', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                action: 'approve',
                chat_id: chatId,
                platform: originPlatform,
                reply_text: replyText,
                user,
                message: msg,
                matched_rule_id: ruleId ? Number(ruleId) : null,
            }),
        });
        if (ok && data.status === 'ok') {
            if (Array.isArray(data.recent_chats)) mergeChatsIntoCache(data.recent_chats);
            if (data.outbound_channels) updateChatOutboundChannelDots(data.outbound_channels);
            renderChatStream(true);
            const unconn = Array.isArray(data.unconnected_platforms) ? data.unconnected_platforms : [];
            if (unconn.length > 0) {
                if (typeof toast === 'function') toast(`⚡ 추천 답변 기록됨 · ${unconn.map((p) => OUTBOUND_LABEL_MAP[p] || p).join('·')} 미연결`);
            } else {
                if (typeof toast === 'function') toast('⚡ 추천 답변이 전송되었습니다.');
                scheduleFastOutboundStatusRefresh();
            }
        }
    }

    function editSuggestedReply(chatId, replyText) {
        const box = document.getElementById(`replyBox_${chatId}`);
        const input = document.getElementById(`replyInput_${chatId}`);
        if (box) box.style.display = 'flex';
        if (input) {
            input.value = replyText || '';
            setTimeout(() => input.focus(), 40);
        }
    }

    async function dismissSuggestedReply(chatId) {
        const { ok, data } = await safeFetchJson('/api/auto-reply/suggestion/action', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ action: 'dismiss', chat_id: chatId }),
        });
        if (ok && data.status === 'ok') {
            if (Array.isArray(data.recent_chats)) mergeChatsIntoCache(data.recent_chats);
            renderChatStream(true);
        }
    }

    async function openLearnRuleFromChat(chatId, question) {
        const input = document.getElementById(`replyInput_${chatId}`);
        const draftReply = input ? input.value.trim() : '';
        openAutoReplyQuickModal();
        try {
            const { ok, data } = await safeFetchJson('/api/auto-reply/learn-from-reply', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ question, preview_only: true }),
            });
            resetAutoReplyQuickForm();
            if (ok && data.status === 'ok') {
                document.getElementById('arRuleName').value = data.suggested_name || '';
                document.getElementById('arRuleKeywords').value = (data.suggested_keywords || []).join(', ');
            }
            if (draftReply) {
                document.getElementById('arRuleTemplate').value = draftReply;
            }
            document.getElementById('arFormTitle').innerText = '💾 질문·답변으로 새 규칙 저장';
        } catch (e) {}
    }

    global.addEventListener('message', (evt) => {
        if (evt && evt.data && evt.data.type === 'YT_OAUTH_CONNECTED') {
            ytModalAwaitingConnect = false;
            closeYoutubeOutboundConnectModal();
            fetchDashboardData(true);
            const flushedN = Number(evt.data.flushed || 0);
            if (typeof toast === 'function') {
                toast(flushedN > 0
                    ? `✅ YouTube OAuth 연결 완료! 대기 중이던 관리자 채팅 ${flushedN}건을 자동 전송했습니다.`
                    : '✅ YouTube OAuth 연결 완료! 이제 관리자 채팅이 클라우드에서 직접 전송됩니다.');
            }
        }
    });

    document.addEventListener('DOMContentLoaded', () => {
        syncSoundToggleBtnUI();
        loadSavedChatTargets();
        syncChatTargetChipsUI();
        try {
            const savedTab = localStorage.getItem(tKey('bc_main_active_tab'));
            if (savedTab) switchBroadcastMainTab(savedTab);
        } catch (e) {}
        renderQuickChatPhrases();
        loadAutoReplyState();
        fetchDashboardData();
        syncHostStudioMonitor();
        setInterval(fetchDashboardData, 1500);
        setInterval(syncHostStudioMonitor, 2500);
    });
})(window);
