/**
 * Live Bridge — 통합 방송·OBS 스튜디오 셸 & 반응형·교차 동기화 버스
 * - 테넌트 심 폴백, 단일 BroadcastChannel, 비차단 토스트, 전체화면, 더보기 메뉴
 * - 초보자 안내 배너 접기/숨기기, 모바일 탭 전환 + 0px 축소 방어, PC 드래그 리사이저
 * - 좌측 관제탑 <-> 우측 OBS 스튜디오 교차 동기화 버스 (window.UnifiedStudio)
 */
(function (global) {
    'use strict';

    // 1. 테넌트 심 폴백 (비테넌트 경로 및 선주입 방지 환경 보호)
    global.__OBS_BASE_URL__ = global.__OBS_BASE_URL__ || '';
    if (typeof global.obsTenantStorageKey !== 'function') {
        global.obsTenantStorageKey = function (k) { return k; };
    }
    if (typeof global.resolveStudioCameraUrl !== 'function') {
        global.resolveStudioCameraUrl = function (rawUrl, camSlot) {
            const url = String(rawUrl || '').trim();
            if (!url) return '';
            if (/^(?:https?:)?\/\//i.test(url) || url.startsWith('data:') || url.startsWith('blob:')) {
                return url;
            }
            const base = String(global.__OBS_BASE_URL__ || '').replace(/\/+$/, '');
            if (!base) return url;
            if (url === base || url.startsWith(base + '/')) {
                return url;
            }
            if (url.startsWith('/api/')) {
                return `${base}${url}`;
            }
            return url;
        };
    }

    // 2. 단일 BroadcastChannel('obs_overlay_sync') 공유 인스턴스
    if (!global.__UNIFIED_SYNC_CHANNEL__) {
        try {
            global.__UNIFIED_SYNC_CHANNEL__ = new BroadcastChannel('obs_overlay_sync');
        } catch (e) {
            global.__UNIFIED_SYNC_CHANNEL__ = {
                postMessage: function () {},
                addEventListener: function () {},
                removeEventListener: function () {}
            };
        }
    }

    function tKey(k) {
        try {
            return global.obsTenantStorageKey(k);
        } catch (e) {
            return k;
        }
    }

    // 3. 비차단 플로팅 토스트 (#studioToast / #toastMsg)
    let toastHideTimer = null;
    function showToast(msg) {
        const toast = document.getElementById('studioToast');
        const msgEl = document.getElementById('toastMsg');
        if (!toast || !msgEl) return;
        msgEl.innerText = msg == null ? '' : String(msg);
        toast.classList.add('show');
        if (toastHideTimer) clearTimeout(toastHideTimer);
        toastHideTimer = setTimeout(() => {
            toast.classList.remove('show');
        }, 2700);
    }
    global.showToast = showToast;

    // 4. 상단 통합 헤더 더보기 메뉴 토글 (#btnHeaderMoreMenu / #headerMoreMenuPopover)
    function clampPopoverToViewport(pop, anchorWrap) {
        if (!pop) return;
        pop.style.left = '';
        pop.style.right = '';
        if (!pop.classList.contains('open')) return;
        const vw = global.innerWidth || document.documentElement.clientWidth || 0;
        if (!vw) return;
        const rect = pop.getBoundingClientRect();
        if (rect.left < 8 || rect.right > vw - 8) {
            const refEl = anchorWrap || pop.parentElement;
            const refRect = refEl ? refEl.getBoundingClientRect() : { left: 0, right: vw };
            const popW = rect.width || pop.offsetWidth || 230;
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

    function toggleHeaderMoreMenu(forceState) {
        const wrap = document.getElementById('headerMoreMenuWrap');
        const btn = document.getElementById('btnHeaderMoreMenu');
        const pop = document.getElementById('headerMoreMenuPopover');
        if (!pop) return;
        const nextOpen = typeof forceState === 'boolean' ? forceState : !pop.classList.contains('open');
        pop.classList.toggle('open', nextOpen);
        if (btn) btn.setAttribute('aria-expanded', nextOpen ? 'true' : 'false');
        if (wrap) wrap.classList.toggle('open', nextOpen);
        clampPopoverToViewport(pop, wrap);
    }
    global.toggleHeaderMoreMenu = toggleHeaderMoreMenu;

    global.addEventListener('resize', () => {
        const wrap = document.getElementById('headerMoreMenuWrap');
        const pop = document.getElementById('headerMoreMenuPopover');
        if (pop && pop.classList.contains('open')) {
            clampPopoverToViewport(pop, wrap);
        }
    });

    document.addEventListener('click', (e) => {
        const wrap = document.getElementById('headerMoreMenuWrap');
        const pop = document.getElementById('headerMoreMenuPopover');
        if (wrap && pop && pop.classList.contains('open') && !wrap.contains(e.target)) {
            toggleHeaderMoreMenu(false);
        }
    });

    // 5. 전체화면 전환 (#fullscreenToggleBtn) 및 ?mode=window 감지
    function updateFullscreenBtnLabel(isFull) {
        const btn = document.getElementById('fullscreenToggleBtn');
        if (btn) {
            btn.innerHTML = isFull ? '<span>🗗 전체화면 해제</span>' : '<span>⛶ 전체화면</span>';
        }
    }

    function toggleFullscreen() {
        if (!document.fullscreenElement) {
            if (document.documentElement.requestFullscreen) {
                document.documentElement.requestFullscreen().catch((err) => {
                    showToast('전체화면 전환이 차단되었거나 지원되지 않습니다: ' + (err && err.message ? err.message : ''));
                });
            } else {
                showToast('현재 브라우저에서는 전체화면 API를 지원하지 않습니다.');
            }
        } else if (document.exitFullscreen) {
            document.exitFullscreen().catch(() => {});
        }
    }
    global.toggleFullscreen = toggleFullscreen;

    document.addEventListener('fullscreenchange', () => {
        const isFull = !!document.fullscreenElement;
        document.body.classList.toggle('is-fullscreen', isFull);
        updateFullscreenBtnLabel(isFull);
        requestAnimationFrame(() => {
            if (typeof global.resizeMonitorViewport === 'function') {
                global.resizeMonitorViewport();
            }
        });
    });

    if (String(global.location.search || '').includes('mode=window')) {
        document.body.classList.add('mode-window');
    }

    // 6. 초보자 3단계 빠른 시작 배너 (#beginnerGuideBar)
    function applyBeginnerGuideState() {
        const bar = document.getElementById('beginnerGuideBar');
        const btn = document.getElementById('btnToggleBeginnerGuide');
        if (!bar) return;
        try {
            const dismissed = localStorage.getItem(tKey('unified_studio_guide_dismissed')) === '1';
            const collapsed = localStorage.getItem(tKey('unified_studio_guide_collapsed')) === '1';
            bar.classList.toggle('is-dismissed', dismissed);
            bar.classList.toggle('is-collapsed', collapsed);
            if (btn) btn.innerText = collapsed ? '펼치기' : '접기';
        } catch (e) {}
    }

    function toggleBeginnerGuideCollapse() {
        const bar = document.getElementById('beginnerGuideBar');
        const btn = document.getElementById('btnToggleBeginnerGuide');
        if (!bar) return;
        const nextCollapsed = !bar.classList.contains('is-collapsed');
        bar.classList.toggle('is-collapsed', nextCollapsed);
        if (btn) btn.innerText = nextCollapsed ? '펼치기' : '접기';
        try {
            localStorage.setItem(tKey('unified_studio_guide_collapsed'), nextCollapsed ? '1' : '0');
        } catch (e) {}
    }
    global.toggleBeginnerGuideCollapse = toggleBeginnerGuideCollapse;

    function dismissBeginnerGuide() {
        const bar = document.getElementById('beginnerGuideBar');
        if (!bar) return;
        bar.classList.add('is-dismissed');
        try {
            localStorage.setItem(tKey('unified_studio_guide_dismissed'), '1');
        } catch (e) {}
        showToast('초보자 안내 배너를 숨겼습니다.');
    }
    global.dismissBeginnerGuide = dismissBeginnerGuide;

    // 7. 모바일·태블릿 (< 1280px) 상단 영역 전환 탭 (#mobilePaneTabs)
    let activeMobilePane = 'broadcast';

    function switchMobilePane(pane) {
        const target = (pane === 'obs') ? 'obs' : 'broadcast';
        activeMobilePane = target;

        const btnBc = document.getElementById('btnMobilePaneBroadcast');
        const btnObs = document.getElementById('btnMobilePaneObs');
        const panelBc = document.getElementById('panelBroadcastTower');
        const panelObs = document.getElementById('panelObsStudio');

        if (btnBc) btnBc.classList.toggle('active', target === 'broadcast');
        if (btnObs) btnObs.classList.toggle('active', target === 'obs');
        if (panelBc) panelBc.classList.toggle('mobile-active', target === 'broadcast');
        if (panelObs) panelObs.classList.toggle('mobile-active', target === 'obs');

        if (target === 'obs') {
            requestAnimationFrame(() => {
                if (typeof global.resizeMonitorViewport === 'function') {
                    global.resizeMonitorViewport();
                }
            });
        } else if (typeof global.closeStudioControlModal === 'function') {
            global.closeStudioControlModal();
        }
    }
    global.switchMobilePane = switchMobilePane;

    // .monitor-viewport-wrapper ResizeObserver로 0px 축소 방지
    let wrapperResizeObserver = null;
    function setupViewportWrapperObserver() {
        const wrapper = document.querySelector('.monitor-viewport-wrapper');
        if (!wrapper || typeof ResizeObserver === 'undefined') return;
        if (wrapperResizeObserver) wrapperResizeObserver.disconnect();
        wrapperResizeObserver = new ResizeObserver((entries) => {
            for (const entry of entries) {
                if (entry.contentRect && entry.contentRect.width > 0) {
                    requestAnimationFrame(() => {
                        if (typeof global.resizeMonitorViewport === 'function') {
                            global.resizeMonitorViewport();
                        }
                    });
                    break;
                }
            }
        });
        wrapperResizeObserver.observe(wrapper);
    }

    // 8. PC (>= 1280px) 드래그 분할 리사이저 (#workspaceResizer)
    function applyWorkspaceSplitPct(leftPct) {
        const workspace = document.getElementById('unifiedWorkspace');
        if (!workspace) return;
        if (global.innerWidth < 1280) {
            workspace.style.gridTemplateColumns = '';
            return;
        }
        const clamped = Math.max(30, Math.min(70, Number(leftPct) || 50));
        const rightPct = 100 - clamped;
        workspace.style.gridTemplateColumns = `minmax(0, ${clamped.toFixed(2)}fr) 6px minmax(0, ${rightPct.toFixed(2)}fr)`;
    }

    function syncResponsiveWorkspaceLayout() {
        const workspace = document.getElementById('unifiedWorkspace');
        if (!workspace) return;
        if (global.innerWidth < 1280) {
            // 모바일/태블릿 전환 시 PC 인라인 gridTemplateColumns 즉시 제거
            workspace.style.gridTemplateColumns = '';
        } else {
            let savedPct = 50;
            try {
                const raw = localStorage.getItem(tKey('unified_studio_split_pct'));
                if (raw !== null) {
                    const parsed = parseFloat(raw);
                    if (Number.isFinite(parsed) && parsed >= 30 && parsed <= 70) {
                        savedPct = parsed;
                    }
                }
            } catch (e) {}
            if (Math.abs(savedPct - 50) > 0.1) {
                applyWorkspaceSplitPct(savedPct);
            } else {
                workspace.style.gridTemplateColumns = '';
            }
        }
        requestAnimationFrame(() => {
            if (typeof global.resizeMonitorViewport === 'function') {
                global.resizeMonitorViewport();
            }
        });
    }

    function initWorkspaceResizer() {
        const resizer = document.getElementById('workspaceResizer');
        const workspace = document.getElementById('unifiedWorkspace');
        if (!resizer || !workspace) return;

        let isDragging = false;
        let lastLeftPct = 50;

        resizer.addEventListener('mousedown', (e) => {
            if (global.innerWidth < 1280) return;
            isDragging = true;
            resizer.classList.add('dragging');
            document.body.style.cursor = 'col-resize';
            document.body.style.userSelect = 'none';
            const iframe = document.getElementById('overlayIframe');
            if (iframe) iframe.style.pointerEvents = 'none';
            e.preventDefault();
        });

        global.addEventListener('mousemove', (e) => {
            if (!isDragging || global.innerWidth < 1280) return;
            const rect = workspace.getBoundingClientRect();
            const totalW = rect.width || global.innerWidth;
            if (totalW <= 760) return;
            const minPx = Math.max(360, totalW * 0.30);
            const maxPx = Math.min(totalW - 360, totalW * 0.70);
            const rawLeft = e.clientX - rect.left;
            const clampedPx = Math.max(minPx, Math.min(maxPx, rawLeft));
            lastLeftPct = (clampedPx / totalW) * 100;
            applyWorkspaceSplitPct(lastLeftPct);
            if (typeof global.resizeMonitorViewport === 'function') {
                global.resizeMonitorViewport();
            }
        });

        function finishDrag() {
            if (!isDragging) return;
            isDragging = false;
            resizer.classList.remove('dragging');
            document.body.style.cursor = '';
            document.body.style.userSelect = '';
            const iframe = document.getElementById('overlayIframe');
            if (iframe) iframe.style.pointerEvents = '';
            try {
                localStorage.setItem(tKey('unified_studio_split_pct'), lastLeftPct.toFixed(2));
            } catch (e) {}
            requestAnimationFrame(() => {
                if (typeof global.resizeMonitorViewport === 'function') {
                    global.resizeMonitorViewport();
                }
            });
        }

        global.addEventListener('mouseup', finishDrag);
        global.addEventListener('blur', finishDrag);

        resizer.addEventListener('dblclick', () => {
            if (global.innerWidth < 1280) return;
            lastLeftPct = 50;
            workspace.style.gridTemplateColumns = '';
            try {
                localStorage.removeItem(tKey('unified_studio_split_pct'));
            } catch (e) {}
            requestAnimationFrame(() => {
                if (typeof global.resizeMonitorViewport === 'function') {
                    global.resizeMonitorViewport();
                }
            });
            showToast('좌우 화면 비율이 50:50으로 초기화되었습니다.');
        });

        if (typeof global.matchMedia === 'function') {
            const mql = global.matchMedia('(min-width: 1280px)');
            const onMediaChange = () => syncResponsiveWorkspaceLayout();
            if (typeof mql.addEventListener === 'function') {
                mql.addEventListener('change', onMediaChange);
            } else if (typeof mql.addListener === 'function') {
                mql.addListener(onMediaChange);
            }
        }
        global.addEventListener('resize', syncResponsiveWorkspaceLayout);
    }

    // 9. 교차 동기화 버스 (window.UnifiedStudio)
    const shellEl = document.getElementById('unifiedStudioShell');
    const entryMode = (shellEl && shellEl.dataset && shellEl.dataset.entryMode) ? shellEl.dataset.entryMode : 'unified';
    const isWindowMode = String(global.location.search || '').includes('mode=window');
    const isWindowSubRole = isWindowMode && entryMode === 'broadcast';

    global.UnifiedStudio = {
        entryMode: entryMode,
        isWindowMode: isWindowMode,
        isWindowSubRole: isWindowSubRole,
        getSyncChannel: function () {
            return global.__UNIFIED_SYNC_CHANNEL__;
        },
        onBroadcastReset: function (payload) {
            if (typeof global.resetBroadcastDashboardUI === 'function') {
                try { global.resetBroadcastDashboardUI(); } catch (e) {}
            }
            if (typeof global.fetchDashboardData === 'function') {
                try { global.fetchDashboardData(true); } catch (e) {}
            }
            if (typeof global.syncHostStudioMonitor === 'function') {
                try { global.syncHostStudioMonitor(); } catch (e) {}
            }
            try {
                global.__UNIFIED_SYNC_CHANNEL__.postMessage(Object.assign({
                    type: 'NEW_BROADCAST_RESET',
                    timestamp: Date.now()
                }, payload || {}));
            } catch (e) {}
        },
        onStockChanged: function () {
            if (typeof global.loadProductList === 'function') {
                try { global.loadProductList(); } catch (e) {}
            }
        },
        onChatSent: function () {
            try {
                global.__UNIFIED_SYNC_CHANNEL__.postMessage({
                    type: 'LIVE_CHAT_SENT',
                    timestamp: Date.now()
                });
            } catch (e) {}
        }
    };

    // 초기 진입 시 실행
    document.addEventListener('DOMContentLoaded', () => {
        applyBeginnerGuideState();
        switchMobilePane(entryMode === 'obs' ? 'obs' : 'broadcast');
        initWorkspaceResizer();
        syncResponsiveWorkspaceLayout();
        setupViewportWrapperObserver();
    });
})(window);
