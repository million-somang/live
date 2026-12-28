const __admBootEl = document.getElementById('adminMallBootstrap');
let adminProducts = mallParseDataset(__admBootEl, 'products', []);
let adminCategories = mallParseDataset(__admBootEl, 'categories', []);
let adminCategoryLabels = mallParseDataset(__admBootEl, 'categoryLabels', {});
let adminPolicyDefaults = mallParseDataset(__admBootEl, 'policyDefaults', {});
let adminOrders = mallParseDataset(__admBootEl, 'orders', []);
let adminBanners = mallParseDataset(__admBootEl, 'banners', []);
let adminSuppliers = mallParseDataset(__admBootEl, 'suppliers', []);
const adminCarriers = mallParseDataset(__admBootEl, 'carriers', []);
const adminCurrentUserId = Number(mallParseDataset(__admBootEl, 'currentUserId', 0)) || 0;
const isTenantMall = Boolean(mallParseDataset(__admBootEl, 'isTenantMall', false));
let adminHqBank = mallParseDataset(__admBootEl, 'hqBank', {});
let hqCatalogItems = [];
let hqCatalogCategories = [];
let tenantSettlementsData = null;
let tenantSettlementStatusFilter = 'ALL';
let hqDispatchesData = null;
let hqDispatchSettlementFilter = 'ALL';
let hqDispatchTenantFilter = 'ALL';
let adminMembers = [];
let adminSalesData = null;
let activeSalesSubtab = 'analysis';
let activeOrderSubtab = 'ACTIVE';
let activeClaimSubtab = 'ALL';
let apDetailImages = [];
let apPendingUploads = 0;
let apEditorMode = 'visual';
let apEditorSavedRange = null;

const AP_EDITOR_BLOCKED_TAGS = new Set([
    'SCRIPT', 'STYLE', 'IFRAME', 'OBJECT', 'EMBED', 'APPLET', 'SVG', 'MATH',
    'TEMPLATE', 'NOSCRIPT', 'FORM', 'INPUT', 'BUTTON', 'TEXTAREA', 'SELECT', 'OPTION', 'META', 'LINK', 'BASE'
]);

function sanitizeAdminEditorPreviewHtml(rawHtml) {
    const text = String(rawHtml || '').trim();
    if (!text) return '';
    const doc = new DOMParser().parseFromString(text, 'text/html');
    const walk = (node) => {
        const children = Array.from(node.childNodes || []);
        children.forEach(ch => {
            if (ch.nodeType === 1) {
                const tag = String(ch.tagName || '').toUpperCase();
                if (AP_EDITOR_BLOCKED_TAGS.has(tag)) {
                    ch.remove();
                    return;
                }
                Array.from(ch.attributes || []).forEach(attr => {
                    const an = String(attr.name || '').toLowerCase();
                    const av = String(attr.value || '').trim();
                    if (an.startsWith('on')) {
                        ch.removeAttribute(attr.name);
                        return;
                    }
                    if (an === 'href' || an === 'src') {
                        const lower = av.replace(/[\x00-\x1f\x7f]/g, '').toLowerCase();
                        const ok = lower.startsWith('/') && !lower.startsWith('//')
                            || lower.startsWith('http://')
                            || lower.startsWith('https://')
                            || (an === 'href' && (lower.startsWith('#') || lower.startsWith('mailto:')));
                        if (!ok) {
                            ch.removeAttribute(attr.name);
                        }
                    } else if (an === 'style') {
                        if (/url\s*\(|expression\s*\(|@import|javascript:|vbscript:|data:/i.test(av)) {
                            ch.removeAttribute('style');
                        }
                    }
                });
                walk(ch);
            } else if (ch.nodeType === 8) {
                ch.remove();
            }
        });
    };
    walk(doc.body);
    return doc.body.innerHTML;
}

const AP_EDITOR_HTML_PASTE_RE = /<(?:div|p|h[1-6]|table|img|section|article|ul|ol|blockquote|span|strong|hr|br)\b[^>]*>|<!--/i;
const AP_EDITOR_ESCAPED_HTML_RE = /&lt;(?:div|p|h[1-6]|table|img|section|article|ul|ol|blockquote|span|strong)\b[^&]*&gt;|&lt;!--/i;
const AP_EDITOR_RICH_TAG_RE = /<(?:h[1-6]|table|img|strong|em|ul|ol|blockquote|span|a|section|article)\b|<p\s+style=|<div\s+style=/i;

function maybeUnescapeAdminEditorHtml(text) {
    if (!text || !AP_EDITOR_ESCAPED_HTML_RE.test(text) || AP_EDITOR_RICH_TAG_RE.test(text)) {
        return text;
    }
    const unwrapped = text.replace(/<\/?(?:div|p)\b[^>]*>|<br\s*\/?>/gi, '\n');
    const dec = document.createElement('textarea');
    dec.innerHTML = unwrapped;
    const decoded = dec.value;
    return AP_EDITOR_HTML_PASTE_RE.test(decoded) ? decoded : text;
}

function normalizeDetailHtmlForVisual(raw) {
    const text = maybeUnescapeAdminEditorHtml(String(raw || '').trim());
    if (!text) return '';
    if (!/<[a-zA-Z!/]/.test(text)) {
        return window.mallEscapeHtml(text).replace(/\r\n|\r|\n/g, '<br>');
    }
    return sanitizeAdminEditorPreviewHtml(text);
}

function handleAdminEditorPaste(event) {
    if (apEditorMode !== 'visual') return;
    const clip = event && (event.clipboardData || window.clipboardData);
    if (!clip) return;
    const plain = String(clip.getData('text/plain') || '');
    if (!plain || !AP_EDITOR_HTML_PASTE_RE.test(plain)) return;
    event.preventDefault();
    const safeHtml = sanitizeAdminEditorPreviewHtml(plain);
    if (safeHtml) {
        insertAdminEditorHtmlSnippet(safeHtml);
    }
}

function saveAdminEditorSelection() {
    const visual = document.getElementById('apDetailEditorVisual');
    const sel = window.getSelection ? window.getSelection() : null;
    if (!visual || !sel || sel.rangeCount === 0) return;
    const range = sel.getRangeAt(0);
    if (visual.contains(range.commonAncestorContainer)) {
        apEditorSavedRange = range.cloneRange();
    }
}

function restoreAdminEditorSelection() {
    const visual = document.getElementById('apDetailEditorVisual');
    if (!visual) return;
    visual.focus();
    if (apEditorSavedRange && window.getSelection) {
        try {
            const sel = window.getSelection();
            sel.removeAllRanges();
            sel.addRange(apEditorSavedRange);
        } catch (e) {}
    }
}

function syncAdminDetailEditorToTextarea() {
    if (apEditorMode !== 'visual') return;
    const visual = document.getElementById('apDetailEditorVisual');
    const ta = document.getElementById('apDetailContent');
    if (!visual || !ta) return;
    const hasMediaOrBlock = Boolean(visual.querySelector('img, hr, table'));
    const plain = (visual.textContent || '').replace(/\u00a0/g, ' ').trim();
    if (!hasMediaOrBlock && !plain) {
        ta.value = '';
        return;
    }
    ta.value = visual.innerHTML.trim();
}

function setAdminDetailEditorContent(rawHtml) {
    const ta = document.getElementById('apDetailContent');
    const visual = document.getElementById('apDetailEditorVisual');
    const val = String(rawHtml || '');
    if (ta) ta.value = val;
    if (visual) visual.innerHTML = normalizeDetailHtmlForVisual(val);
    apEditorSavedRange = null;
    switchAdminDetailEditorMode('visual', { skipSync: true });
}

function switchAdminDetailEditorMode(mode, opts = {}) {
    const nextMode = mode === 'source' ? 'source' : 'visual';
    const visual = document.getElementById('apDetailEditorVisual');
    const toolbar = document.getElementById('apEditorToolbar');
    const ta = document.getElementById('apDetailContent');
    const btnV = document.getElementById('btnApEditorVisual');
    const btnS = document.getElementById('btnApEditorSource');

    if (!opts.skipSync) {
        if (apEditorMode === 'visual' && nextMode === 'source') {
            syncAdminDetailEditorToTextarea();
        } else if (apEditorMode === 'source' && nextMode === 'visual' && visual && ta) {
            visual.innerHTML = normalizeDetailHtmlForVisual(ta.value);
        }
    }

    apEditorMode = nextMode;
    const isSource = nextMode === 'source';
    if (visual) visual.classList.toggle('ax-is-hidden', isSource);
    if (toolbar) toolbar.classList.toggle('ax-is-hidden', isSource);
    if (ta) ta.classList.toggle('ax-is-hidden', !isSource);
    if (btnV) {
        btnV.classList.toggle('active', !isSource);
        btnV.setAttribute('aria-selected', isSource ? 'false' : 'true');
    }
    if (btnS) {
        btnS.classList.toggle('active', isSource);
        btnS.setAttribute('aria-selected', isSource ? 'true' : 'false');
    }
}

function execAdminEditorCmd(cmd, value = null) {
    if (apEditorMode !== 'visual') return;
    restoreAdminEditorSelection();
    try {
        document.execCommand(cmd, false, value);
    } catch (e) {}
    saveAdminEditorSelection();
    syncAdminDetailEditorToTextarea();
}

function applyAdminEditorBlockFormat(tag) {
    if (apEditorMode !== 'visual') return;
    const cleanTag = ['p', 'h2', 'h3', 'blockquote'].includes(String(tag || '').toLowerCase()) ? tag : 'p';
    execAdminEditorCmd('formatBlock', `<${cleanTag}>`);
}

function insertAdminEditorHtmlSnippet(htmlSnippet) {
    if (apEditorMode !== 'visual') return;
    const visual = document.getElementById('apDetailEditorVisual');
    if (!visual) return;
    restoreAdminEditorSelection();
    let inserted = false;
    try {
        inserted = document.execCommand('insertHTML', false, htmlSnippet);
    } catch (e) {
        inserted = false;
    }
    if (!inserted) {
        visual.insertAdjacentHTML('beforeend', htmlSnippet);
    }
    saveAdminEditorSelection();
    syncAdminDetailEditorToTextarea();
}

function insertAdminEditorTable() {
    const tableHtml = '<table><thead><tr><th>항목</th><th>내용</th></tr></thead><tbody><tr><td>소재/규격</td><td>상세 내용을 입력하세요</td></tr></tbody></table><p><br></p>';
    insertAdminEditorHtmlSnippet(tableHtml);
}

function insertAdminEditorLink() {
    const rawUrl = window.prompt('이동할 링크 URL을 입력하세요 (예: https://... 또는 /product/1)', 'https://');
    if (!rawUrl) return;
    const trimmed = rawUrl.trim();
    if (!(/^(https?:\/\/|\/[^\/\\]|#)/i.test(trimmed))) {
        alert('https://, http:// 또는 / 로 시작하는 안전한 링크만 입력할 수 있습니다.');
        return;
    }
    restoreAdminEditorSelection();
    const sel = window.getSelection ? window.getSelection() : null;
    if (sel && !sel.isCollapsed) {
        execAdminEditorCmd('createLink', trimmed);
    } else {
        const safeEsc = window.mallEscapeHtml(trimmed);
        insertAdminEditorHtmlSnippet(`<a href="${safeEsc}" target="_blank" rel="noopener noreferrer">${safeEsc}</a>`);
    }
}

async function onAdminEditorInlineImageSelected(event) {
    const file = event.target && event.target.files && event.target.files[0];
    if (!file) return;
    const btn = document.getElementById('btnApEditorInlineImg');
    if (btn) btn.disabled = true;
    setAdminModalUploadBusy(1);
    try {
        const url = await uploadAdminSingleImage(file);
        const safeImg = window.mallSafeImageUrl(url);
        if (!safeImg) throw new Error('유효하지 않은 이미지 URL입니다.');
        const safeUrl = window.mallEscapeHtml(safeImg);
        insertAdminEditorHtmlSnippet(`<p><img src="${safeUrl}" alt="상품 상세 이미지" loading="lazy"></p>`);
    } catch (err) {
        alert('본문 이미지 업로드 오류: ' + err.message);
    } finally {
        event.target.value = '';
        if (btn) btn.disabled = false;
        setAdminModalUploadBusy(-1);
    }
}

const ORDER_CLAIM_STATUSES = ['환불요청', '환불완료', '교환요청', '교환완료'];
const ORDER_ACTIVE_STATUSES = ['결제대기', '상품준비중', '배송중', '배송완료'];
const ALL_ORDER_STATUS_OPTIONS = ['결제대기', '상품준비중', '배송중', '배송완료', '주문취소', '환불요청', '환불완료', '교환요청', '교환완료'];
const ALL_PAYMENT_STATUS_OPTIONS = ['입금대기', '입금완료', '환불대기', '환불완료'];

function switchAdminTab(tabName) {
    const tabs = ['products', 'categories', 'orders', 'claims', 'banners', 'sales', 'members', 'cs', 'reviews', 'promos', 'restock', 'notifications', 'ops', 'store', 'hq-settlements', 'hq-dispatches'];
    const tMap = { products: 'adminTabProducts', categories: 'adminTabCategories', orders: 'adminTabOrders', claims: 'adminTabClaims', banners: 'adminTabBanners', sales: 'adminTabSales', members: 'adminTabMembers', cs: 'adminTabCs', reviews: 'adminTabReviews', promos: 'adminTabPromos', restock: 'adminTabRestock', notifications: 'adminTabNotifications', ops: 'adminTabOps', store: 'adminTabStore', 'hq-settlements': 'adminTabTenantSettlements', 'hq-dispatches': 'adminTabHqDispatches' };
    const pMap = { products: 'adminPanelProducts', categories: 'adminPanelCategories', orders: 'adminPanelOrders', claims: 'adminPanelClaims', banners: 'adminPanelBanners', sales: 'adminPanelSales', members: 'adminPanelMembers', cs: 'adminPanelCs', reviews: 'adminPanelReviews', promos: 'adminPanelPromos', restock: 'adminPanelRestock', notifications: 'adminPanelNotifications', ops: 'adminPanelOps', store: 'adminPanelStore', 'hq-settlements': 'adminPanelTenantSettlements', 'hq-dispatches': 'adminPanelHqDispatches' };
    tabs.forEach(t => {
        const btn = document.getElementById(tMap[t]);
        const panel = document.getElementById(pMap[t]);
        const isSel = (t === tabName);
        if (btn) btn.classList.toggle('active', isSel);
        if (panel) panel.classList.toggle('ax-is-hidden', !isSel);
    });
    if (tabName === 'sales') {
        loadAdminSalesSummary();
    } else if (tabName === 'members') {
        loadAdminUsers();
    } else if (tabName === 'cs') {
        loadAdminCsData();
    } else if (tabName === 'reviews') {
        loadAdminReviews();
    } else if (tabName === 'promos') {
        loadAdminCoupons();
    } else if (tabName === 'restock') {
        loadAdminRestockAlerts();
    } else if (tabName === 'notifications') {
        loadAdminNotificationLogs();
    } else if (tabName === 'ops') {
        loadAdminOpsPanel();
    } else if (tabName === 'hq-settlements') {
        loadTenantSettlements();
    } else if (tabName === 'hq-dispatches') {
        loadHqDispatches();
    }
}

function switchOrderSubtab(subtabKey) {
    activeOrderSubtab = subtabKey || 'ACTIVE';
    document.querySelectorAll('#adminOrderSubtabs [data-order-subtab]').forEach(btn => {
        btn.classList.toggle('active', btn.dataset.orderSubtab === activeOrderSubtab);
    });
    renderAdminOrdersPanel();
}

function switchClaimSubtab(subtabKey) {
    activeClaimSubtab = subtabKey || 'ALL';
    document.querySelectorAll('#adminClaimSubtabs [data-claim-subtab]').forEach(btn => {
        btn.classList.toggle('active', btn.dataset.claimSubtab === activeClaimSubtab);
    });
    renderAdminClaimsPanel();
}

function rebuildCategoryLabelsMap() {
    const nextMap = {};
    (adminCategories || []).forEach(c => {
        if (c && c.code) {
            nextMap[String(c.code).toUpperCase()] = c.full_path || c.name || c.code;
        }
    });
    nextMap.ETC = '기타';
    adminCategoryLabels = nextMap;
}

function getAdminCategorySubtreeHeight(catId) {
    const cid = Number(catId);
    let maxChildH = 0;
    (adminCategories || []).forEach(c => {
        if (Number(c.parent_id || 0) === cid) {
            maxChildH = Math.max(maxChildH, getAdminCategorySubtreeHeight(c.id));
        }
    });
    return 1 + maxChildH;
}

function getAdminDescendantCodes(catCode) {
    const clean = String(catCode || '').trim().toUpperCase();
    if (!clean || clean === 'ALL') return new Set();
    const target = (adminCategories || []).find(c => String(c.code || '').toUpperCase() === clean);
    if (!target) return new Set([clean]);
    const tid = Number(target.id);
    const out = new Set([clean]);
    (adminCategories || []).forEach(c => {
        if (Array.isArray(c.path_ids) && c.path_ids.map(Number).includes(tid)) {
            out.add(String(c.code || '').toUpperCase());
        }
    });
    return out;
}

function updateCategoryDepthHint() {
    const parentSel = document.getElementById('catNewParent');
    const hintEl = document.getElementById('catNewDepthHint');
    if (!hintEl) return;
    const rawPid = parentSel ? parentSel.value : '';
    if (!rawPid) {
        hintEl.textContent = '1차 대분류로 등록됩니다. (최대 3단계: 대분류 > 중분류 > 소분류)';
        return;
    }
    const pCat = (adminCategories || []).find(c => Number(c.id) === Number(rawPid));
    if (!pCat) {
        hintEl.textContent = '1차 대분류로 등록됩니다.';
        return;
    }
    const nextDepth = Number(pCat.depth || 1) + 1;
    hintEl.textContent = `[${pCat.full_path || pCat.name}] 하위의 ${nextDepth}차 카테고리로 등록됩니다.`;
}

function prepareSubcategoryCreate(parentId) {
    const parentSel = document.getElementById('catNewParent');
    const nameEl = document.getElementById('catNewName');
    if (parentSel) {
        parentSel.value = String(parentId);
        updateCategoryDepthHint();
    }
    if (nameEl) {
        nameEl.focus();
        nameEl.scrollIntoView({ behavior: 'smooth', block: 'center' });
    }
}

function syncAdminProductCategoryPreview() {
    const hiddenEl = document.getElementById('apCategory');
    const previewEl = document.getElementById('apCategoryPathPreview');
    const code = String(hiddenEl?.value || 'ETC').toUpperCase();
    if (!previewEl) return;
    const label = adminCategoryLabels[code] || (code === 'ETC' ? '기타' : code);
    previewEl.textContent = `선택된 카테고리 경로: ${label}`;
}

function syncAdminProductCategoryValue() {
    const l1 = document.getElementById('apCatL1')?.value || '';
    const l2 = document.getElementById('apCatL2')?.value || '';
    const l3 = document.getElementById('apCatL3')?.value || '';
    const hiddenEl = document.getElementById('apCategory');
    const chosen = (l3 || l2 || l1 || 'ETC').toUpperCase();
    if (hiddenEl) hiddenEl.value = chosen;
    syncAdminProductCategoryPreview();
}

function populateAdminProductCatL3(selectedCode = '') {
    const l2Sel = document.getElementById('apCatL2');
    const l3Sel = document.getElementById('apCatL3');
    if (!l3Sel) return;
    const l2Code = String(l2Sel?.value || '').toUpperCase();
    const l2Cat = (adminCategories || []).find(c => String(c.code || '').toUpperCase() === l2Code && Number(c.depth || 1) === 2);
    const children = l2Cat
        ? (adminCategories || []).filter(c => Number(c.parent_id || 0) === Number(l2Cat.id) && Number(c.depth || 1) === 3)
        : [];
    if (!l2Cat || children.length === 0) {
        l3Sel.innerHTML = '<option value="">3차 소분류 없음</option>';
        l3Sel.disabled = true;
        l3Sel.value = '';
    } else {
        const opts = ['<option value="">(2차까지 선택)</option>'];
        children.forEach(c => {
            opts.push(`<option value="${window.mallEscapeHtml(c.code)}">${window.mallEscapeHtml(c.name)}</option>`);
        });
        l3Sel.innerHTML = opts.join('');
        l3Sel.disabled = false;
        const target = String(selectedCode || '').toUpperCase();
        l3Sel.value = Array.from(l3Sel.options).some(o => o.value.toUpperCase() === target) ? target : '';
    }
    syncAdminProductCategoryValue();
}

function populateAdminProductCatL2(selectedL2Code = '', selectedL3Code = '') {
    const l1Sel = document.getElementById('apCatL1');
    const l2Sel = document.getElementById('apCatL2');
    if (!l2Sel) return;
    const l1Code = String(l1Sel?.value || '').toUpperCase();
    const l1Cat = (adminCategories || []).find(c => String(c.code || '').toUpperCase() === l1Code && Number(c.depth || 1) === 1);
    const children = l1Cat
        ? (adminCategories || []).filter(c => Number(c.parent_id || 0) === Number(l1Cat.id) && Number(c.depth || 1) === 2)
        : [];
    if (!l1Cat || children.length === 0) {
        l2Sel.innerHTML = '<option value="">2차 중분류 없음</option>';
        l2Sel.disabled = true;
        l2Sel.value = '';
    } else {
        const opts = ['<option value="">(1차까지 선택)</option>'];
        children.forEach(c => {
            opts.push(`<option value="${window.mallEscapeHtml(c.code)}">${window.mallEscapeHtml(c.name)}</option>`);
        });
        l2Sel.innerHTML = opts.join('');
        l2Sel.disabled = false;
        const target = String(selectedL2Code || '').toUpperCase();
        l2Sel.value = Array.from(l2Sel.options).some(o => o.value.toUpperCase() === target) ? target : '';
    }
    populateAdminProductCatL3(selectedL3Code);
}

function setAdminProductCategoryCascade(rawCode) {
    const l1Sel = document.getElementById('apCatL1');
    if (!l1Sel) return;
    const target = String(rawCode || 'ETC').trim().toUpperCase() || 'ETC';
    const l1Cats = (adminCategories || []).filter(c => Number(c.depth || 1) === 1);
    const opts = l1Cats.map(c =>
        `<option value="${window.mallEscapeHtml(c.code)}">${window.mallEscapeHtml(c.name)} (${window.mallEscapeHtml(c.code)})</option>`
    );
    opts.push('<option value="ETC">기타 (ETC)</option>');

    const found = (adminCategories || []).find(c => String(c.code || '').toUpperCase() === target);
    const pathCodes = (found && Array.isArray(found.path_codes)) ? found.path_codes.map(x => String(x).toUpperCase()) : [];

    if (!found && target !== 'ETC') {
        opts.push(`<option value="${window.mallEscapeHtml(target)}">${window.mallEscapeHtml(target)}</option>`);
    }
    l1Sel.innerHTML = opts.join('');

    if (pathCodes.length >= 1) {
        l1Sel.value = pathCodes[0];
        populateAdminProductCatL2(pathCodes[1] || '', pathCodes[2] || '');
    } else if (target === 'ETC' || !found) {
        l1Sel.value = Array.from(l1Sel.options).some(o => o.value.toUpperCase() === target) ? target : 'ETC';
        populateAdminProductCatL2('', '');
    } else {
        l1Sel.value = l1Cats.length > 0 ? l1Cats[0].code : 'ETC';
        populateAdminProductCatL2('', '');
    }
}

function populateCategorySelects() {
    const filterSel = document.getElementById('adminProdCatFilter');
    const prevFilter = filterSel ? filterSel.value : 'ALL';
    const newParentSel = document.getElementById('catNewParent');
    const prevNewParent = newParentSel ? newParentSel.value : '';
    const hiddenModalCat = document.getElementById('apCategory')?.value || '';

    if (filterSel) {
        const opts = ['<option value="ALL">전체 카테고리</option>'];
        adminCategories.forEach(c => {
            opts.push(`<option value="${window.mallEscapeHtml(c.code)}">${window.mallEscapeHtml(c.full_path || c.name)}</option>`);
        });
        opts.push('<option value="ETC">기타</option>');
        filterSel.innerHTML = opts.join('');
        filterSel.value = Array.from(filterSel.options).some(o => o.value === prevFilter) ? prevFilter : 'ALL';
    }

    if (newParentSel) {
        const pOpts = ['<option value="">없음 (1차 대분류)</option>'];
        adminCategories.forEach(c => {
            const d = Number(c.depth || 1);
            if (d < 3) {
                pOpts.push(`<option value="${Number(c.id)}">[${d}차] ${window.mallEscapeHtml(c.full_path || c.name)}</option>`);
            }
        });
        newParentSel.innerHTML = pOpts.join('');
        newParentSel.value = Array.from(newParentSel.options).some(o => o.value === prevNewParent) ? prevNewParent : '';
        updateCategoryDepthHint();
    }

    const fallbackCode = hiddenModalCat || (adminCategories.find(c => Number(c.depth || 1) === 1)?.code) || 'ETC';
    setAdminProductCategoryCascade(fallbackCode);
}

function renderAdminProductsList() {
    const box = document.getElementById('adminProductsListContainer');
    const cntBadge = document.getElementById('adminProdTotalBadge');
    const tabCnt = document.getElementById('adminTabProductsCount');
    if (tabCnt) tabCnt.innerText = String(adminProducts.length);

    const catFilter = String(document.getElementById('adminProdCatFilter')?.value || 'ALL').toUpperCase();
    const catFilterSet = getAdminDescendantCodes(catFilter);
    const searchQ = String(document.getElementById('adminProdSearchInput')?.value || '').trim().toLowerCase();

    const filtered = adminProducts.filter(p => {
        const pCat = String(p.category || '').toUpperCase();
        if (catFilter !== 'ALL' && !catFilterSet.has(pCat)) return false;
        if (searchQ) {
            const hay = `${p.num} ${p.name || ''} ${p.specs || ''}`.toLowerCase();
            if (!hay.includes(searchQ)) return false;
        }
        return true;
    });
    if (cntBadge) cntBadge.innerText = `${filtered.length}건`;
    if (!box) return;

    if (filtered.length === 0) {
        box.innerHTML = '<div class="ax-detail-empty-box">조건에 맞는 등록 상품이 없습니다.</div>';
        return;
    }

    box.innerHTML = filtered.map(p => {
        const catCode = String(p.category || 'ETC').toUpperCase();
        const catName = adminCategoryLabels[catCode] || catCode;
        const dImgs = Array.isArray(p.detail_images) ? p.detail_images.length : 0;
        const hasDetail = Boolean((p.detail_content || '').trim()) || dImgs > 0;
        const safeProdImg = window.mallSafeImageUrl(p.image_url);
        const imgHtml = safeProdImg
            ? `<img src="${window.mallEscapeHtml(safeProdImg)}" alt="${window.mallEscapeHtml(p.name)}" style="width:54px; height:54px; border-radius:10px; object-fit:cover; border:1px solid var(--ax-border-subtle); flex-shrink:0;">`
            : `<div style="width:54px; height:54px; border-radius:10px; background:var(--ax-surface-tertiary); border:1px solid var(--ax-border-subtle); display:flex; align-items:center; justify-content:center; color:var(--ax-text-muted); flex-shrink:0;"><svg class="ax-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M6 2 3 6v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2V6l-3-4Z"/><path d="M3 6h18"/></svg></div>`;
        const supChip = p.supplier_name
            ? `<span class="ax-badge ax-badge-neutral" style="padding:1px 6px; font-size:0.6875rem;">매입: ${window.mallEscapeHtml(p.supplier_name)}</span>`
            : '';
        const isHqSourced = Boolean(p.is_hq_sourced || Number(p.source_hq_product_id || 0) > 0);
        const sourceBadge = isHqSourced
            ? '<span class="ax-badge ax-badge-indigo" style="padding:1px 6px; font-size:0.6875rem;">본사 소싱</span>'
            : (isTenantMall ? '<span class="ax-badge ax-badge-neutral" style="padding:1px 6px; font-size:0.6875rem;">자체 등록</span>' : '');
        const discontBadge = p.is_hq_discontinued
            ? '<span class="ax-badge ax-badge-danger" style="padding:1px 6px; font-size:0.6875rem;">본사 판매중지</span>'
            : '';
        const visBadge = p.is_draft
            ? '<span class="ax-badge ax-badge-warning" style="padding:1px 6px; font-size:0.6875rem;">숨김(비노출)</span>'
            : '<span class="ax-badge ax-badge-success" style="padding:1px 6px; font-size:0.6875rem;">진열 중</span>';
        const costText = isHqSourced
            ? ` · 셀러 배급가 ${Number(p.seller_supply_price || p.hq_supply_price || p.source_hq_cost_price || p.source_hq_price || 0).toLocaleString()}원`
            : `${Number(p.cost_price || 0) > 0 ? ` · 원가 ${Number(p.cost_price).toLocaleString()}원` : ''}${(!isTenantMall && Number(p.seller_supply_price || 0) > 0) ? ` · <strong style="color:var(--ax-text-primary);">셀러 배급가 ${Number(p.seller_supply_price).toLocaleString()}원</strong>` : ''}`;
        const visBtnLabel = p.is_draft ? '진열 켜기' : '숨기기';
        const visBtnNext = p.is_draft ? '1' : '0';
        const visBtnCls = p.is_draft ? 'ax-btn-primary' : 'ax-btn-secondary';
        return `
            <div class="ax-admin-prod-row">
                <div class="ax-admin-prod-main">
                    ${imgHtml}
                    <div style="flex:1; min-width:0;">
                        <div style="display:flex; align-items:center; gap:6px; margin-bottom:3px; flex-wrap:wrap;">
                            <span class="ax-code-chip" style="padding:1px 6px; font-size:0.6875rem;">#${Number(p.num)}</span>
                            ${sourceBadge}
                            ${visBadge}
                            ${discontBadge}
                            <span class="ax-badge ax-badge-neutral" style="padding:1px 6px; font-size:0.6875rem;">${window.mallEscapeHtml(catName)}</span>
                            ${supChip}
                            ${hasDetail ? `<span class="ax-badge ax-badge-indigo" style="padding:1px 6px; font-size:0.6875rem;">상세이미지 ${dImgs}장</span>` : ''}
                        </div>
                        <div style="font-size:0.93rem; font-weight:700; color:var(--ax-text-primary);">${window.mallEscapeHtml(p.name)}</div>
                        <div class="ax-num" style="font-size:0.8rem; color:var(--ax-text-secondary); margin-top:2px;">
                            판매가 ${Number(p.price || 0).toLocaleString()}원 · <strong style="color:var(--ax-accent-primary);">LIVE가 ${Number(p.live_price || p.price || 0).toLocaleString()}원</strong>${costText} · 총 재고 ${Number(p.total_stock || 0)}개
                        </div>
                    </div>
                </div>
                <div class="ax-admin-prod-actions">
                    <button type="button" data-product-id="${Number(p.id)}" data-next-vis="${visBtnNext}" onclick="toggleAdminProductVisibility(Number(this.dataset.productId), this.dataset.nextVis === '1')" class="ax-btn ${visBtnCls} ax-btn-sm">${visBtnLabel}</button>
                    <a href="${window.__mallUrl('/product/' + Number(p.num))}" target="_blank" rel="noopener noreferrer" class="ax-btn ax-btn-secondary ax-btn-sm">보기</a>
                    <button type="button" data-product-id="${Number(p.id)}" onclick="openAdminProductModal(Number(this.dataset.productId))" class="ax-btn ax-btn-charcoal ax-btn-sm">수정</button>
                    <button type="button" data-product-id="${Number(p.id)}" onclick="deleteAdminProduct(Number(this.dataset.productId))" class="ax-btn ax-btn-danger-soft ax-btn-sm">삭제</button>
                </div>
            </div>
        `;
    }).join('');
}

function renderAdminCategoriesTable() {
    const tbody = document.getElementById('adminCategoriesTbody');
    const cntBadge = document.getElementById('adminCatCountBadge');
    const tabCnt = document.getElementById('adminTabCategoriesCount');
    if (cntBadge) cntBadge.innerText = `${adminCategories.length}개 카테고리`;
    if (tabCnt) tabCnt.innerText = String(adminCategories.length);
    if (!tbody) return;

    if (adminCategories.length === 0) {
        tbody.innerHTML = '<tr><td colspan="8" style="text-align:center; color:var(--ax-text-muted); padding:24px;">등록된 카테고리가 없습니다. 위에서 새 카테고리를 추가하세요.</td></tr>';
        return;
    }

    tbody.innerHTML = adminCategories.map(c => {
        const cid = Number(c.id);
        const depth = Number(c.depth || 1);
        const curPid = c.parent_id ? Number(c.parent_id) : '';
        const subtreeH = getAdminCategorySubtreeHeight(cid);
        const indentCls = depth === 2 ? 'ax-cat-indent-l2' : (depth >= 3 ? 'ax-cat-indent-l3' : '');
        const branchHtml = depth > 1 ? '<span class="ax-cat-branch-mark">└</span>' : '';
        const depthBadgeCls = depth === 1 ? 'is-l1' : (depth === 2 ? 'is-l2' : 'is-l3');

        const parentOpts = ['<option value="">없음 (1차 대분류)</option>'];
        adminCategories.forEach(cand => {
            const candId = Number(cand.id);
            const candDepth = Number(cand.depth || 1);
            const isSelfOrDesc = Array.isArray(cand.path_ids) && cand.path_ids.map(Number).includes(cid);
            if (candId === cid || isSelfOrDesc) return;
            if (candDepth + subtreeH > 3) return;
            const selAttr = (curPid !== '' && candId === curPid) ? ' selected' : '';
            parentOpts.push(`<option value="${candId}"${selAttr}>[${candDepth}차] ${window.mallEscapeHtml(cand.full_path || cand.name)}</option>`);
        });

        const directCnt = Number(c.direct_product_count !== undefined ? c.direct_product_count : (c.product_count || 0));
        const totalCnt = Number(c.total_product_count !== undefined ? c.total_product_count : directCnt);
        const childCnt = Number(c.child_count || 0);
        const countHtml = (childCnt > 0 && totalCnt !== directCnt)
            ? `${directCnt}개 <span style="font-size:0.74rem; color:var(--ax-text-secondary); font-weight:600;">(하위포함 ${totalCnt}개)</span>`
            : `${directCnt}개`;
        const subAddBtn = depth < 3
            ? `<button type="button" data-cat-id="${cid}" onclick="prepareSubcategoryCreate(Number(this.dataset.catId))" class="ax-btn ax-btn-secondary ax-btn-sm">+ 하위</button>`
            : '';

        return `
            <tr data-cat-row-id="${cid}">
                <td>
                    <div class="ax-cat-tree-cell ${indentCls}">
                        ${branchHtml}
                        <span class="ax-cat-depth-badge ${depthBadgeCls}">${depth}차</span>
                    </div>
                </td>
                <td>
                    <select class="ax-select ax-select-compact" id="catParent_${cid}" aria-label="상위 카테고리">
                        ${parentOpts.join('')}
                    </select>
                </td>
                <td><input type="number" class="ax-input ax-input-compact ax-num" id="catOrder_${cid}" value="${Number(c.sort_order || 0)}" min="0" max="9999"></td>
                <td><span class="ax-code-chip">${window.mallEscapeHtml(c.code)}</span></td>
                <td><input type="text" class="ax-input ax-input-compact" id="catName_${cid}" value="${window.mallEscapeHtml(c.name)}" maxlength="40"></td>
                <td class="ax-num" style="font-weight:700;">${countHtml}</td>
                <td style="text-align:center;">
                    <input type="checkbox" id="catActive_${cid}" ${c.is_active ? 'checked' : ''} aria-label="스토어 노출 여부" style="accent-color:var(--ax-accent-primary); width:16px; height:16px;">
                </td>
                <td>
                    <div style="display:flex; gap:6px; flex-wrap:wrap;">
                        ${subAddBtn}
                        <button type="button" data-cat-id="${cid}" onclick="saveAdminCategoryRow(Number(this.dataset.catId))" class="ax-btn ax-btn-charcoal ax-btn-sm">저장</button>
                        <button type="button" data-cat-id="${cid}" data-cat-name="${window.mallEscapeHtml(c.name)}" data-child-count="${childCnt}" onclick="deleteAdminCategoryRow(Number(this.dataset.catId), this.dataset.catName, Number(this.dataset.childCount || 0))" class="ax-btn ax-btn-danger-soft ax-btn-sm">삭제</button>
                    </div>
                </td>
            </tr>
        `;
    }).join('');
}

function applyCategoriesPayload(cats) {
    adminCategories = Array.isArray(cats) ? cats : [];
    rebuildCategoryLabelsMap();
    populateCategorySelects();
    renderAdminCategoriesTable();
    renderAdminProductsList();
}

async function createAdminCategory(e) {
    e.preventDefault();
    const parentEl = document.getElementById('catNewParent');
    const nameEl = document.getElementById('catNewName');
    const codeEl = document.getElementById('catNewCode');
    const orderEl = document.getElementById('catNewOrder');
    const activeEl = document.getElementById('catNewActive');
    const btn = document.getElementById('btnCreateCategory');

    const name = nameEl ? nameEl.value.trim() : '';
    if (!name) {
        alert('카테고리명을 입력해 주세요.');
        return;
    }
    const rawParent = parentEl ? parentEl.value.trim() : '';
    if (btn) btn.disabled = true;
    try {
        const { ok, status, data } = await mallFetchJson('/api/admin/categories/save', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                parent_id: rawParent ? Number(rawParent) : null,
                name: name,
                code: codeEl ? codeEl.value.trim() : '',
                sort_order: orderEl ? Number(orderEl.value || 0) : 0,
                is_active: activeEl ? Boolean(activeEl.checked) : true
            })
        });
        const res = { ok, status };
        if (!res.ok || data.status !== 'ok') {
            alert(data.message || '카테고리 추가에 실패했습니다.');
            return;
        }
        if (nameEl) nameEl.value = '';
        if (codeEl) codeEl.value = '';
        applyCategoriesPayload(data.categories || []);
        showMallToast('새 카테고리가 등록되었습니다.');
    } catch (err) {
        alert('카테고리 추가 오류: ' + err.message);
    } finally {
        if (btn) btn.disabled = false;
    }
}

async function saveAdminCategoryRow(catId) {
    const name = document.getElementById(`catName_${catId}`)?.value.trim() || '';
    const rawParent = document.getElementById(`catParent_${catId}`)?.value || '';
    const sortOrder = Number(document.getElementById(`catOrder_${catId}`)?.value || 0);
    const isActive = Boolean(document.getElementById(`catActive_${catId}`)?.checked);
    if (!name) {
        alert('카테고리명을 입력해 주세요.');
        return;
    }
    try {
        const { ok, status, data } = await mallFetchJson('/api/admin/categories/save', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                id: catId,
                parent_id: rawParent ? Number(rawParent) : null,
                name,
                sort_order: sortOrder,
                is_active: isActive
            })
        });
        const res = { ok, status };
        if (!res.ok || data.status !== 'ok') {
            alert(data.message || '카테고리 저장에 실패했습니다.');
            return;
        }
        applyCategoriesPayload(data.categories || []);
        showMallToast('카테고리 정보가 저장되었습니다.');
    } catch (err) {
        alert('카테고리 저장 오류: ' + err.message);
    }
}

async function deleteAdminCategoryRow(catId, catName, childCount) {
    if (Number(childCount || 0) > 0) {
        alert(`[${catName}]에 하위 카테고리가 ${Number(childCount)}개 있어 삭제할 수 없습니다.\n하위 카테고리를 먼저 삭제하거나 다른 상위로 이동해 주세요.`);
        return;
    }
    if (!confirm(`[${catName}] 카테고리를 삭제하시겠습니까?\n이 카테고리에 속한 상품은 삭제되지 않고 [기타(ETC)]로 이동됩니다.`)) {
        return;
    }
    try {
        const { ok, status, data } = await mallFetchJson('/api/admin/categories/delete', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ id: catId })
        });
        const res = { ok, status };
        if (!res.ok || data.status !== 'ok') {
            alert(data.message || '카테고리 삭제 실패');
            return;
        }
        const delCode = String(data.deleted_code || '').toUpperCase();
        if (delCode) {
            adminProducts.forEach(p => {
                if (String(p.category || '').toUpperCase() === delCode) {
                    p.category = 'ETC';
                }
            });
        }
        applyCategoriesPayload(data.categories || []);
        showMallToast(`카테고리가 삭제되었습니다. (이동된 상품 ${Number(data.moved_products || 0)}건)`);
    } catch (err) {
        alert('카테고리 삭제 오류: ' + err.message);
    }
}

function setAdminModalUploadBusy(delta) {
    apPendingUploads = Math.max(0, apPendingUploads + delta);
    const btn = document.getElementById('btnApSaveSubmit');
    if (!btn) return;
    const isEdit = Boolean(document.getElementById('apEditId')?.value);
    if (apPendingUploads > 0) {
        btn.disabled = true;
        btn.innerText = '이미지 업로드 중...';
    } else {
        btn.disabled = false;
        btn.innerText = isEdit ? '수정 내용 저장' : '상품 등록 완료';
    }
}

function syncAdminMainImagePreview(url) {
    const img = document.getElementById('apImagePreview');
    const ph = document.getElementById('apImagePlaceholder');
    const trimmed = window.mallSafeImageUrl(url);
    if (!img || !ph) return;
    if (trimmed) {
        img.src = trimmed;
        img.classList.remove('ax-is-hidden');
        ph.classList.add('ax-is-hidden');
    } else {
        img.removeAttribute('src');
        img.classList.add('ax-is-hidden');
        ph.classList.remove('ax-is-hidden');
    }
}

async function uploadAdminSingleImage(file) {
    const fd = new FormData();
    fd.append('image', file);
    const { ok, status, data } = await mallFetchJson('/api/admin/upload/image', { method: 'POST', body: fd });
    const res = { ok, status };
    if (!res.ok || data.status !== 'ok' || !data.url) {
        throw new Error(data.message || '이미지 업로드 실패');
    }
    return data.url;
}

async function onAdminMainImageSelected(event) {
    const file = event.target.files && event.target.files[0];
    if (!file) return;
    const stEl = document.getElementById('apMainUploadStatus');
    if (stEl) stEl.innerText = '업로드 중...';
    setAdminModalUploadBusy(1);
    try {
        const url = await uploadAdminSingleImage(file);
        document.getElementById('apImageUrl').value = url;
        syncAdminMainImagePreview(url);
        if (stEl) stEl.innerText = '업로드 완료';
    } catch (err) {
        alert(err.message);
        if (stEl) stEl.innerText = '';
    } finally {
        event.target.value = '';
        setAdminModalUploadBusy(-1);
    }
}

function renderAdminDetailImagesList() {
    const listEl = document.getElementById('apDetailImagesList');
    const badgeEl = document.getElementById('apDetailImagesBadge');
    if (badgeEl) badgeEl.innerText = `이미지 ${apDetailImages.length}장`;
    if (!listEl) return;
    if (apDetailImages.length === 0) {
        listEl.innerHTML = '<div style="text-align:center; padding:12px; font-size:0.8rem; color:var(--ax-text-muted); background:#fff; border:1px dashed var(--ax-border-strong); border-radius:8px;">등록된 상세 이미지가 없습니다.</div>';
        return;
    }
    listEl.innerHTML = apDetailImages.map((u, idx) => {
        const safeDetailImg = window.mallSafeImageUrl(u);
        return `
        <div class="ax-admin-detail-row">
            ${safeDetailImg ? `<img class="ax-admin-detail-thumb" src="${window.mallEscapeHtml(safeDetailImg)}" alt="상세 이미지 ${idx + 1}">` : '<div class="ax-admin-detail-thumb"></div>'}
            <span class="ax-code-chip">${idx + 1}</span>
            <span class="ax-admin-detail-url" title="${window.mallEscapeHtml(u)}">${window.mallEscapeHtml(u)}</span>
            <button type="button" data-idx="${idx}" data-delta="-1" onclick="moveAdminDetailImg(Number(this.dataset.idx), Number(this.dataset.delta))" class="ax-btn ax-btn-secondary ax-btn-sm" ${idx === 0 ? 'disabled' : ''}>↑</button>
            <button type="button" data-idx="${idx}" data-delta="1" onclick="moveAdminDetailImg(Number(this.dataset.idx), Number(this.dataset.delta))" class="ax-btn ax-btn-secondary ax-btn-sm" ${idx === apDetailImages.length - 1 ? 'disabled' : ''}>↓</button>
            <button type="button" data-idx="${idx}" onclick="removeAdminDetailImg(Number(this.dataset.idx))" class="ax-btn ax-btn-danger-soft ax-btn-sm">✕</button>
        </div>
    `;
    }).join('');
}

function moveAdminDetailImg(idx, delta) {
    const target = idx + delta;
    if (target < 0 || target >= apDetailImages.length) return;
    const tmp = apDetailImages[idx];
    apDetailImages[idx] = apDetailImages[target];
    apDetailImages[target] = tmp;
    renderAdminDetailImagesList();
}

function removeAdminDetailImg(idx) {
    apDetailImages.splice(idx, 1);
    renderAdminDetailImagesList();
}

function addAdminDetailImgUrl() {
    const inp = document.getElementById('apDetailImgUrlInput');
    const val = inp ? inp.value.trim() : '';
    if (!val) {
        alert('추가할 상세 이미지 URL을 입력해 주세요.');
        return;
    }
    if (apDetailImages.length >= 30) {
        alert('상세 이미지는 최대 30장까지 등록할 수 있습니다.');
        return;
    }
    apDetailImages.push(val);
    inp.value = '';
    renderAdminDetailImagesList();
}

async function onAdminDetailImagesSelected(event) {
    const files = Array.from(event.target.files || []);
    if (files.length === 0) return;
    const stEl = document.getElementById('apDetailUploadStatus');
    const btn = document.getElementById('btnApAddDetailFiles');
    if (btn) btn.disabled = true;
    setAdminModalUploadBusy(1);
    try {
        let cnt = 0;
        for (let i = 0; i < files.length; i++) {
            if (apDetailImages.length >= 30) break;
            if (stEl) stEl.innerText = `업로드 중 (${i + 1}/${files.length})...`;
            const url = await uploadAdminSingleImage(files[i]);
            apDetailImages.push(url);
            cnt++;
            renderAdminDetailImagesList();
        }
        if (stEl) stEl.innerText = cnt > 0 ? `${cnt}장 업로드 완료` : '';
    } catch (err) {
        alert('상세 이미지 업로드 오류: ' + err.message);
        if (stEl) stEl.innerText = '';
    } finally {
        event.target.value = '';
        if (btn) btn.disabled = false;
        setAdminModalUploadBusy(-1);
    }
}

function addAdminOptionRow(color = '', size = '', stock = 10) {
    const tbody = document.getElementById('apOptionsTbody');
    if (!tbody) return;
    const tr = document.createElement('tr');
    tr.innerHTML = `
        <td><input type="text" class="ax-input ax-input-compact ap-opt-color" value="${window.mallEscapeHtml(color)}" placeholder="예: 블랙"></td>
        <td><input type="text" class="ax-input ax-input-compact ap-opt-size" value="${window.mallEscapeHtml(size)}" placeholder="예: FREE"></td>
        <td><input type="number" class="ax-input ax-input-compact ax-num ap-opt-stock" value="${Number(stock || 0)}" min="0"></td>
        <td style="text-align:center;"><button type="button" onclick="this.closest('tr').remove()" class="ax-btn ax-btn-danger-soft ax-btn-sm">삭제</button></td>
    `;
    tbody.appendChild(tr);
}

function generateAdminOptionMatrix() {
    const colors = (document.getElementById('apGenColors')?.value || '').split(',').map(s => s.trim()).filter(Boolean);
    const sizes = (document.getElementById('apGenSizes')?.value || '').split(',').map(s => s.trim()).filter(Boolean);
    if (colors.length === 0 || sizes.length === 0) {
        alert('색상과 사이즈를 최소 1개 이상 입력해 주세요.');
        return;
    }
    const tbody = document.getElementById('apOptionsTbody');
    if (tbody) tbody.innerHTML = '';
    colors.forEach(c => sizes.forEach(s => addAdminOptionRow(c, s, 15)));
}

function applyAdminPolicyDefaultsToForm() {
    document.getElementById('apShippingInfo').value = adminPolicyDefaults.shipping_info || '';
    document.getElementById('apExchangeInfo').value = adminPolicyDefaults.exchange_return_info || '';
    document.getElementById('apNonReturnableInfo').value = adminPolicyDefaults.non_returnable_info || '';
    document.getElementById('apAsInfo').value = adminPolicyDefaults.as_info || '';
}

function clearAdminPolicyFields() {
    document.getElementById('apShippingInfo').value = '';
    document.getElementById('apExchangeInfo').value = '';
    document.getElementById('apNonReturnableInfo').value = '';
    document.getElementById('apAsInfo').value = '';
}

async function saveAdminPolicyDefaultsNow() {
    const payload = {
        shipping_info: document.getElementById('apShippingInfo').value.trim(),
        exchange_return_info: document.getElementById('apExchangeInfo').value.trim(),
        non_returnable_info: document.getElementById('apNonReturnableInfo').value.trim(),
        as_info: document.getElementById('apAsInfo').value.trim()
    };
    try {
        const { ok, status, data } = await mallFetchJson('/api/admin/policy-defaults', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload)
        });
        const res = { ok, status };
        if (res.ok && data.status === 'ok') {
            adminPolicyDefaults = data.defaults || payload;
            showMallToast('공통 기본 안내가 저장되었습니다.');
        } else {
            alert(data.message || '기본 안내 저장 실패');
        }
    } catch (err) {
        alert('기본 안내 저장 오류: ' + err.message);
    }
}

function setAdminProductSourcingLock(isLocked) {
    const banner = document.getElementById('adminProdSourcingBanner');
    if (banner) banner.classList.toggle('ax-is-hidden', !isLocked);
    ['apName', 'apSupplierId', 'apCostPrice', 'apImageUrl', 'apSpecs', 'apDetailContent', 'apShippingInfo', 'apExchangeInfo', 'apNonReturnableInfo', 'apAsInfo'].forEach(id => {
        const el = document.getElementById(id);
        if (el) el.disabled = Boolean(isLocked);
    });
    document.querySelectorAll('#apOptionsTbody input, #apOptionsTbody button').forEach(el => {
        el.disabled = Boolean(isLocked);
    });
}

function openAdminProductModal(productId) {
    const modal = document.getElementById('adminProductModal');
    const titleEl = document.getElementById('adminProductModalTitle');
    const submitBtn = document.getElementById('btnApSaveSubmit');
    const draftBadge = document.getElementById('apDraftStatusBadge');
    populateCategorySelects();
    populateSupplierSelects();

    const tbody = document.getElementById('apOptionsTbody');
    if (tbody) tbody.innerHTML = '';
    document.getElementById('apMainUploadStatus').innerText = '';
    document.getElementById('apDetailUploadStatus').innerText = '';
    document.getElementById('apDetailImgUrlInput').value = '';
    let isLockedSourced = false;

    if (productId) {
        const prod = adminProducts.find(p => Number(p.id) === Number(productId));
        if (!prod) {
            alert('상품 정보를 찾을 수 없습니다.');
            return;
        }
        isLockedSourced = Boolean(isTenantMall && (prod.is_hq_sourced || Number(prod.source_hq_product_id || 0) > 0));
        const isDraftProd = Boolean(prod.is_draft);
        document.getElementById('apEditId').value = String(prod.id);
        if (titleEl) titleEl.innerText = isLockedSourced ? `#${prod.num}번 본사 소싱 상품 가격·진열 수정` : `#${prod.num}번 상품 수정`;
        if (draftBadge) draftBadge.classList.toggle('ax-is-hidden', !isDraftProd);
        if (submitBtn) submitBtn.innerText = isDraftProd ? '판매 등록하기' : '수정 내용 저장';
        document.getElementById('apNum').value = prod.num;
        setAdminProductCategoryCascade(prod.category || 'ETC');

        document.getElementById('apName').value = prod.name || '';
        document.getElementById('apConsumerPrice').value = prod.consumer_price || prod.price || 0;
        document.getElementById('apPrice').value = prod.price || 0;
        document.getElementById('apLivePrice').value = prod.live_price || prod.price || 0;
        const supSel = document.getElementById('apSupplierId');
        if (supSel) supSel.value = prod.supplier_id ? String(prod.supplier_id) : '';
        document.getElementById('apCostPrice').value = isLockedSourced
            ? Number(prod.seller_supply_price || prod.hq_supply_price || prod.source_hq_cost_price || prod.source_hq_price || 0)
            : (prod.cost_price !== undefined && prod.cost_price !== null ? prod.cost_price : 0);
        const sellerSupEl = document.getElementById('apSellerSupplyPrice');
        if (sellerSupEl) sellerSupEl.value = Number(prod.seller_supply_price || 0) > 0 ? Number(prod.seller_supply_price) : '';
        document.getElementById('apImageUrl').value = prod.image_url || '';
        syncAdminMainImagePreview(prod.image_url || '');
        document.getElementById('apSpecs').value = prod.specs || '';
        setAdminDetailEditorContent(prod.detail_content || '');
        apDetailImages = Array.isArray(prod.detail_images) ? prod.detail_images.slice() : [];
        renderAdminDetailImagesList();
        document.getElementById('apShippingInfo').value = prod.shipping_info || '';
        document.getElementById('apExchangeInfo').value = prod.exchange_return_info || '';
        document.getElementById('apNonReturnableInfo').value = prod.non_returnable_info || '';
        document.getElementById('apAsInfo').value = prod.as_info || '';
        const opts = Array.isArray(prod.options) && prod.options.length > 0
            ? prod.options
            : [{ color: '기본', size: 'FREE', stock: isLockedSourced ? 0 : 10 }];
        opts.forEach(o => addAdminOptionRow(o.color, o.size, o.stock));
    } else {
        document.getElementById('apEditId').value = '';
        if (titleEl) titleEl.innerText = '새 상품 등록';
        if (draftBadge) draftBadge.classList.add('ax-is-hidden');
        if (submitBtn) submitBtn.innerText = '상품 등록 완료';
        const maxNum = adminProducts.reduce((m, p) => Math.max(m, Number(p.num) || 0), 0);
        document.getElementById('apNum').value = String(maxNum + 1);
        const firstL1 = adminCategories.find(c => Number(c.depth || 1) === 1);
        setAdminProductCategoryCascade(firstL1 ? firstL1.code : 'ETC');
        document.getElementById('apName').value = '';
        document.getElementById('apConsumerPrice').value = '';
        document.getElementById('apPrice').value = '';
        document.getElementById('apLivePrice').value = '';
        const supSel = document.getElementById('apSupplierId');
        if (supSel) supSel.value = '';
        document.getElementById('apCostPrice').value = '';
        const sellerSupEl = document.getElementById('apSellerSupplyPrice');
        if (sellerSupEl) sellerSupEl.value = '';
        document.getElementById('apImageUrl').value = '';
        syncAdminMainImagePreview('');
        document.getElementById('apSpecs').value = '';
        setAdminDetailEditorContent('');
        apDetailImages = [];
        renderAdminDetailImagesList();
        applyAdminPolicyDefaultsToForm();
        generateAdminOptionMatrix();
    }
    setAdminProductSourcingLock(isLockedSourced);
    updateAdminProductMarginPreview();

    if (modal) modal.classList.add('is-open');
}

function closeAdminProductModal() {
    const modal = document.getElementById('adminProductModal');
    if (modal) modal.classList.remove('is-open');
}

async function saveAdminProduct(e, isDraft = false) {
    if (e && typeof e.preventDefault === 'function') e.preventDefault();
    syncAdminDetailEditorToTextarea();
    if (apPendingUploads > 0) {
        alert('이미지 업로드가 완료될 때까지 잠시 기다려 주세요.');
        return;
    }
    const pendingUrl = document.getElementById('apDetailImgUrlInput')?.value.trim() || '';
    if (pendingUrl && apDetailImages.length < 30 && !apDetailImages.includes(pendingUrl)) {
        apDetailImages.push(pendingUrl);
        document.getElementById('apDetailImgUrlInput').value = '';
        renderAdminDetailImagesList();
    }

    const options = [];
    document.querySelectorAll('#apOptionsTbody tr').forEach(tr => {
        const c = tr.querySelector('.ap-opt-color')?.value.trim() || '';
        const s = tr.querySelector('.ap-opt-size')?.value.trim() || '';
        const stk = Math.max(0, Number(tr.querySelector('.ap-opt-stock')?.value || 0));
        if (c && s) options.push({ color: c, size: s, stock: stk });
    });
    if (!isDraft && options.length === 0) {
        alert('최소 1개 이상의 옵션(색상/사이즈)을 입력해 주세요.');
        return;
    }

    const nameInput = document.getElementById('apName');
    const nameVal = nameInput?.value.trim() || '';
    if (!isDraft && !nameVal) {
        alert('상품명을 입력해 주세요.');
        if (nameInput) nameInput.focus();
        return;
    }

    const editId = document.getElementById('apEditId')?.value || '';
    const price = Math.max(0, Number(document.getElementById('apPrice')?.value || 0));
    const consPrice = Math.max(0, Number(document.getElementById('apConsumerPrice')?.value || 0)) || price;
    const livePrice = Math.max(0, Number(document.getElementById('apLivePrice')?.value || 0)) || price;
    const costPrice = Math.max(0, Number(document.getElementById('apCostPrice')?.value || 0));
    const sellerSupEl = document.getElementById('apSellerSupplyPrice');
    const sellerSupplyPrice = sellerSupEl ? Math.max(0, Number(sellerSupEl.value || 0)) : undefined;
    const rawSupVal = document.getElementById('apSupplierId')?.value || '';
    const supplierId = rawSupVal ? Number(rawSupVal) : null;
    const payload = {
        num: Number(document.getElementById('apNum')?.value || 0),
        category: document.getElementById('apCategory')?.value || 'ETC',
        name: nameVal,
        price: price,
        consumer_price: consPrice,
        live_price: livePrice,
        cost_price: costPrice,
        supplier_id: supplierId,
        image_url: document.getElementById('apImageUrl')?.value.trim() || '',
        specs: document.getElementById('apSpecs')?.value.trim() || '',
        detail_content: document.getElementById('apDetailContent')?.value.trim() || '',
        detail_images: apDetailImages.slice(),
        shipping_info: document.getElementById('apShippingInfo')?.value.trim() || '',
        exchange_return_info: document.getElementById('apExchangeInfo')?.value.trim() || '',
        non_returnable_info: document.getElementById('apNonReturnableInfo')?.value.trim() || '',
        as_info: document.getElementById('apAsInfo')?.value.trim() || '',
        options: options.length > 0 ? options : [{ color: '기본', size: 'FREE', stock: 0 }],
        is_draft: Boolean(isDraft)
    };
    if (editId) payload.id = Number(editId);
    if (sellerSupplyPrice !== undefined) payload.seller_supply_price = sellerSupplyPrice;

    const btn = document.getElementById('btnApSaveSubmit');
    const draftBtn = document.getElementById('btnApSaveDraft');
    const prevBtnText = btn ? btn.innerText : '';
    if (btn) btn.disabled = true;
    if (draftBtn) draftBtn.disabled = true;
    if (isDraft) {
        if (draftBtn) draftBtn.innerText = '임시저장 중...';
    } else if (btn) {
        btn.innerText = '저장 중...';
    }
    try {
        const endpoint = editId ? '/api/admin/products/update' : '/api/admin/products/add';
        const { ok, status, data } = await mallFetchJson(endpoint, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload)
        });
        const res = { ok, status };
        if (!res.ok || data.status !== 'ok') {
            alert(data.message || '상품 저장 실패');
            return;
        }
        const savedProd = data.product;
        if (savedProd) {
            const idx = adminProducts.findIndex(p => Number(p.id) === Number(savedProd.id));
            if (idx >= 0) {
                adminProducts[idx] = savedProd;
            } else {
                adminProducts.push(savedProd);
            }
            adminProducts.sort((a, b) => Number(a.num) - Number(b.num));
        }
        if (Array.isArray(data.categories)) {
            adminCategories = data.categories;
            rebuildCategoryLabelsMap();
            populateCategorySelects();
            renderAdminCategoriesTable();
        }
        renderAdminProductsList();
        if (isDraft && savedProd) {
            const editInput = document.getElementById('apEditId');
            if (editInput) editInput.value = String(savedProd.id);
            if (nameInput && savedProd.name) nameInput.value = savedProd.name;
            const draftBadge = document.getElementById('apDraftStatusBadge');
            if (draftBadge) draftBadge.classList.remove('ax-is-hidden');
            const titleEl = document.getElementById('adminProductModalTitle');
            if (titleEl) titleEl.innerText = `#${savedProd.num}번 상품 수정`;
            if (btn) btn.innerText = '판매 등록하기';
            showMallToast('상품이 임시저장되었습니다. (스토어 비노출)');
        } else {
            closeAdminProductModal();
            showMallToast(editId ? '상품 정보가 저장되었습니다.' : '새 상품이 등록되었습니다.');
        }
    } catch (err) {
        alert('상품 저장 오류: ' + err.message);
    } finally {
        if (draftBtn) {
            draftBtn.disabled = false;
            draftBtn.innerText = '임시저장';
        }
        if (btn) {
            btn.disabled = false;
            if (isDraft) {
                const hasEdit = Boolean(document.getElementById('apEditId')?.value);
                btn.innerText = hasEdit ? '판매 등록하기' : prevBtnText;
            } else {
                btn.innerText = editId ? '수정 내용 저장' : '상품 등록 완료';
            }
        }
    }
}

async function deleteAdminProduct(productId) {
    const prod = adminProducts.find(p => Number(p.id) === Number(productId));
    const label = prod ? `#${prod.num} ${prod.name}` : `상품 #${productId}`;
    if (!confirm(`[${label}] 상품을 삭제하시겠습니까?\n동일 호스트 OBS 재고 목록에서도 함께 삭제됩니다.`)) {
        return;
    }
    try {
        const { ok, status, data } = await mallFetchJson('/api/admin/products/delete', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ id: productId })
        });
        const res = { ok, status };
        if (!res.ok || data.status !== 'ok') {
            alert(data.message || '상품 삭제 실패');
            return;
        }
        adminProducts = adminProducts.filter(p => Number(p.id) !== Number(productId));
        if (Array.isArray(data.categories)) {
            adminCategories = data.categories;
            rebuildCategoryLabelsMap();
            populateCategorySelects();
            renderAdminCategoriesTable();
        }
        renderAdminProductsList();
        showMallToast('상품이 삭제되었습니다.');
    } catch (err) {
        alert('상품 삭제 오류: ' + err.message);
    }
}

async function syncProductsFromObsNow() {
    try {
        const { ok, status, data } = await mallFetchJson('/api/sync/pull-now', { method: 'POST' });
        const res = { ok, status };
        showMallToast(data.message || '동기화 완료');
        setTimeout(() => location.reload(), 600);
    } catch (e) {
        alert('동기화 실패: ' + e.message);
    }
}

function _payBadgeClass(pst) {
    if (pst === '입금완료') return 'ax-badge-success';
    if (pst === '환불완료') return 'ax-badge-live';
    return 'ax-badge-warning';
}

function _ordBadgeClass(ost) {
    if (ost === '배송완료' || ost === '교환완료') return 'ax-badge-success';
    if (ost === '주문취소' || ost === '환불완료') return 'ax-badge-live';
    if (ost === '환불요청' || ost === '교환요청') return 'ax-badge-warning';
    return 'ax-badge-indigo';
}

function _orderMatchesQuery(ord, q) {
    if (!q) return true;
    const itemList = mallGetOrderItems(ord);
    const itemText = itemList.map(it => `#${it.product_num} ${it.product_name || ''}`).join(' ');
    const hay = `${ord.order_code || ''} ${ord.buyer_name || ''} ${ord.buyer_phone || ''} ${ord.claim_reason || ''} ${itemText}`.toLowerCase();
    return hay.includes(q);
}

function _buildOrderCardHtml(ord, isClaimView) {
    const oid = Number(ord.id);
    const itemList = mallGetOrderItems(ord);
    const safeTotal = Number(ord.total_amount || 0);
    const cfgShipFee = Number((window.getMallShippingConfig ? window.getMallShippingConfig().shipping_fee : 0) || 0);
    const safeShip = ord.shipping_fee !== null && ord.shipping_fee !== undefined ? Number(ord.shipping_fee) : cfgShipFee;
    const rawSub = Number(ord.subtotal_amount || 0);
    const cDisc = Number(ord.coupon_discount || 0);
    const ptsUsed = Number(ord.points_used || 0);
    const ptsEarn = Number(ord.points_earned || 0);
    const safeSub = rawSub > 0 ? rawSub : Math.max(0, safeTotal - safeShip + cDisc + ptsUsed);
    const promoSummaryParts = [];
    if (cDisc > 0) promoSummaryParts.push(`쿠폰(${window.mallEscapeHtml(ord.coupon_code || '')}) -${cDisc.toLocaleString()}원`);
    if (ptsUsed > 0) promoSummaryParts.push(`포인트 -${ptsUsed.toLocaleString()}P`);
    if (ptsEarn > 0) promoSummaryParts.push(`적립 +${ptsEarn.toLocaleString()}P`);
    const promoLineHtml = promoSummaryParts.length > 0
        ? `<div style="font-size:0.72rem; color:var(--ax-accent-primary); font-weight:700;">${promoSummaryParts.join(' · ')}</div>`
        : '';
    const srcUp = String(ord.source_page || 'MALL').toUpperCase();
    const srcBadge = srcUp === 'CART_CHECKOUT'
        ? '<span class="ax-badge ax-badge-info">장바구니</span>'
        : (srcUp === 'LIVE' ? '<span class="ax-badge ax-badge-live">라이브</span>' : '<span class="ax-badge ax-badge-neutral">스토어</span>');
    const guestBadge = ord.is_guest
        ? '<span class="ax-badge ax-badge-warning">비회원</span>'
        : '<span class="ax-badge ax-badge-success">회원</span>';
    const payStatus = String(ord.payment_status || '입금대기');
    const ordStatus = String(ord.order_status || '결제대기');
    const stockRestoredBadge = Number(ord.stock_restored || 0) === 1
        ? '<span class="ax-badge ax-badge-info">재고 복구 완료</span>'
        : '';
    const claimTsHtml = ord.claim_updated_at
        ? `<div class="ax-num" style="font-size:0.73rem; color:var(--ax-text-secondary); margin-bottom:6px;">상태 처리 시각: <strong>${window.mallEscapeHtml(ord.claim_updated_at)}</strong></div>`
        : '';

    const itemsHtml = itemList.length > 0
        ? itemList.map(it => {
            const safeItemImg = window.mallSafeImageUrl(it.image_url);
            const imgBox = safeItemImg
                ? `<img src="${window.mallEscapeHtml(safeItemImg)}" alt="" style="width:40px; height:40px; border-radius:8px; object-fit:cover; border:1px solid var(--ax-border-subtle); flex-shrink:0;">`
                : `<div style="width:40px; height:40px; border-radius:8px; background:var(--ax-surface-tertiary); border:1px solid var(--ax-border-subtle); display:flex; align-items:center; justify-content:center; color:var(--ax-text-muted); flex-shrink:0;"><svg class="ax-icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M6 2 3 6v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2V6l-3-4Z"/><path d="M3 6h18"/></svg></div>`;
            return `
                <div class="ax-admin-item-row">
                    <div style="display:flex; align-items:center; gap:10px; min-width:0; flex:1;">
                        ${imgBox}
                        <div style="min-width:0; flex:1;">
                            <div style="font-weight:700; color:var(--ax-text-primary); font-size:0.84rem;">
                                <span style="color:var(--ax-accent-primary);" class="ax-num">#${Number(it.product_num)}</span> ${window.mallEscapeHtml(it.product_name || '')}
                            </div>
                            <div class="ax-num" style="font-size:0.78rem; color:var(--ax-text-secondary); margin-top:2px;">
                                옵션: <strong style="color:var(--ax-text-primary);">${window.mallEscapeHtml(it.color || '-')} / ${window.mallEscapeHtml(it.size || '-')}</strong> · 수량: <strong style="color:var(--ax-accent-primary);">${Number(it.quantity || 0)}개</strong>
                                <span style="color:var(--ax-text-muted); margin-left:4px;">(단가 ${Number(it.unit_price || 0).toLocaleString()}원)</span>
                            </div>
                        </div>
                    </div>
                    <strong class="ax-num" style="font-size:0.86rem; color:var(--ax-text-primary); white-space:nowrap;">${Number(it.line_total || 0).toLocaleString()}원</strong>
                </div>`;
        }).join('')
        : '<div style="font-size:0.8rem; color:var(--ax-text-muted); padding:4px 0;">등록된 상세 품목 정보가 없습니다.</div>';

    const payOptions = ALL_PAYMENT_STATUS_OPTIONS.map(pst =>
        `<option value="${window.mallEscapeHtml(pst)}"${payStatus === pst ? ' selected' : ''}>${window.mallEscapeHtml(pst)}</option>`
    ).join('');
    const ordOptions = ALL_ORDER_STATUS_OPTIONS.map(ost =>
        `<option value="${window.mallEscapeHtml(ost)}"${ordStatus === ost ? ' selected' : ''}>${window.mallEscapeHtml(ost)}</option>`
    ).join('');

    const claimReasonSummaryHtml = ord.claim_reason
        ? `<div class="ax-claim-reason-summary"><strong>사유/메모:</strong> ${window.mallEscapeHtml(ord.claim_reason)}</div>`
        : '';
    const claimMemoHtml = isClaimView
        ? `
            ${claimReasonSummaryHtml}
            <div class="ax-claim-memo-row">
                <label class="ax-label" for="claimReasonInput_${oid}" style="margin:0; white-space:nowrap;">사유/메모</label>
                <input type="text" id="claimReasonInput_${oid}" class="ax-input ax-input-compact ax-claim-memo-input" value="${window.mallEscapeHtml(ord.claim_reason || '')}" placeholder="환불·교환 사유 또는 관리자 처리 메모 입력...">
                <button type="button" data-order-id="${oid}" onclick="saveOrderClaimReason(Number(this.dataset.orderId))" class="ax-btn ax-btn-secondary ax-btn-sm">메모 저장</button>
            </div>`
        : claimReasonSummaryHtml;

    let quickBtnsHtml = '';
    if (isClaimView) {
        if (ordStatus === '환불요청') {
            quickBtnsHtml += `<button type="button" data-order-id="${oid}" onclick="updateOrderWorkflow(Number(this.dataset.orderId), { order_status: '환불완료' })" class="ax-btn ax-btn-primary ax-btn-sm">환불 완료 처리</button>`;
        } else if (ordStatus === '교환요청') {
            quickBtnsHtml += `<button type="button" data-order-id="${oid}" onclick="updateOrderWorkflow(Number(this.dataset.orderId), { order_status: '교환완료' })" class="ax-btn ax-btn-primary ax-btn-sm">교환 완료 처리</button>`;
        }
        quickBtnsHtml += `<button type="button" data-order-id="${oid}" onclick="updateOrderWorkflow(Number(this.dataset.orderId), { order_status: '상품준비중' })" class="ax-btn ax-btn-charcoal ax-btn-sm">일반 주문 복구</button>`;
    } else {
        quickBtnsHtml = `
            <button type="button" data-order-id="${oid}" onclick="updateOrderWorkflow(Number(this.dataset.orderId), { order_status: '환불요청' })" class="ax-btn ax-btn-secondary ax-btn-sm">환불 접수</button>
            <button type="button" data-order-id="${oid}" onclick="updateOrderWorkflow(Number(this.dataset.orderId), { order_status: '교환요청' })" class="ax-btn ax-btn-secondary ax-btn-sm">교환 접수</button>
        `;
    }

    const curCarrierCode = String(ord.carrier_code || '');
    const curCarrierName = String(ord.carrier_name || '').trim();
    const curTrackingNo = String(ord.tracking_number || '');
    const curTrackingUrl = String(ord.tracking_url || '');
    const safeTrackUrl = curTrackingUrl.startsWith('https://') ? curTrackingUrl : '';
    const defaultMarkShipped = (ordStatus === '결제대기' || ordStatus === '상품준비중');
    const carrierOptionsHtml = ['<option value="">택배사 선택...</option>'].concat(
        (adminCarriers || []).map(c =>
            `<option value="${window.mallEscapeHtml(c.code)}"${curCarrierCode === c.code ? ' selected' : ''}>${window.mallEscapeHtml(c.name)}</option>`
        )
    ).join('');
    const trackingChipHtml = curTrackingNo
        ? `<span class="ax-admin-tracking-chip">${curCarrierName ? `<span class="ax-badge ax-badge-indigo">${window.mallEscapeHtml(curCarrierName)}</span>` : ''}<span class="ax-code-chip">${window.mallEscapeHtml(curTrackingNo)}</span></span>`
        : '';
    const trackingLinkHtml = safeTrackUrl
        ? `<a href="${window.mallEscapeHtml(safeTrackUrl)}" target="_blank" rel="noopener noreferrer" class="ax-btn ax-btn-secondary ax-btn-sm">추적 링크</a>`
        : '';
    const shippedInfoHtml = ord.shipped_at
        ? `<span class="ax-num" style="font-size:0.75rem; color:var(--ax-text-secondary);">출고: ${window.mallEscapeHtml(ord.shipped_at)}</span>`
        : '';
    const trackingSectionHtml = (!isClaimView && ordStatus !== '주문취소')
        ? `
            <div class="ax-admin-tracking-row">
                <select id="orderCarrier_${oid}" class="ax-select ax-select-compact ax-admin-tracking-select" aria-label="택배사 선택">
                    ${carrierOptionsHtml}
                </select>
                <input type="text" id="orderTracking_${oid}" class="ax-input ax-input-compact ax-num ax-admin-tracking-input" value="${window.mallEscapeHtml(curTrackingNo)}" placeholder="운송장 번호 입력 (- 포함 영숫자)">
                <label class="ax-admin-tracking-check">
                    <input type="checkbox" id="orderMarkShipped_${oid}" ${defaultMarkShipped ? 'checked' : ''}>
                    <span>배송중 전환</span>
                </label>
                <button type="button" data-order-id="${oid}" onclick="saveAdminOrderTracking(Number(this.dataset.orderId))" class="ax-btn ax-btn-primary ax-btn-sm">송장 저장</button>
                ${trackingChipHtml}
                ${trackingLinkHtml}
                ${shippedInfoHtml}
            </div>`
        : '';

    return `
        <div class="ax-admin-order-card" data-order-card-id="${oid}">
            <div style="display:flex; justify-content:space-between; align-items:flex-start; gap:8px; flex-wrap:wrap; margin-bottom:8px;">
                <div style="display:flex; align-items:center; gap:6px; flex-wrap:wrap;">
                    <span class="ax-code-chip">${window.mallEscapeHtml(ord.order_code || '')}</span>
                    <span class="ax-num" style="font-weight:700; color:var(--ax-text-primary);">(${window.mallEscapeHtml(ord.buyer_name || '')} / ${window.mallEscapeHtml(ord.buyer_phone || '')})</span>
                    ${srcBadge}
                    ${guestBadge}
                    <span class="ax-badge ${_payBadgeClass(payStatus)}">${window.mallEscapeHtml(payStatus)}</span>
                    <span class="ax-badge ${_ordBadgeClass(ordStatus)}">${window.mallEscapeHtml(ordStatus)}</span>
                    ${stockRestoredBadge}
                </div>
                <div style="text-align:right; margin-left:auto;" class="ax-num">
                    <strong style="font-size:0.98rem; color:var(--ax-accent-primary);">${safeTotal.toLocaleString()}원</strong>
                    <div style="font-size:0.72rem; color:var(--ax-text-secondary);">상품 ${safeSub.toLocaleString()}원 + 택배 ${safeShip.toLocaleString()}원</div>
                    ${promoLineHtml}
                </div>
            </div>

            <div style="color:var(--ax-text-secondary); margin-bottom:8px; font-size:0.81rem;">
                <strong style="color:var(--ax-text-primary);">배송지:</strong> ${ord.zipcode ? `<span class="ax-code-chip">[${window.mallEscapeHtml(ord.zipcode)}]</span> ` : ''}${window.mallEscapeHtml(ord.address || '')} ${window.mallEscapeHtml(ord.address_detail || '')}
                ${ord.delivery_memo ? `<div style="margin-top:3px; color:var(--ax-accent-primary); font-weight:600;">배송메모: ${window.mallEscapeHtml(ord.delivery_memo)}</div>` : ''}
            </div>
            ${claimTsHtml}

            <div class="ax-surface-muted" style="padding:10px 12px; margin-bottom:10px;">
                <div class="ax-num" style="font-size:0.75rem; font-weight:700; color:var(--ax-text-secondary); margin-bottom:6px;">
                    구매 상품 내역 (${itemList.length}건)
                </div>
                ${itemsHtml}
            </div>

            ${trackingSectionHtml}
            ${claimMemoHtml}

            <div style="display:flex; justify-content:space-between; gap:8px; align-items:center; flex-wrap:wrap;">
                <div style="display:flex; gap:6px; align-items:center; flex-wrap:wrap;">
                    <select data-order-id="${oid}" onchange="updateOrderWorkflow(Number(this.dataset.orderId), { payment_status: this.value })" class="ax-select ax-select-compact" style="width:auto; font-weight:700;" aria-label="입금 상태">
                        ${payOptions}
                    </select>
                    <select data-order-id="${oid}" onchange="updateOrderWorkflow(Number(this.dataset.orderId), { order_status: this.value })" class="ax-select ax-select-compact" style="width:auto; font-weight:700;" aria-label="주문 배송 상태">
                        ${ordOptions}
                    </select>
                    ${quickBtnsHtml}
                </div>
                <span class="ax-num" style="font-size:0.75rem; color:var(--ax-text-muted);">${window.mallEscapeHtml(ord.created_at || '')}</span>
            </div>
        </div>`;
}

function renderAdminOrdersPanel() {
    const orderPanelPool = adminOrders.filter(o => !ORDER_CLAIM_STATUSES.includes(String(o.order_status || '')));
    const activeList = orderPanelPool.filter(o => String(o.order_status || '') !== '주문취소');

    const tabOrdersCntEl = document.getElementById('adminTabOrdersCount');
    if (tabOrdersCntEl) tabOrdersCntEl.innerText = String(orderPanelPool.length);

    const subCntMap = {
        ACTIVE: activeList.length,
        '결제대기': orderPanelPool.filter(o => o.order_status === '결제대기').length,
        '상품준비중': orderPanelPool.filter(o => o.order_status === '상품준비중').length,
        '배송중': orderPanelPool.filter(o => o.order_status === '배송중').length,
        '배송완료': orderPanelPool.filter(o => o.order_status === '배송완료').length,
        '주문취소': orderPanelPool.filter(o => o.order_status === '주문취소').length,
    };
    Object.keys(subCntMap).forEach(k => {
        const el = document.getElementById(`orderSubCnt_${k}`);
        if (el) el.innerText = String(subCntMap[k]);
    });

    const searchQ = String(document.getElementById('adminOrderSearchInput')?.value || '').trim().toLowerCase();
    const filtered = orderPanelPool.filter(o => {
        const st = String(o.order_status || '결제대기');
        if (activeOrderSubtab === 'ACTIVE') {
            if (!ORDER_ACTIVE_STATUSES.includes(st) && st === '주문취소') return false;
            if (st === '주문취소') return false;
        } else if (st !== activeOrderSubtab) {
            return false;
        }
        return _orderMatchesQuery(o, searchQ);
    });

    const visBadge = document.getElementById('adminOrdersVisibleBadge');
    if (visBadge) visBadge.innerText = `${filtered.length}건`;

    const listBox = document.getElementById('adminOrdersList');
    if (!listBox) return;
    if (filtered.length === 0) {
        listBox.innerHTML = `<div class="ax-detail-empty-box">${activeOrderSubtab === '주문취소' ? '주문취소 처리된 내역이 없습니다.' : '해당 상태의 쇼핑몰 주문 내역이 없습니다.'}</div>`;
        return;
    }
    listBox.innerHTML = filtered.map(ord => _buildOrderCardHtml(ord, false)).join('');
}

function renderAdminClaimsPanel() {
    const claimsPool = adminOrders.filter(o => ORDER_CLAIM_STATUSES.includes(String(o.order_status || '')));
    const tabClaimsCntEl = document.getElementById('adminTabClaimsCount');
    if (tabClaimsCntEl) tabClaimsCntEl.innerText = String(claimsPool.length);

    const subCntMap = {
        ALL: claimsPool.length,
        '환불요청': claimsPool.filter(o => o.order_status === '환불요청').length,
        '환불완료': claimsPool.filter(o => o.order_status === '환불완료').length,
        '교환요청': claimsPool.filter(o => o.order_status === '교환요청').length,
        '교환완료': claimsPool.filter(o => o.order_status === '교환완료').length,
    };
    Object.keys(subCntMap).forEach(k => {
        const el = document.getElementById(`claimSubCnt_${k}`);
        if (el) el.innerText = String(subCntMap[k]);
    });

    const searchQ = String(document.getElementById('adminClaimSearchInput')?.value || '').trim().toLowerCase();
    const filtered = claimsPool.filter(o => {
        if (activeClaimSubtab !== 'ALL' && String(o.order_status || '') !== activeClaimSubtab) return false;
        return _orderMatchesQuery(o, searchQ);
    });

    const visBadge = document.getElementById('adminClaimsVisibleBadge');
    if (visBadge) visBadge.innerText = `${filtered.length}건`;

    const listBox = document.getElementById('adminClaimsList');
    if (!listBox) return;
    if (filtered.length === 0) {
        listBox.innerHTML = '<div class="ax-detail-empty-box">접수된 환불 또는 교환 내역이 없습니다.</div>';
        return;
    }
    listBox.innerHTML = filtered.map(ord => _buildOrderCardHtml(ord, true)).join('');
}

async function updateOrderWorkflow(orderId, patch) {
    const payload = Object.assign({ order_id: orderId }, patch || {});
    if (payload.claim_reason === undefined) {
        const reasonInp = document.getElementById(`claimReasonInput_${orderId}`);
        if (reasonInp) payload.claim_reason = reasonInp.value;
    }
    try {
        const { ok, status, data } = await mallFetchJson('/api/admin/order-status', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload)
        });
        const res = { ok, status };
        if (!res.ok || data.status !== 'ok' || !data.order) {
            alert((data && data.message) || '주문 상태 변경에 실패했습니다.');
            return;
        }
        const updatedOrder = data.order;
        const idx = adminOrders.findIndex(o => Number(o.id) === Number(updatedOrder.id));
        if (idx >= 0) {
            adminOrders[idx] = updatedOrder;
        } else {
            adminOrders.unshift(updatedOrder);
        }
        const nextStatus = String(updatedOrder.order_status || '');
        const restoredMsg = data.stock_restored_now ? ' (품목 재고 자동 복구 완료)' : '';

        if (ORDER_CLAIM_STATUSES.includes(nextStatus)) {
            renderAdminOrdersPanel();
            renderAdminClaimsPanel();
            switchAdminTab('claims');
            switchClaimSubtab(nextStatus);
            showMallToast(`[${nextStatus}] 상태가 환불/교환 관리 메뉴로 이동되었습니다.${restoredMsg}`);
        } else {
            renderAdminClaimsPanel();
            renderAdminOrdersPanel();
            if (nextStatus === '주문취소') {
                showMallToast(`주문이 취소되어 [주문취소] 탭으로 이동했습니다.${restoredMsg}`);
            } else {
                const claimsPanel = document.getElementById('adminPanelClaims');
                if (claimsPanel && !claimsPanel.classList.contains('ax-is-hidden')) {
                    switchAdminTab('orders');
                    switchOrderSubtab('ACTIVE');
                    showMallToast(`일반 주문 [${nextStatus}] 상태로 복구되었습니다.`);
                } else {
                    showMallToast(`주문 상태가 [${nextStatus}]로 반영되었습니다.`);
                }
            }
        }
    } catch (e) {
        alert('주문 상태 변경 오류: ' + e.message);
    }
}

async function saveOrderClaimReason(orderId) {
    const reasonInp = document.getElementById(`claimReasonInput_${orderId}`);
    const reasonText = reasonInp ? reasonInp.value : '';
    try {
        const { ok, status, data } = await mallFetchJson('/api/admin/order-status', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ order_id: orderId, claim_reason: reasonText })
        });
        const res = { ok, status };
        if (!res.ok || data.status !== 'ok' || !data.order) {
            alert((data && data.message) || '메모 저장에 실패했습니다.');
            return;
        }
        const idx = adminOrders.findIndex(o => Number(o.id) === Number(data.order.id));
        if (idx >= 0) adminOrders[idx] = data.order;
        renderAdminClaimsPanel();
        renderAdminOrdersPanel();
        showMallToast('환불·교환 사유 및 메모가 저장되었습니다.');
    } catch (e) {
        alert('메모 저장 오류: ' + e.message);
    }
}

async function updateOrderStatus(orderId, orderStatus) {
    return updateOrderWorkflow(orderId, { order_status: orderStatus });
}

async function updateOrderPaymentStatus(orderId, paymentStatus) {
    return updateOrderWorkflow(orderId, { payment_status: paymentStatus });
}

async function applyAdminDiscountNow() {
    const pct = Number(document.getElementById('adminDiscountPctInput')?.value ?? 30);
    try {
        const { ok, status, data } = await mallFetchJson('/api/admin/apply-discount', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ discount_pct: pct })
        });
        const res = { ok, status };
        if (data.status === 'ok') {
            const inp = document.getElementById('adminDiscountPctInput');
            if (inp) inp.value = String(data.discount_pct);
            const badge = document.getElementById('adminAppliedDiscountBadge');
            if (badge) {
                badge.textContent = `적용중 ${data.discount_pct}%`;
                badge.hidden = false;
            }
            showMallToast(`${data.discount_pct}% 할인율이 ${data.updated}개 상품에 적용되었습니다.`);
            setTimeout(() => location.reload(), 600);
        } else {
            alert(data.message || '할인율 적용 실패');
        }
    } catch (e) {
        alert('할인율 적용 오류: ' + e.message);
    }
}

async function saveAdminStoreInfo(e) {
    e.preventDefault();
    const btn = document.getElementById('btnSaveAdminStoreInfo');
    const rawFee = document.getElementById('asShippingFee')?.value;
    const rawThreshold = document.getElementById('asFreeShippingThreshold')?.value;
    const rawEarnRate = document.getElementById('asPointEarnRate')?.value;
    const rawUnpaidHrs = document.getElementById('asUnpaidCancelHours')?.value;
    const shippingFee = Number(rawFee);
    const freeThreshold = Number(rawThreshold);
    const pointEarnRate = Number(rawEarnRate);
    const unpaidCancelHours = Number(rawUnpaidHrs);
    if (!Number.isFinite(shippingFee) || !Number.isInteger(shippingFee) || shippingFee < 0 || shippingFee > 1000000) {
        alert('기본 배송비는 0 이상의 정수로 입력해 주세요.');
        document.getElementById('asShippingFee')?.focus();
        return;
    }
    if (!Number.isFinite(freeThreshold) || !Number.isInteger(freeThreshold) || freeThreshold < 0 || freeThreshold > 100000000) {
        alert('무료배송 기준 금액은 0 이상의 정수로 입력해 주세요.');
        document.getElementById('asFreeShippingThreshold')?.focus();
        return;
    }
    if (!Number.isFinite(pointEarnRate) || pointEarnRate < 0 || pointEarnRate > 100) {
        alert('구매 적립률은 0~100 사이의 숫자로 입력해 주세요.');
        document.getElementById('asPointEarnRate')?.focus();
        return;
    }
    if (!Number.isFinite(unpaidCancelHours) || !Number.isInteger(unpaidCancelHours) || unpaidCancelHours < 0 || unpaidCancelHours > 8760) {
        alert('미입금 자동취소 시간은 0~8760 사이의 정수로 입력해 주세요.');
        document.getElementById('asUnpaidCancelHours')?.focus();
        return;
    }
    const payload = {
        brand_name: document.getElementById('asBrandName')?.value.trim() || '',
        company_name: document.getElementById('asCompanyName')?.value.trim() || '',
        ceo_name: document.getElementById('asCeoName')?.value.trim() || '',
        biz_reg_no: document.getElementById('asBizRegNo')?.value.trim() || '',
        telecom_reg_no: document.getElementById('asTelecomRegNo')?.value.trim() || '',
        biz_address: document.getElementById('asBizAddress')?.value.trim() || '',
        privacy_officer: document.getElementById('asPrivacyOfficer')?.value.trim() || '',
        contact_email: document.getElementById('asContactEmail')?.value.trim() || '',
        hosting_provider: document.getElementById('asHostingProvider')?.value.trim() || '',
        cs_phone: document.getElementById('asCsPhone')?.value.trim() || '',
        cs_hours: document.getElementById('asCsHours')?.value.trim() || '',
        bank_name: document.getElementById('asBankName')?.value.trim() || '',
        bank_account: document.getElementById('asBankAccount')?.value.trim() || '',
        bank_holder: document.getElementById('asBankHolder')?.value.trim() || '',
        effective_date: document.getElementById('asEffectiveDate')?.value.trim() || '',
        escrow_notice: document.getElementById('asEscrowNotice')?.value.trim() || '',
        shipping_fee: shippingFee,
        free_shipping_threshold: freeThreshold,
        point_earn_rate: pointEarnRate,
        unpaid_cancel_hours: unpaidCancelHours
    };
    if (btn) btn.disabled = true;
    try {
        const { ok, status, data } = await mallFetchJson('/api/admin/store-info', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload)
        });
        const res = { ok, status };
        if (res.ok && data.status === 'ok') {
            if (data.store_info) {
                const feeInput = document.getElementById('asShippingFee');
                const thInput = document.getElementById('asFreeShippingThreshold');
                const erInput = document.getElementById('asPointEarnRate');
                const uhInput = document.getElementById('asUnpaidCancelHours');
                if (feeInput && data.store_info.shipping_fee !== undefined) feeInput.value = String(data.store_info.shipping_fee);
                if (thInput && data.store_info.free_shipping_threshold !== undefined) thInput.value = String(data.store_info.free_shipping_threshold);
                if (erInput && data.store_info.point_earn_rate !== undefined) erInput.value = String(data.store_info.point_earn_rate);
                if (uhInput && data.store_info.unpaid_cancel_hours !== undefined) uhInput.value = String(data.store_info.unpaid_cancel_hours);
                window.updateMallStoreConfig?.(data.store_info);
            }
            const hint = document.getElementById('adminStoreSaveHint');
            if (hint) {
                hint.textContent = `저장 완료 (${new Date().toLocaleTimeString('ko-KR')}) — 푸터, 배송비 계산 및 약관 페이지에 반영되었습니다.`;
            }
            showMallToast('스토어 · 배송비 설정이 저장되었습니다.');
        } else {
            alert((data && data.message) || '스토어 정보 저장 실패');
        }
    } catch (err) {
        alert('스토어 정보 저장 오류: ' + err.message);
    } finally {
        if (btn) btn.disabled = false;
    }
}

function syncAdminBannerImagePreview() {
    const url = window.mallSafeImageUrl(document.getElementById('abImageUrl')?.value.trim() || '');
    const wrap = document.getElementById('abImagePreviewWrap');
    const img = document.getElementById('abImagePreviewImg');
    if (!wrap || !img) return;
    if (url) {
        img.src = url;
        wrap.classList.remove('ax-is-hidden');
    } else {
        img.src = '';
        wrap.classList.add('ax-is-hidden');
    }
}

function clearAdminBannerImage() {
    const fileEl = document.getElementById('abImageFile');
    const urlEl = document.getElementById('abImageUrl');
    if (fileEl) fileEl.value = '';
    if (urlEl) urlEl.value = '';
    syncAdminBannerImagePreview();
}

async function uploadAdminBannerImage(inputEl) {
    const file = inputEl && inputEl.files && inputEl.files[0];
    if (!file) return;
    const fd = new FormData();
    fd.append('image', file);
    try {
        const { ok, status, data } = await mallFetchJson('/api/admin/upload/image', { method: 'POST', body: fd });
        const res = { ok, status };
        if (res.ok && data.status === 'ok' && data.url) {
            const urlEl = document.getElementById('abImageUrl');
            if (urlEl) urlEl.value = data.url;
            syncAdminBannerImagePreview();
            showMallToast('배너 이미지가 업로드되었습니다.');
        } else {
            alert((data && data.message) || '배너 이미지 업로드 실패');
        }
    } catch (err) {
        alert('배너 이미지 업로드 오류: ' + err.message);
    } finally {
        if (inputEl) inputEl.value = '';
    }
}

function resetAdminBannerForm() {
    document.getElementById('abEditId').value = '';
    document.getElementById('abEyebrow').value = '';
    document.getElementById('abTitle').value = '';
    document.getElementById('abSubtitle').value = '';
    document.getElementById('abCtaLabel').value = '';
    document.getElementById('abLinkUrl').value = '';
    document.getElementById('abTheme').value = 'indigo';
    document.getElementById('abSortOrder').value = '10';
    document.getElementById('abStartAt').value = '';
    document.getElementById('abEndAt').value = '';
    document.getElementById('abIsActive').checked = true;
    clearAdminBannerImage();
    const modeTitle = document.getElementById('adminBannerFormModeTitle');
    const saveBtn = document.getElementById('btnSaveAdminBanner');
    if (modeTitle) modeTitle.textContent = '신규 히어로 배너 등록';
    if (saveBtn) saveBtn.textContent = '배너 저장하기';
}

function editAdminBanner(bannerId) {
    const b = (adminBanners || []).find(item => Number(item.id) === Number(bannerId));
    if (!b) return;
    document.getElementById('abEditId').value = String(b.id);
    document.getElementById('abEyebrow').value = b.eyebrow || '';
    document.getElementById('abTitle').value = b.title || '';
    document.getElementById('abSubtitle').value = b.subtitle || '';
    document.getElementById('abCtaLabel').value = b.cta_label || '';
    document.getElementById('abLinkUrl').value = b.link_url || '';
    document.getElementById('abTheme').value = b.theme || 'indigo';
    document.getElementById('abSortOrder').value = String(b.sort_order ?? 10);
    document.getElementById('abStartAt').value = b.start_at || '';
    document.getElementById('abEndAt').value = b.end_at || '';
    document.getElementById('abIsActive').checked = Boolean(Number(b.is_active));
    document.getElementById('abImageUrl').value = b.image_url || '';
    syncAdminBannerImagePreview();
    const modeTitle = document.getElementById('adminBannerFormModeTitle');
    const saveBtn = document.getElementById('btnSaveAdminBanner');
    if (modeTitle) modeTitle.textContent = `배너 #${b.id} 수정 중`;
    if (saveBtn) saveBtn.textContent = '수정 내용 저장';
    document.getElementById('adminBannerForm')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
}

function _bannerStatusBadge(status) {
    if (status === 'ACTIVE') return '<span class="ax-badge ax-badge-success">노출중</span>';
    if (status === 'SCHEDULED') return '<span class="ax-badge ax-badge-indigo">예약중</span>';
    if (status === 'EXPIRED') return '<span class="ax-badge ax-badge-neutral">기간만료</span>';
    return '<span class="ax-badge ax-badge-danger">비활성</span>';
}

function renderAdminBannersList() {
    const listEl = document.getElementById('adminBannersList');
    const cntEl = document.getElementById('adminTabBannersCount');
    const sumEl = document.getElementById('adminBannersSummaryText');
    const rows = Array.isArray(adminBanners) ? adminBanners : [];
    if (cntEl) cntEl.textContent = String(rows.length);
    const activeCount = rows.filter(r => r.schedule_status === 'ACTIVE').length;
    if (sumEl) sumEl.textContent = `전체 ${rows.length}건 · 현재 메인 노출 ${activeCount}건`;
    if (!listEl) return;

    if (rows.length === 0) {
        listEl.innerHTML = '<div style="padding:28px; text-align:center; color:var(--ax-text-secondary); background:var(--ax-surface-secondary); border:1px dashed var(--ax-border-strong); border-radius:12px;">등록된 히어로 배너가 없습니다. 위 양식에서 첫 이벤트 배너를 등록해 보세요.</div>';
        return;
    }

    const esc = window.mallEscapeHtml;
    listEl.innerHTML = rows.map(b => {
        const period = (b.start_at || b.end_at)
            ? `${b.start_at || '즉시'} ~ ${b.end_at || '상시'}`
            : '상시 노출';
        const safeBannerImg = window.mallSafeImageUrl(b.image_url);
        const safeTheme = /^[a-z0-9_-]+$/i.test(String(b.theme || '')) ? String(b.theme) : 'indigo';
        const thumb = safeBannerImg
            ? `<img src="${esc(safeBannerImg)}" alt="${esc(b.title || '배너')}" class="ax-banner-thumb">`
            : `<div class="ax-banner-thumb-placeholder ax-hero-theme-${esc(safeTheme)}">${esc(safeTheme.toUpperCase())}</div>`;
        const nextActive = Number(b.is_active) ? '0' : '1';
        const toggleLabel = Number(b.is_active) ? '비활성화' : '활성화';
        return `
        <div class="ax-admin-prod-row">
            <div style="display:flex; align-items:center; gap:12px; min-width:0; flex:1;">
                ${thumb}
                <div style="min-width:0; flex:1;">
                    <div style="display:flex; align-items:center; gap:6px; flex-wrap:wrap; margin-bottom:4px;">
                        ${_bannerStatusBadge(b.schedule_status)}
                        <span class="ax-code-chip">순서 ${Number(b.sort_order ?? 10)}</span>
                        ${b.eyebrow ? `<span class="ax-badge ax-badge-neutral">${esc(b.eyebrow)}</span>` : ''}
                    </div>
                    <div style="font-weight:800; color:var(--ax-text-primary); font-size:0.94rem;">${esc(b.title || '(이미지 전용 배너)')}</div>
                    ${b.subtitle ? `<div style="font-size:0.8rem; color:var(--ax-text-secondary); margin-top:2px;">${esc(b.subtitle)}</div>` : ''}
                    <div style="font-size:0.76rem; color:var(--ax-text-muted); margin-top:4px;" class="ax-num">
                        노출기간: ${esc(period)} · 링크: ${esc(b.link_url || '없음')}
                    </div>
                </div>
            </div>
            <div class="ax-admin-prod-actions">
                <button type="button" data-banner-id="${Number(b.id)}" data-next-active="${nextActive}" onclick="toggleAdminBannerActive(Number(this.dataset.bannerId), this.dataset.nextActive === '1')" class="ax-btn ax-btn-secondary ax-btn-sm">${toggleLabel}</button>
                <button type="button" data-banner-id="${Number(b.id)}" onclick="editAdminBanner(Number(this.dataset.bannerId))" class="ax-btn ax-btn-charcoal ax-btn-sm">수정</button>
                <button type="button" data-banner-id="${Number(b.id)}" onclick="deleteAdminBanner(Number(this.dataset.bannerId))" class="ax-btn ax-btn-danger-soft ax-btn-sm">삭제</button>
            </div>
        </div>`;
    }).join('');
}

async function saveAdminBanner(e) {
    e.preventDefault();
    const btn = document.getElementById('btnSaveAdminBanner');
    const payload = {
        id: Number(document.getElementById('abEditId')?.value || 0) || 0,
        eyebrow: document.getElementById('abEyebrow')?.value.trim() || '',
        title: document.getElementById('abTitle')?.value.trim() || '',
        subtitle: document.getElementById('abSubtitle')?.value.trim() || '',
        cta_label: document.getElementById('abCtaLabel')?.value.trim() || '',
        link_url: document.getElementById('abLinkUrl')?.value.trim() || '',
        theme: document.getElementById('abTheme')?.value || 'indigo',
        sort_order: Number(document.getElementById('abSortOrder')?.value || 10),
        start_at: document.getElementById('abStartAt')?.value || '',
        end_at: document.getElementById('abEndAt')?.value || '',
        is_active: Boolean(document.getElementById('abIsActive')?.checked),
        image_url: document.getElementById('abImageUrl')?.value.trim() || ''
    };
    if (btn) btn.disabled = true;
    try {
        const { ok, status, data } = await mallFetchJson('/api/admin/banners/save', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload)
        });
        const res = { ok, status };
        if (res.ok && data.status === 'ok') {
            adminBanners = data.banners || adminBanners;
            renderAdminBannersList();
            resetAdminBannerForm();
            showMallToast('히어로 배너가 저장되었습니다.');
        } else {
            alert((data && data.message) || '배너 저장 실패');
        }
    } catch (err) {
        alert('배너 저장 오류: ' + err.message);
    } finally {
        if (btn) btn.disabled = false;
    }
}

async function toggleAdminBannerActive(bannerId, isActive) {
    try {
        const { ok, status, data } = await mallFetchJson('/api/admin/banners/toggle', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ id: bannerId, is_active: Boolean(isActive) })
        });
        const res = { ok, status };
        if (res.ok && data.status === 'ok') {
            adminBanners = data.banners || [];
            renderAdminBannersList();
            showMallToast(isActive ? '배너가 활성화되었습니다.' : '배너가 비활성화되었습니다.');
        } else {
            alert((data && data.message) || '배너 상태 변경 실패');
        }
    } catch (err) {
        alert('배너 상태 변경 오류: ' + err.message);
    }
}

async function deleteAdminBanner(bannerId) {
    if (!confirm('선택한 히어로 배너를 삭제하시겠습니까?')) return;
    try {
        const { ok, status, data } = await mallFetchJson('/api/admin/banners/delete', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ id: bannerId })
        });
        const res = { ok, status };
        if (res.ok && data.status === 'ok') {
            adminBanners = data.banners || [];
            renderAdminBannersList();
            if (Number(document.getElementById('abEditId')?.value || 0) === Number(bannerId)) {
                resetAdminBannerForm();
            }
            showMallToast('배너가 삭제되었습니다.');
        } else {
            alert((data && data.message) || '배너 삭제 실패');
        }
    } catch (err) {
        alert('배너 삭제 오류: ' + err.message);
    }
}

function updateAdminProductMarginPreview() {
    const previewEl = document.getElementById('apMarginPreview');
    if (!previewEl) return;
    const price = Math.max(0, Number(document.getElementById('apPrice')?.value || 0));
    const livePrice = Math.max(0, Number(document.getElementById('apLivePrice')?.value || 0)) || price;
    const cost = Math.max(0, Number(document.getElementById('apCostPrice')?.value || 0));
    const profit = price - cost;
    const marginPct = price > 0 ? ((profit / price) * 100).toFixed(1) : '0.0';
    const liveProfit = livePrice - cost;
    const livePct = livePrice > 0 ? ((liveProfit / livePrice) * 100).toFixed(1) : '0.0';
    const sellerSupEl = document.getElementById('apSellerSupplyPrice');
    const sellerSup = sellerSupEl ? Math.max(0, Number(sellerSupEl.value || 0)) : 0;
    const sellerNote = (sellerSupEl && sellerSup > 0)
        ? ` · 셀러 배급 마진: ${(sellerSup - cost).toLocaleString()}원 (${((sellerSup - cost) / sellerSup * 100).toFixed(1)}%)`
        : '';
    previewEl.innerText = `예상 마진 — 일반 판매가 기준: ${profit.toLocaleString()}원 (${marginPct}%) · LIVE 특가 기준: ${liveProfit.toLocaleString()}원 (${livePct}%)${sellerNote}`;
}

function populateSupplierSelects() {
    const list = Array.isArray(adminSuppliers) ? adminSuppliers : [];
    const modalSel = document.getElementById('apSupplierId');
    const filterSel = document.getElementById('salesSupplierFilter');
    const settleSel = document.getElementById('settleSupplierId');

    if (modalSel) {
        const prev = modalSel.value;
        modalSel.innerHTML = '<option value="">매입업체 미지정</option>' + list.map(s =>
            `<option value="${Number(s.id)}">${window.mallEscapeHtml(s.name)}</option>`
        ).join('');
        if (prev && Array.from(modalSel.options).some(o => o.value === prev)) {
            modalSel.value = prev;
        }
    }
    if (filterSel) {
        const prev = filterSel.value;
        filterSel.innerHTML = '<option value="">전체 매입업체</option>' + list.map(s =>
            `<option value="${Number(s.id)}">${window.mallEscapeHtml(s.name)}</option>`
        ).join('');
        if (prev && Array.from(filterSel.options).some(o => o.value === prev)) {
            filterSel.value = prev;
        }
    }
    if (settleSel) {
        const prev = settleSel.value;
        if (list.length === 0) {
            settleSel.innerHTML = '<option value="">먼저 [매입업체 관리]에서 업체를 등록하세요</option>';
        } else {
            settleSel.innerHTML = '<option value="">매입업체 선택...</option>' + list.map(s =>
                `<option value="${Number(s.id)}">${window.mallEscapeHtml(s.name)}</option>`
            ).join('');
            if (prev && Array.from(settleSel.options).some(o => o.value === prev)) {
                settleSel.value = prev;
            }
        }
    }
    const cntEl = document.getElementById('adminSalesSupplierCount');
    if (cntEl) cntEl.innerText = String(list.length);
    renderAdminSuppliersTable();
}

function switchSalesSubtab(subtabKey) {
    activeSalesSubtab = subtabKey || 'analysis';
    const map = { analysis: 'salesSubAnalysis', settlement: 'salesSubSettlement', suppliers: 'salesSubSuppliers' };
    document.querySelectorAll('#adminSalesSubtabs [data-sales-subtab]').forEach(btn => {
        btn.classList.toggle('active', btn.dataset.salesSubtab === activeSalesSubtab);
    });
    Object.keys(map).forEach(k => {
        const el = document.getElementById(map[k]);
        if (el) el.classList.toggle('ax-is-hidden', k !== activeSalesSubtab);
    });
}

function _formatIsoLocalDate(d) {
    const y = d.getFullYear();
    const m = String(d.getMonth() + 1).padStart(2, '0');
    const day = String(d.getDate()).padStart(2, '0');
    return `${y}-${m}-${day}`;
}

function applySalesDatePreset(preset) {
    const startEl = document.getElementById('salesStartDate');
    const endEl = document.getElementById('salesEndDate');
    const now = new Date();
    let startVal = '';
    let endVal = '';
    if (preset === 'today') {
        startVal = _formatIsoLocalDate(now);
        endVal = startVal;
    } else if (preset === '7d') {
        const past = new Date(now.getTime() - 6 * 86400000);
        startVal = _formatIsoLocalDate(past);
        endVal = _formatIsoLocalDate(now);
    } else if (preset === 'month') {
        const first = new Date(now.getFullYear(), now.getMonth(), 1);
        startVal = _formatIsoLocalDate(first);
        endVal = _formatIsoLocalDate(now);
    }
    if (startEl) startEl.value = startVal;
    if (endEl) endEl.value = endVal;
    document.querySelectorAll('.sales-preset-btn').forEach(btn => {
        const active = btn.dataset.preset === preset;
        btn.classList.toggle('ax-btn-charcoal', active);
        btn.classList.toggle('ax-btn-secondary', !active);
    });
    loadAdminSalesSummary();
}

function onSalesCustomDateChange() {
    document.querySelectorAll('.sales-preset-btn').forEach(btn => {
        btn.classList.remove('ax-btn-charcoal');
        btn.classList.add('ax-btn-secondary');
    });
}

function _buildSalesQueryString() {
    const qs = new URLSearchParams();
    const sDate = document.getElementById('salesStartDate')?.value || '';
    const eDate = document.getElementById('salesEndDate')?.value || '';
    const supId = document.getElementById('salesSupplierFilter')?.value || '';
    const incPending = Boolean(document.getElementById('salesIncludePending')?.checked);
    if (sDate) qs.set('start_date', sDate);
    if (eDate) qs.set('end_date', eDate);
    if (supId) qs.set('supplier_id', supId);
    qs.set('include_pending', incPending ? '1' : '0');
    return qs.toString();
}

function downloadAdminSalesCsv() {
    window.location.href = window.__mallUrl('/api/admin/sales/export.csv?' + _buildSalesQueryString());
}

async function loadAdminSalesSummary() {
    try {
        const { ok, status, data } = await mallFetchJson('/api/admin/sales/summary?' + _buildSalesQueryString(), { cache: 'no-store' });
        const res = { ok, status };
        if (!res.ok || data.status !== 'ok') {
            showMallToast((data && data.message) || '매출 집계 조회 실패');
            return;
        }
        adminSalesData = data;
        if (Array.isArray(data.suppliers)) {
            adminSuppliers = data.suppliers;
            populateSupplierSelects();
        }
        renderAdminSalesDashboard(data);
    } catch (err) {
        showMallToast('매출 집계 조회 오류: ' + err.message);
    }
}

function renderAdminSalesDashboard(data) {
    const kpi = (data && data.kpi) || {};
    const incPending = Boolean(data && data.filters && data.filters.include_pending);
    const basisText = incPending ? '입금완료 + 입금대기 기준 (택배비 별도)' : '입금완료 기준 (택배비 별도)';
    const basisPill = document.getElementById('salesBasisPill');
    if (basisPill) basisPill.innerText = basisText;
    const salesSubEl = document.getElementById('kpiSalesSub');
    if (salesSubEl) salesSubEl.innerText = incPending ? '입금대기 포함 상품 대금 합계' : '입금완료 상품 대금 합계 (택배비 제외)';

    const fmtWon = (v) => `${Number(v || 0).toLocaleString()}원`;
    const salesEl = document.getElementById('kpiSalesAmount');
    const costEl = document.getElementById('kpiPurchaseCost');
    const profitEl = document.getElementById('kpiGrossProfit');
    const marginEl = document.getElementById('kpiMarginRate');
    const unpaidEl = document.getElementById('kpiTotalUnpaid');
    const settledSubEl = document.getElementById('kpiTotalSettledSub');
    const shipEl = document.getElementById('kpiShippingAmount');
    const collectedSubEl = document.getElementById('kpiTotalCollectedSub');
    const orderQtyEl = document.getElementById('kpiOrderQty');

    const grossProfit = Number(kpi.gross_profit || 0);
    const totalUnpaid = Number(kpi.total_unpaid || 0);

    if (salesEl) salesEl.innerText = fmtWon(kpi.sales_amount);
    if (costEl) costEl.innerText = fmtWon(kpi.purchase_cost);
    if (profitEl) {
        profitEl.innerText = fmtWon(grossProfit);
        profitEl.classList.toggle('ax-sales-positive', grossProfit >= 0);
        profitEl.classList.toggle('ax-sales-negative', grossProfit < 0);
    }
    if (marginEl) marginEl.innerText = `${Number(kpi.margin_rate || 0).toFixed(1)}%`;
    if (unpaidEl) {
        unpaidEl.innerText = fmtWon(totalUnpaid);
        unpaidEl.classList.toggle('ax-sales-negative', totalUnpaid > 0);
        unpaidEl.classList.toggle('ax-sales-positive', totalUnpaid <= 0);
    }
    if (settledSubEl) settledSubEl.innerText = `지급완료 ${fmtWon(kpi.total_settled)}`;
    if (shipEl) shipEl.innerText = fmtWon(kpi.shipping_amount);
    if (collectedSubEl) collectedSubEl.innerText = `실수령 합계(상품+택배비) ${fmtWon(kpi.total_collected)}`;
    if (orderQtyEl) orderQtyEl.innerText = `${Number(kpi.order_count || 0)}건 · ${Number(kpi.sold_qty || 0)}개`;

    const esc = window.mallEscapeHtml;
    const productRows = Array.isArray(data.product_rows) ? data.product_rows : [];
    const prodBadge = document.getElementById('salesProductRowsBadge');
    if (prodBadge) prodBadge.innerText = `${productRows.length}개 상품`;
    const prodTbody = document.getElementById('salesProductTbody');
    if (prodTbody) {
        if (productRows.length === 0) {
            prodTbody.innerHTML = '<tr><td colspan="7" style="text-align:center; color:var(--ax-text-muted); padding:24px;">선택한 조건에 해당하는 판매 내역이 없습니다.</td></tr>';
        } else {
            prodTbody.innerHTML = productRows.map(pr => {
                const gp = Number(pr.gross_profit || 0);
                return `
                    <tr>
                        <td><span class="ax-code-chip" style="padding:1px 6px;">#${Number(pr.product_num)}</span> <strong>${esc(pr.product_name)}</strong></td>
                        <td>${esc(pr.supplier_name || '매입업체 미지정')}</td>
                        <td class="ax-num">${Number(pr.sold_qty || 0).toLocaleString()}개</td>
                        <td class="ax-num"><strong>${fmtWon(pr.sales_amount)}</strong></td>
                        <td class="ax-num">${fmtWon(pr.purchase_cost)}</td>
                        <td class="ax-num ${gp >= 0 ? 'ax-sales-positive' : 'ax-sales-negative'}"><strong>${fmtWon(gp)}</strong></td>
                        <td class="ax-num">${Number(pr.margin_rate || 0).toFixed(1)}%</td>
                    </tr>`;
            }).join('');
        }
    }

    const dailyRows = Array.isArray(data.daily_rows) ? data.daily_rows : [];
    const dailyBadge = document.getElementById('salesDailyRowsBadge');
    if (dailyBadge) dailyBadge.innerText = `${dailyRows.length}일`;
    const dailyTbody = document.getElementById('salesDailyTbody');
    if (dailyTbody) {
        if (dailyRows.length === 0) {
            dailyTbody.innerHTML = '<tr><td colspan="8" style="text-align:center; color:var(--ax-text-muted); padding:24px;">일별 매출 데이터가 없습니다.</td></tr>';
        } else {
            dailyTbody.innerHTML = dailyRows.map(dr => {
                const gp = Number(dr.gross_profit || 0);
                return `
                    <tr>
                        <td class="ax-num"><strong>${esc(dr.date)}</strong></td>
                        <td class="ax-num">${Number(dr.order_count || 0)}건</td>
                        <td class="ax-num">${Number(dr.sold_qty || 0).toLocaleString()}개</td>
                        <td class="ax-num"><strong>${fmtWon(dr.sales_amount)}</strong></td>
                        <td class="ax-num">${fmtWon(dr.shipping_amount)}</td>
                        <td class="ax-num">${fmtWon(dr.purchase_cost)}</td>
                        <td class="ax-num ${gp >= 0 ? 'ax-sales-positive' : 'ax-sales-negative'}"><strong>${fmtWon(gp)}</strong></td>
                        <td class="ax-num">${Number(dr.margin_rate || 0).toFixed(1)}%</td>
                    </tr>`;
            }).join('');
        }
    }

    const supRows = Array.isArray(data.supplier_rows) ? data.supplier_rows : [];
    const supTbody = document.getElementById('salesSupplierSettleTbody');
    if (supTbody) {
        if (supRows.length === 0) {
            supTbody.innerHTML = '<tr><td colspan="8" style="text-align:center; color:var(--ax-text-muted); padding:24px;">등록된 매입업체 또는 판매 정산 내역이 없습니다.</td></tr>';
        } else {
            supTbody.innerHTML = supRows.map(sr => {
                const unpaid = Number(sr.unpaid_amount || 0);
                const bankText = [sr.bank_name, sr.bank_account, sr.bank_holder].filter(Boolean).join(' ') || '-';
                const canPay = Boolean(sr.supplier_id);
                const prefillAmount = unpaid > 0 ? unpaid : Number(sr.purchase_cost || 0);
                return `
                    <tr>
                        <td><strong>${esc(sr.supplier_name)}</strong></td>
                        <td class="ax-num" style="font-size:0.78rem; color:var(--ax-text-secondary);">${esc(bankText)}</td>
                        <td class="ax-num">${Number(sr.sold_qty || 0).toLocaleString()}개</td>
                        <td class="ax-num">${fmtWon(sr.sales_amount)}</td>
                        <td class="ax-num"><strong>${fmtWon(sr.purchase_cost)}</strong></td>
                        <td class="ax-num">${fmtWon(sr.settled_amount)}</td>
                        <td class="ax-num ${unpaid > 0 ? 'ax-sales-negative' : 'ax-sales-positive'}"><strong>${fmtWon(unpaid)}</strong></td>
                        <td>
                            ${canPay
                                ? `<button type="button" data-sup-id="${Number(sr.supplier_id)}" data-prefill-amt="${prefillAmount}" onclick="prefillSupplierSettlement(Number(this.dataset.supId), Number(this.dataset.prefillAmt))" class="ax-btn ax-btn-secondary ax-btn-sm">지급 입력</button>`
                                : '<span style="font-size:0.75rem; color:var(--ax-text-muted);">미지정</span>'}
                        </td>
                    </tr>`;
            }).join('');
        }
    }

    const settleLogs = Array.isArray(data.settlements) ? data.settlements : [];
    const logBadge = document.getElementById('salesSettlementLogBadge');
    if (logBadge) logBadge.innerText = `${settleLogs.length}건`;
    const logTbody = document.getElementById('salesSettlementLogTbody');
    if (logTbody) {
        if (settleLogs.length === 0) {
            logTbody.innerHTML = '<tr><td colspan="6" style="text-align:center; color:var(--ax-text-muted); padding:24px;">등록된 매입업체 지급(결제) 이력이 없습니다.</td></tr>';
        } else {
            logTbody.innerHTML = settleLogs.map(st => `
                <tr>
                    <td class="ax-num">${esc(st.paid_at)}</td>
                    <td><strong>${esc(st.supplier_name || '-')}</strong></td>
                    <td class="ax-num"><strong>${fmtWon(st.amount)}</strong></td>
                    <td><span class="ax-badge ax-badge-neutral">${esc(st.payment_method || '계좌이체')}</span></td>
                    <td style="color:var(--ax-text-secondary);">${esc(st.memo || '-')}</td>
                    <td><button type="button" data-settle-id="${Number(st.id)}" onclick="deleteSupplierSettlement(Number(this.dataset.settleId))" class="ax-btn ax-btn-danger-soft ax-btn-sm">삭제</button></td>
                </tr>`).join('');
        }
    }
}

function prefillSupplierSettlement(supplierId, suggestedAmount) {
    const supSel = document.getElementById('settleSupplierId');
    const amtEl = document.getElementById('settleAmount');
    const dateEl = document.getElementById('settlePaidAt');
    if (supSel) supSel.value = String(supplierId || '');
    if (amtEl && suggestedAmount > 0) amtEl.value = String(suggestedAmount);
    if (dateEl && !dateEl.value) dateEl.value = _formatIsoLocalDate(new Date());
    if (amtEl) amtEl.focus();
}

async function submitSupplierSettlement(e) {
    e.preventDefault();
    const supId = Number(document.getElementById('settleSupplierId')?.value || 0);
    const paidAt = document.getElementById('settlePaidAt')?.value || '';
    const amount = Number(document.getElementById('settleAmount')?.value || 0);
    const paymentMethod = document.getElementById('settleMethod')?.value || '계좌이체';
    const memo = document.getElementById('settleMemo')?.value.trim() || '';
    if (!supId) {
        alert('지급 대상 매입업체를 선택해 주세요.');
        return;
    }
    if (amount <= 0) {
        alert('지급 금액은 1원 이상 입력해 주세요.');
        return;
    }
    const btn = document.getElementById('btnSubmitSettlement');
    if (btn) btn.disabled = true;
    try {
        const { ok, status, data } = await mallFetchJson('/api/admin/suppliers/settlements/add', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ supplier_id: supId, paid_at: paidAt, amount, payment_method: paymentMethod, memo })
        });
        const res = { ok, status };
        if (!res.ok || data.status !== 'ok') {
            alert((data && data.message) || '지급 내역 등록 실패');
            return;
        }
        const amtEl = document.getElementById('settleAmount');
        const memoEl = document.getElementById('settleMemo');
        if (amtEl) amtEl.value = '';
        if (memoEl) memoEl.value = '';
        showMallToast('매입업체 지급 내역이 등록되었습니다.');
        await loadAdminSalesSummary();
    } catch (err) {
        alert('지급 등록 오류: ' + err.message);
    } finally {
        if (btn) btn.disabled = false;
    }
}

async function deleteSupplierSettlement(settlementId) {
    if (!confirm('선택한 지급(결제) 이력을 삭제하시겠습니까?')) return;
    try {
        const { ok, status, data } = await mallFetchJson('/api/admin/suppliers/settlements/delete', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ id: settlementId })
        });
        const res = { ok, status };
        if (!res.ok || data.status !== 'ok') {
            alert((data && data.message) || '지급 이력 삭제 실패');
            return;
        }
        showMallToast('지급 이력이 삭제되었습니다.');
        await loadAdminSalesSummary();
    } catch (err) {
        alert('지급 이력 삭제 오류: ' + err.message);
    }
}

function renderAdminSuppliersTable() {
    const list = Array.isArray(adminSuppliers) ? adminSuppliers : [];
    const badge = document.getElementById('adminSuppliersListBadge');
    if (badge) badge.innerText = `${list.length}곳`;
    const tbody = document.getElementById('adminSuppliersTbody');
    if (!tbody) return;
    const esc = window.mallEscapeHtml;
    if (list.length === 0) {
        tbody.innerHTML = '<tr><td colspan="5" style="text-align:center; color:var(--ax-text-muted); padding:24px;">등록된 매입업체가 없습니다. 위 양식에서 첫 매입업체를 등록하세요.</td></tr>';
        return;
    }
    tbody.innerHTML = list.map(s => {
        const contact = [s.contact_name, s.phone].filter(Boolean).join(' · ') || '-';
        const bank = [s.bank_name, s.bank_account, s.bank_holder].filter(Boolean).join(' ') || '-';
        return `
            <tr>
                <td><strong>${esc(s.name)}</strong></td>
                <td class="ax-num">${esc(contact)}</td>
                <td class="ax-num">${esc(bank)}</td>
                <td style="color:var(--ax-text-secondary);">${esc(s.memo || '-')}</td>
                <td>
                    <div style="display:flex; gap:6px; flex-wrap:wrap;">
                        <button type="button" data-sup-id="${Number(s.id)}" onclick="editAdminSupplier(Number(this.dataset.supId))" class="ax-btn ax-btn-charcoal ax-btn-sm">수정</button>
                        <button type="button" data-sup-id="${Number(s.id)}" onclick="deleteAdminSupplier(Number(this.dataset.supId))" class="ax-btn ax-btn-danger-soft ax-btn-sm">삭제</button>
                    </div>
                </td>
            </tr>`;
    }).join('');
}

function resetAdminSupplierForm() {
    const titleEl = document.getElementById('supplierFormModeTitle');
    if (titleEl) titleEl.innerText = '신규 매입업체 등록';
    const btn = document.getElementById('btnSaveSupplier');
    if (btn) btn.innerText = '매입업체 저장';
    ['supEditId', 'supName', 'supContactName', 'supPhone', 'supBankName', 'supBankAccount', 'supBankHolder', 'supMemo'].forEach(id => {
        const el = document.getElementById(id);
        if (el) el.value = '';
    });
}

function editAdminSupplier(supId) {
    const s = (adminSuppliers || []).find(item => Number(item.id) === Number(supId));
    if (!s) return;
    const titleEl = document.getElementById('supplierFormModeTitle');
    if (titleEl) titleEl.innerText = `매입업체 수정: ${s.name}`;
    const btn = document.getElementById('btnSaveSupplier');
    if (btn) btn.innerText = '업체 정보 수정';
    document.getElementById('supEditId').value = String(s.id);
    document.getElementById('supName').value = s.name || '';
    document.getElementById('supContactName').value = s.contact_name || '';
    document.getElementById('supPhone').value = s.phone || '';
    document.getElementById('supBankName').value = s.bank_name || '';
    document.getElementById('supBankAccount').value = s.bank_account || '';
    document.getElementById('supBankHolder').value = s.bank_holder || '';
    document.getElementById('supMemo').value = s.memo || '';
    document.getElementById('supName').focus();
}

async function saveAdminSupplier(e) {
    e.preventDefault();
    const editId = document.getElementById('supEditId')?.value || '';
    const name = document.getElementById('supName')?.value.trim() || '';
    if (!name) {
        alert('매입업체명을 입력해 주세요.');
        return;
    }
    const payload = {
        id: editId ? Number(editId) : 0,
        name,
        contact_name: document.getElementById('supContactName')?.value.trim() || '',
        phone: document.getElementById('supPhone')?.value.trim() || '',
        bank_name: document.getElementById('supBankName')?.value.trim() || '',
        bank_account: document.getElementById('supBankAccount')?.value.trim() || '',
        bank_holder: document.getElementById('supBankHolder')?.value.trim() || '',
        memo: document.getElementById('supMemo')?.value.trim() || '',
        is_active: 1
    };
    const btn = document.getElementById('btnSaveSupplier');
    if (btn) btn.disabled = true;
    try {
        const { ok, status, data } = await mallFetchJson('/api/admin/suppliers/save', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload)
        });
        const res = { ok, status };
        if (!res.ok || data.status !== 'ok') {
            alert((data && data.message) || '매입업체 저장 실패');
            return;
        }
        adminSuppliers = data.suppliers || [];
        populateSupplierSelects();
        resetAdminSupplierForm();
        showMallToast(editId ? '매입업체 정보가 수정되었습니다.' : '새 매입업체가 등록되었습니다.');
        if (adminSalesData) {
            await loadAdminSalesSummary();
        }
    } catch (err) {
        alert('매입업체 저장 오류: ' + err.message);
    } finally {
        if (btn) btn.disabled = false;
    }
}

async function deleteAdminSupplier(supId) {
    const s = (adminSuppliers || []).find(item => Number(item.id) === Number(supId));
    if (!confirm(`[${s ? s.name : supId}] 매입업체를 삭제하시겠습니까?\n연결된 상품의 업체 정보는 미지정으로 변경되며, 기존 주문 스냅샷 기록은 유지됩니다.`)) {
        return;
    }
    try {
        const { ok, status, data } = await mallFetchJson('/api/admin/suppliers/delete', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ id: supId })
        });
        const res = { ok, status };
        if (!res.ok || data.status !== 'ok') {
            alert((data && data.message) || '매입업체 삭제 실패');
            return;
        }
        adminSuppliers = data.suppliers || [];
        adminProducts.forEach(p => {
            if (Number(p.supplier_id) === Number(supId)) {
                p.supplier_id = null;
                p.supplier_name = '';
            }
        });
        populateSupplierSelects();
        renderAdminProductsList();
        if (Number(document.getElementById('supEditId')?.value || 0) === Number(supId)) {
            resetAdminSupplierForm();
        }
        showMallToast('매입업체가 삭제되었습니다.');
        if (adminSalesData) {
            await loadAdminSalesSummary();
        }
    } catch (err) {
        alert('매입업체 삭제 오류: ' + err.message);
    }
}

async function saveAdminOrderTracking(orderId) {
    const carrierCode = document.getElementById(`orderCarrier_${orderId}`)?.value || '';
    const trackingNumber = document.getElementById(`orderTracking_${orderId}`)?.value.trim() || '';
    const markShipped = Boolean(document.getElementById(`orderMarkShipped_${orderId}`)?.checked);
    try {
        const { ok, status, data } = await mallFetchJson('/api/admin/orders/tracking', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                order_id: orderId,
                carrier_code: carrierCode,
                tracking_number: trackingNumber,
                mark_shipped: markShipped
            })
        });
        const res = { ok, status };
        if (!res.ok || data.status !== 'ok' || !data.order) {
            alert((data && data.message) || '운송장 저장에 실패했습니다.');
            return;
        }
        const idx = adminOrders.findIndex(o => Number(o.id) === Number(data.order.id));
        if (idx >= 0) adminOrders[idx] = data.order;
        else adminOrders.unshift(data.order);
        renderAdminOrdersPanel();
        showMallToast('운송장 정보가 저장되었습니다.');
    } catch (err) {
        alert('운송장 저장 오류: ' + err.message);
    }
}

async function uploadTrackingCsvFile(file) {
    if (!file) return;
    const resultBox = document.getElementById('adminTrackingImportResult');
    const fd = new FormData();
    fd.append('file', file);
    try {
        const { ok, status, data } = await mallFetchJson('/api/admin/orders/import-tracking', {
            method: 'POST',
            body: fd
        });
        const res = { ok, status };
        if (!res.ok || data.status !== 'ok') {
            if (resultBox) {
                resultBox.classList.remove('ax-is-hidden');
                resultBox.innerHTML = `<strong>송장 일괄 업로드 실패:</strong> ${window.mallEscapeHtml((data && data.message) || '업로드 실패')}`;
            }
            alert((data && data.message) || '송장 일괄 업로드에 실패했습니다.');
            return;
        }
        (data.updated_orders || []).forEach(uOrd => {
            const idx = adminOrders.findIndex(o => Number(o.id) === Number(uOrd.id));
            if (idx >= 0) adminOrders[idx] = uOrd;
            else adminOrders.unshift(uOrd);
        });
        renderAdminOrdersPanel();
        if (resultBox) {
            const errs = Array.isArray(data.errors) ? data.errors : [];
            const errHtml = errs.length > 0
                ? `<ul class="ax-admin-tracking-errors">${errs.map(er =>
                    `<li>행 ${Number(er.row || 0)} (${window.mallEscapeHtml(er.order_code || '-')}): ${window.mallEscapeHtml(er.error || '')}</li>`
                ).join('')}</ul>`
                : '';
            resultBox.classList.remove('ax-is-hidden');
            resultBox.innerHTML = `<strong class="ax-num">송장 일괄 업로드 완료: 총 ${Number(data.total_rows || 0)}건 중 ${Number(data.updated_count || 0)}건 반영 · 실패 ${Number(data.error_count || 0)}건</strong>${errHtml}`;
        }
        showMallToast(`송장 ${Number(data.updated_count || 0)}건이 일괄 반영되었습니다.`);
    } catch (err) {
        alert('송장 일괄 업로드 오류: ' + err.message);
    }
}

async function loadAdminUsers() {
    const q = String(document.getElementById('adminMemberSearchInput')?.value || '').trim();
    const statusFilter = String(document.getElementById('adminMemberStatusFilter')?.value || 'ALL');
    const params = new URLSearchParams();
    if (q) params.set('q', q);
    if (statusFilter) params.set('status', statusFilter);
    try {
        const { ok, status, data } = await mallFetchJson('/api/admin/users?' + params.toString());
        const res = { ok, status };
        if (!res.ok || data.status !== 'ok') {
            showMallToast((data && data.message) || '회원 목록 조회 실패');
            return;
        }
        adminMembers = Array.isArray(data.users) ? data.users : [];
        renderAdminMembersTable();
    } catch (err) {
        showMallToast('회원 목록 조회 오류: ' + err.message);
    }
}

function renderAdminMembersTable() {
    const tbody = document.getElementById('adminMembersTbody');
    const badge = document.getElementById('adminMembersTotalBadge');
    const tabCnt = document.getElementById('adminTabMembersCount');
    const rows = Array.isArray(adminMembers) ? adminMembers : [];
    if (badge) badge.textContent = `${rows.length}명`;
    if (tabCnt && !String(document.getElementById('adminMemberSearchInput')?.value || '').trim() && (document.getElementById('adminMemberStatusFilter')?.value || 'ALL') === 'ALL') {
        tabCnt.textContent = String(rows.length);
    }
    if (!tbody) return;
    const esc = window.mallEscapeHtml;
    if (rows.length === 0) {
        tbody.innerHTML = '<tr><td colspan="8" style="text-align:center; color:var(--ax-text-muted); padding:24px;">조건에 해당하는 회원이 없습니다.</td></tr>';
        return;
    }
    tbody.innerHTML = rows.map(u => {
        const uid = Number(u.id);
        const st = String(u.account_status || (u.is_active ? 'ACTIVE' : 'SUSPENDED'));
        let statusBadge = '<span class="ax-badge ax-badge-success">활성</span>';
        if (st === 'WITHDRAWN') {
            statusBadge = `<span class="ax-badge ax-badge-neutral">탈퇴 (${esc(u.withdrawn_at || '')})</span>`;
        } else if (st === 'SUSPENDED') {
            statusBadge = '<span class="ax-badge ax-badge-live">정지</span>';
        }
        const roleBadge = u.role === 'ADMIN'
            ? '<span class="ax-badge ax-badge-indigo">ADMIN</span>'
            : '<span class="ax-badge ax-badge-neutral">MEMBER</span>';

        let actionHtml = '<span style="font-size:0.76rem; color:var(--ax-text-muted);">변경 불가</span>';
        if (st !== 'WITHDRAWN' && uid !== adminCurrentUserId) {
            const nextActive = u.is_active ? 0 : 1;
            const btnLabel = u.is_active ? '계정 정지' : '활성화';
            const btnCls = u.is_active ? 'ax-btn ax-btn-danger-soft ax-btn-sm' : 'ax-btn ax-btn-primary ax-btn-sm';
            actionHtml = `<button type="button" class="${btnCls} js-admin-user-status-btn" data-user-id="${uid}" data-next-active="${nextActive}">${btnLabel}</button>`;
        } else if (uid === adminCurrentUserId) {
            actionHtml = '<span class="ax-badge ax-badge-neutral">현재 관리자</span>';
        }

        return `
            <tr data-member-row-id="${uid}">
                <td>
                    <div class="ax-num"><span class="ax-code-chip">#${uid}</span></div>
                    <div style="font-weight:700; margin-top:4px;">${esc(u.email)}</div>
                </td>
                <td>
                    <div><strong>${esc(u.name)}</strong></div>
                    <div class="ax-num" style="font-size:0.78rem; color:var(--ax-text-secondary);">${esc(u.phone || '-')}</div>
                </td>
                <td>${roleBadge}</td>
                <td>${statusBadge}</td>
                <td class="ax-num"><strong>${Number(u.order_count || 0)}건</strong></td>
                <td class="ax-num"><strong>${Number(u.total_spent || 0).toLocaleString()}원</strong></td>
                <td class="ax-num" style="font-size:0.78rem; color:var(--ax-text-secondary);">
                    <div>가입: ${esc(u.created_at || '-')}</div>
                    <div>로그인: ${esc(u.last_login_at || '-')}</div>
                </td>
                <td>${actionHtml}</td>
            </tr>
        `;
    }).join('');
}

async function toggleAdminUserStatus(userId, nextActive) {
    try {
        const { ok, status, data } = await mallFetchJson('/api/admin/users/status', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ user_id: userId, is_active: nextActive })
        });
        const res = { ok, status };
        if (!res.ok || data.status !== 'ok' || !data.user) {
            alert((data && data.message) || '회원 상태 변경에 실패했습니다.');
            return;
        }
        const idx = adminMembers.findIndex(m => Number(m.id) === Number(data.user.id));
        if (idx >= 0) adminMembers[idx] = data.user;
        renderAdminMembersTable();
        showMallToast(data.user.is_active ? '회원 계정이 활성화되었습니다.' : '회원 계정이 정지되었습니다.');
    } catch (err) {
        alert('회원 상태 변경 오류: ' + err.message);
    }
}

let adminQnaList = [];
let adminInquiriesList = [];
let adminNoticesList = [];
let adminFaqsList = [];
let adminNotificationsList = [];
let activeAdminCsSubtab = 'qna';

function switchAdminCsSubtab(subtab) {
    activeAdminCsSubtab = subtab || 'qna';
    document.querySelectorAll('.js-admin-cs-subtab').forEach(btn => {
        btn.classList.toggle('active', btn.dataset.csSubtab === activeAdminCsSubtab);
    });
    const map = {
        qna: 'adminCsSubQna',
        inquiries: 'adminCsSubInquiries',
        notices: 'adminCsSubNotices',
        faqs: 'adminCsSubFaqs'
    };
    Object.keys(map).forEach(k => {
        document.getElementById(map[k])?.classList.toggle('ax-is-hidden', k !== activeAdminCsSubtab);
    });
}

async function loadAdminCsData() {
    await Promise.all([
        loadAdminQna(),
        loadAdminInquiries(),
        loadAdminNotices(),
        loadAdminFaqs()
    ]);
}

async function loadAdminQna() {
    const st = document.getElementById('adminQnaStatusFilter')?.value || 'ALL';
    try {
        const { ok, status, data } = await mallFetchJson('/api/admin/qna?status=' + encodeURIComponent(st));
        const res = { ok, status };
        if (res.ok && data.status === 'ok') {
            adminQnaList = Array.isArray(data.items) ? data.items : [];
            renderAdminQnaList();
        }
    } catch (err) {}
}

function renderAdminQnaList() {
    const box = document.getElementById('adminQnaList');
    if (!box) return;
    const esc = window.mallEscapeHtml;
    if (!adminQnaList.length) {
        box.innerHTML = '<div class="ax-detail-empty-box">등록된 상품 Q&amp;A가 없습니다.</div>';
        return;
    }
    box.innerHTML = adminQnaList.map(q => {
        const qid = Number(q.id);
        const secretBadge = q.is_secret ? '<span class="ax-badge ax-badge-warning">비밀글</span>' : '';
        const ansBadge = q.is_answered ? '<span class="ax-badge ax-badge-success">답변완료</span>' : '<span class="ax-badge ax-badge-neutral">답변대기</span>';
        return `
            <article class="ax-cs-item-card" data-admin-qna-id="${qid}">
                <div class="ax-cs-item-head">
                    <div class="ax-order-complete-code-row">
                        <span class="ax-code-chip">#${Number(q.product_num)}</span>
                        ${secretBadge}
                        ${ansBadge}
                        <strong>${esc(q.title || '')}</strong>
                        <span>${esc(q.author_name || '')}</span>
                    </div>
                    <div class="ax-order-complete-code-row">
                        <span class="ax-num">${esc(q.created_at || '')}</span>
                        <button type="button" class="ax-btn ax-btn-danger-soft ax-btn-sm js-admin-qna-del" data-qna-id="${qid}">삭제</button>
                    </div>
                </div>
                <div class="ax-cs-item-body">${esc(q.content || '')}</div>
                <div class="ax-admin-inline-reply">
                    <input type="text" class="ax-input ax-input-compact js-admin-qna-answer-input" data-qna-id="${qid}" value="${esc(q.answer_content || '')}" placeholder="관리자 답변 입력...">
                    <button type="button" class="ax-btn ax-btn-primary ax-btn-sm js-admin-qna-answer-btn" data-qna-id="${qid}">답변 저장</button>
                </div>
            </article>
        `;
    }).join('');
}

async function loadAdminInquiries() {
    const st = document.getElementById('adminInquiryStatusFilter')?.value || 'ALL';
    try {
        const { ok, status, data } = await mallFetchJson('/api/admin/inquiries?status=' + encodeURIComponent(st));
        const res = { ok, status };
        if (res.ok && data.status === 'ok') {
            adminInquiriesList = Array.isArray(data.inquiries) ? data.inquiries : [];
            renderAdminInquiriesList();
        }
    } catch (err) {}
}

function renderAdminInquiriesList() {
    const box = document.getElementById('adminInquiriesList');
    if (!box) return;
    const esc = window.mallEscapeHtml;
    if (!adminInquiriesList.length) {
        box.innerHTML = '<div class="ax-detail-empty-box">등록된 1:1 문의가 없습니다.</div>';
        return;
    }
    box.innerHTML = adminInquiriesList.map(inq => {
        const iid = Number(inq.id);
        const badgeCls = inq.status === '답변완료' ? 'ax-badge-success' : 'ax-badge-warning';
        const ordChip = inq.order_code ? `<span class="ax-code-chip">${esc(inq.order_code)}</span>` : '';
        return `
            <article class="ax-cs-item-card" data-admin-inquiry-id="${iid}">
                <div class="ax-cs-item-head">
                    <div class="ax-order-complete-code-row">
                        <span class="ax-badge ax-badge-neutral">${esc(inq.category || '')}</span>
                        <span class="ax-badge ${badgeCls}">${esc(inq.status || '')}</span>
                        <strong>${esc(inq.title || '')}</strong>
                        <span>${esc(inq.author_name || '')} (${esc(inq.author_email || '')})</span>
                        ${ordChip}
                    </div>
                    <span class="ax-num">${esc(inq.created_at || '')}</span>
                </div>
                <div class="ax-cs-item-body">${esc(inq.content || '')}</div>
                <div class="ax-admin-inline-reply">
                    <input type="text" class="ax-input ax-input-compact js-admin-inq-answer-input" data-inquiry-id="${iid}" value="${esc(inq.answer_content || '')}" placeholder="1:1 문의 답변 입력...">
                    <button type="button" class="ax-btn ax-btn-primary ax-btn-sm js-admin-inq-answer-btn" data-inquiry-id="${iid}">답변 저장</button>
                </div>
            </article>
        `;
    }).join('');
}

async function loadAdminNotices() {
    try {
        const { ok, status, data } = await mallFetchJson('/api/notices');
        const res = { ok, status };
        if (res.ok && data.status === 'ok') {
            adminNoticesList = Array.isArray(data.notices) ? data.notices : [];
            renderAdminNoticesTable();
        }
    } catch (err) {}
}

function renderAdminNoticesTable() {
    const tbody = document.getElementById('adminNoticesTbody');
    if (!tbody) return;
    const esc = window.mallEscapeHtml;
    if (!adminNoticesList.length) {
        tbody.innerHTML = '<tr><td colspan="5">등록된 공지사항이 없습니다.</td></tr>';
        return;
    }
    tbody.innerHTML = adminNoticesList.map(n => {
        const nid = Number(n.id);
        const pinBadge = n.is_pinned ? '<span class="ax-badge ax-badge-indigo">고정</span>' : '<span class="ax-badge ax-badge-neutral">일반</span>';
        return `
            <tr>
                <td class="ax-num"><span class="ax-code-chip">#${nid}</span></td>
                <td><strong>${esc(n.title || '')}</strong></td>
                <td>${pinBadge}</td>
                <td class="ax-num">${esc(n.created_at || '')}</td>
                <td>
                    <button type="button" class="ax-btn ax-btn-secondary ax-btn-sm js-admin-notice-edit" data-notice-id="${nid}">수정</button>
                    <button type="button" class="ax-btn ax-btn-danger-soft ax-btn-sm js-admin-notice-del" data-notice-id="${nid}">삭제</button>
                </td>
            </tr>
        `;
    }).join('');
}

async function loadAdminFaqs() {
    try {
        const { ok, status, data } = await mallFetchJson('/api/admin/faqs');
        const res = { ok, status };
        if (res.ok && data.status === 'ok') {
            adminFaqsList = Array.isArray(data.faqs) ? data.faqs : [];
            renderAdminFaqsTable();
        }
    } catch (err) {}
}

function renderAdminFaqsTable() {
    const tbody = document.getElementById('adminFaqsTbody');
    if (!tbody) return;
    const esc = window.mallEscapeHtml;
    if (!adminFaqsList.length) {
        tbody.innerHTML = '<tr><td colspan="5">등록된 FAQ가 없습니다.</td></tr>';
        return;
    }
    tbody.innerHTML = adminFaqsList.map(f => {
        const fid = Number(f.id);
        const stBadge = f.is_active ? '<span class="ax-badge ax-badge-success">공개</span>' : '<span class="ax-badge ax-badge-neutral">비공개</span>';
        return `
            <tr>
                <td class="ax-num">${Number(f.sort_order || 10)}</td>
                <td><span class="ax-badge ax-badge-indigo">${esc(f.category || '')}</span></td>
                <td><strong>${esc(f.question || '')}</strong></td>
                <td>${stBadge}</td>
                <td>
                    <button type="button" class="ax-btn ax-btn-secondary ax-btn-sm js-admin-faq-edit" data-faq-id="${fid}">수정</button>
                    <button type="button" class="ax-btn ax-btn-danger-soft ax-btn-sm js-admin-faq-del" data-faq-id="${fid}">삭제</button>
                </td>
            </tr>
        `;
    }).join('');
}

async function loadAdminNotificationLogs() {
    const params = new URLSearchParams();
    const ev = document.getElementById('adminNotifyEventFilter')?.value || 'ALL';
    const ch = document.getElementById('adminNotifyChannelFilter')?.value || 'ALL';
    const st = document.getElementById('adminNotifyStatusFilter')?.value || 'ALL';
    const q = (document.getElementById('adminNotifySearchInput')?.value || '').trim();
    if (ev !== 'ALL') params.set('event_type', ev);
    if (ch !== 'ALL') params.set('channel', ch);
    if (st !== 'ALL') params.set('status', st);
    if (q) params.set('q', q);
    try {
        const { ok, status, data } = await mallFetchJson('/api/admin/notifications/logs?' + params.toString());
        const res = { ok, status };
        if (res.ok && data.status === 'ok') {
            adminNotificationsList = Array.isArray(data.logs) ? data.logs : [];
            renderAdminNotificationsTable();
        }
    } catch (err) {}
}

function renderAdminNotificationsTable() {
    const tbody = document.getElementById('adminNotificationsTbody');
    const badge = document.getElementById('adminNotificationsTotalBadge');
    const rows = Array.isArray(adminNotificationsList) ? adminNotificationsList : [];
    if (badge) badge.textContent = `${rows.length}건`;
    if (!tbody) return;
    const esc = window.mallEscapeHtml;
    if (!rows.length) {
        tbody.innerHTML = '<tr><td colspan="7">조건에 해당하는 알림 발송 로그가 없습니다.</td></tr>';
        return;
    }
    tbody.innerHTML = rows.map(row => {
        const st = String(row.status || 'LOGGED_ONLY');
        const stBadge = st === 'SENT'
            ? '<span class="ax-badge ax-badge-success">SENT</span>'
            : (st === 'FAILED' ? '<span class="ax-badge ax-badge-live">FAILED</span>' : '<span class="ax-badge ax-badge-warning">LOGGED_ONLY</span>');
        const errNote = row.error_msg ? `<div class="ax-page-sub">${esc(row.error_msg)}</div>` : '';
        return `
            <tr>
                <td class="ax-num"><span class="ax-code-chip">#${Number(row.id)}</span><div>${esc(row.created_at || '')}</div></td>
                <td><span class="ax-badge ax-badge-indigo">${esc(row.event_type || '')}</span></td>
                <td><span class="ax-badge ax-badge-neutral">${esc(row.channel || '')}</span></td>
                <td class="ax-num">${esc(row.recipient || '-')}</td>
                <td class="ax-num"><span class="ax-code-chip">${esc(row.ref_code || '-')}</span></td>
                <td><strong>${esc(row.subject || '')}</strong><div>${esc(row.body || '')}</div>${errNote}</td>
                <td>${stBadge}</td>
            </tr>
        `;
    }).join('');
}

let adminReviewsList = [];
let adminCouponsList = [];

async function loadAdminReviews() {
    const box = document.getElementById('adminReviewsList');
    if (!box) return;
    const vis = document.getElementById('adminReviewVisFilter')?.value || 'ALL';
    const q = document.getElementById('adminReviewSearchInput')?.value.trim() || '';
    const params = new URLSearchParams();
    if (vis && vis !== 'ALL') params.set('visibility', vis);
    if (q) params.set('q', q);
    try {
        const { ok, status, data } = await mallFetchJson('/api/admin/reviews?' + params.toString(), { cache: 'no-store' });
        const res = { ok, status };
        if (!res.ok || data.status !== 'ok') {
            box.innerHTML = '<div class="ax-detail-empty-box">리뷰 목록을 불러오지 못했습니다.</div>';
            return;
        }
        adminReviewsList = data.reviews || data.items || [];
        renderAdminReviews();
    } catch (e) {
        box.innerHTML = '<div class="ax-detail-empty-box">리뷰 조회 중 오류가 발생했습니다.</div>';
    }
}

function renderAdminReviews() {
    const box = document.getElementById('adminReviewsList');
    if (!box) return;
    const esc = window.mallEscapeHtml;
    if (!Array.isArray(adminReviewsList) || adminReviewsList.length === 0) {
        box.innerHTML = '<div class="ax-detail-empty-box">조건에 맞는 리뷰가 없습니다.</div>';
        return;
    }
    box.innerHTML = adminReviewsList.map((r) => {
        const rid = Number(r.id);
        const score = Math.max(1, Math.min(5, Number(r.rating || 5)));
        const stars = `${'★'.repeat(score)}${'☆'.repeat(5 - score)}`;
        const visBadge = r.is_hidden
            ? '<span class="ax-badge ax-badge-warning">숨김 처리됨</span>'
            : '<span class="ax-badge ax-badge-success">노출중</span>';
        const verBadge = r.is_verified_buyer
            ? '<span class="ax-badge ax-badge-indigo">구매 인증</span>'
            : '';
        const imgs = Array.isArray(r.images) && r.images.length > 0
            ? r.images
            : (r.image_url ? [r.image_url] : []);
        const photosHtml = imgs.length > 0
            ? `<div class="ax-review-photos">${imgs.map(u => {
                const safeU = window.mallSafeImageUrl(u);
                return safeU ? `<img src="${esc(safeU)}" alt="리뷰 사진" class="ax-review-photo-thumb">` : '';
            }).join('')}</div>`
            : '';
        const toggleLabel = r.is_hidden ? '노출 복구' : '숨김 처리';
        const toggleAction = r.is_hidden ? 'unhide' : 'hide';
        return `
            <article class="ax-admin-review-card ${r.is_hidden ? 'is-hidden-review' : ''}" data-admin-review-id="${rid}">
                <div class="ax-review-card-head">
                    <div class="ax-review-score-row">
                        <span class="ax-code-chip">#${Number(r.product_num)}</span>
                        <strong>${esc(r.product_name || '')}</strong>
                        <span class="ax-review-stars">${stars}</span>
                        <strong>${esc(r.author)}</strong>
                        ${verBadge}
                        ${visBadge}
                    </div>
                    <span class="ax-num">${esc(r.created_at || '')}</span>
                </div>
                <div class="ax-review-body">${esc(r.content || '')}</div>
                ${photosHtml}
                <div class="ax-admin-inline-reply">
                    <input type="text" class="ax-input ax-input-compact js-admin-review-reply-input" data-review-id="${rid}" value="${esc(r.admin_reply || '')}" placeholder="판매자 답글 입력...">
                    <button type="button" class="ax-btn ax-btn-primary ax-btn-sm js-admin-review-reply-btn" data-review-id="${rid}">답글 저장</button>
                    <button type="button" class="ax-btn ax-btn-secondary ax-btn-sm js-admin-review-toggle-btn" data-review-id="${rid}" data-action="${toggleAction}">${toggleLabel}</button>
                    <button type="button" class="ax-btn ax-btn-danger-soft ax-btn-sm js-admin-review-delete-btn" data-review-id="${rid}">삭제</button>
                </div>
            </article>
        `;
    }).join('');
}

async function loadAdminCoupons() {
    const tbody = document.getElementById('adminCouponsTbody');
    if (!tbody) return;
    try {
        const { ok, status, data } = await mallFetchJson('/api/admin/coupons', { cache: 'no-store' });
        const res = { ok, status };
        if (!res.ok || data.status !== 'ok') {
            tbody.innerHTML = '<tr><td colspan="8">쿠폰 목록을 불러오지 못했습니다.</td></tr>';
            return;
        }
        adminCouponsList = data.coupons || [];
        renderAdminCoupons();
    } catch (e) {
        tbody.innerHTML = '<tr><td colspan="8">쿠폰 목록 조회 중 오류가 발생했습니다.</td></tr>';
    }
}

function renderAdminCoupons() {
    const tbody = document.getElementById('adminCouponsTbody');
    if (!tbody) return;
    const esc = window.mallEscapeHtml;
    if (!Array.isArray(adminCouponsList) || adminCouponsList.length === 0) {
        tbody.innerHTML = '<tr><td colspan="8" style="text-align:center; color:var(--ax-text-muted);">등록된 쿠폰이 없습니다.</td></tr>';
        return;
    }
    tbody.innerHTML = adminCouponsList.map((c) => {
        const cid = Number(c.id);
        const benefit = c.discount_type === 'PERCENT'
            ? `${Number(c.discount_value || 0)}%${Number(c.max_discount || 0) > 0 ? ` (최대 ${Number(c.max_discount).toLocaleString()}원)` : ''}`
            : `${Number(c.discount_value || 0).toLocaleString()}원`;
        const limTxt = Number(c.usage_limit || 0) > 0
            ? `${Number(c.used_count || 0)} / ${Number(c.usage_limit)}`
            : `${Number(c.used_count || 0)} / 무제한`;
        const flags = [
            c.live_only ? '<span class="ax-badge ax-badge-live">라이브전용</span>' : '',
            c.is_welcome_auto ? '<span class="ax-badge ax-badge-indigo">웰컴자동</span>' : ''
        ].filter(Boolean).join(' ') || '<span class="ax-badge ax-badge-neutral">일반</span>';
        const stBadge = c.is_active
            ? '<span class="ax-badge ax-badge-success">활성</span>'
            : '<span class="ax-badge ax-badge-neutral">중지</span>';
        return `
            <tr>
                <td><span class="ax-code-chip">${esc(c.code)}</span></td>
                <td><strong>${esc(c.name)}</strong></td>
                <td class="ax-num">${benefit}</td>
                <td class="ax-num">${Number(c.min_order_amount || 0).toLocaleString()}원</td>
                <td class="ax-num">${limTxt}</td>
                <td>${flags}</td>
                <td>${stBadge}</td>
                <td>
                    <button type="button" class="ax-btn ax-btn-secondary ax-btn-sm js-admin-coupon-edit" data-coupon-id="${cid}">수정</button>
                    <button type="button" class="ax-btn ax-btn-danger-soft ax-btn-sm js-admin-coupon-del" data-coupon-id="${cid}">삭제</button>
                </td>
            </tr>
        `;
    }).join('');
}

function resetAdminCouponForm() {
    document.getElementById('acCouponId').value = '0';
    document.getElementById('acCode').value = '';
    document.getElementById('acName').value = '';
    document.getElementById('acDiscountType').value = 'FIXED';
    document.getElementById('acDiscountValue').value = '';
    document.getElementById('acMaxDiscount').value = '0';
    document.getElementById('acMinOrder').value = '0';
    document.getElementById('acUsageLimit').value = '0';
    document.getElementById('acStartAt').value = '';
    document.getElementById('acEndAt').value = '';
    document.getElementById('acLiveOnly').checked = false;
    document.getElementById('acWelcomeAuto').checked = false;
    document.getElementById('acIsActive').checked = true;
}

async function loadAdminRestockAlerts() {
    const tbody = document.getElementById('adminRestockTbody');
    const badge = document.getElementById('adminRestockTotalBadge');
    if (!tbody) return;
    const st = document.getElementById('adminRestockStatusFilter')?.value || 'ALL';
    const q = (document.getElementById('adminRestockSearchInput')?.value || '').trim();
    const params = new URLSearchParams();
    if (st && st !== 'ALL') params.set('status', st);
    if (q) params.set('q', q);
    tbody.innerHTML = '<tr><td colspan="6" style="text-align:center; padding:24px; color:var(--ax-text-secondary);">재입고 알림 목록을 불러오는 중...</td></tr>';
    try {
        const { ok, status, data } = await mallFetchJson('/api/admin/restock-alerts?' + params.toString());
        const res = { ok, status };
        if (!res.ok || data.status !== 'ok') {
            tbody.innerHTML = '<tr><td colspan="6" style="text-align:center; padding:24px; color:var(--ax-live);">재입고 알림 목록 조회에 실패했습니다.</td></tr>';
            return;
        }
        const alerts = Array.isArray(data.alerts) ? data.alerts : [];
        if (badge) badge.textContent = `${alerts.length}건`;
        if (alerts.length === 0) {
            tbody.innerHTML = '<tr><td colspan="6" style="text-align:center; padding:24px; color:var(--ax-text-secondary);">조건에 해당하는 재입고 알림 신청이 없습니다.</td></tr>';
            return;
        }
        const esc = window.mallEscapeHtml;
        tbody.innerHTML = alerts.map(a => {
            const isNotified = String(a.status || '').toUpperCase() === 'NOTIFIED';
            const stBadge = isNotified
                ? `<span class="ax-badge ax-badge-success">NOTIFIED</span>`
                : `<span class="ax-badge ax-badge-warning">PENDING</span>`;
            const notifAt = a.notified_at ? `<div class="ax-num" style="font-size:0.74rem; color:var(--ax-text-muted); margin-top:2px;">${esc(a.notified_at)}</div>` : '';
            return `
                <tr>
                    <td class="ax-num"><strong>#${Number(a.id)}</strong><div style="font-size:0.74rem; color:var(--ax-text-muted);">${esc(a.created_at)}</div></td>
                    <td><span class="ax-code-chip">#${Number(a.product_num)}</span> <strong>${esc(a.product_name || '')}</strong></td>
                    <td>${esc(a.color)} / ${esc(a.size)}</td>
                    <td><span class="ax-badge ax-badge-neutral">${esc(a.contact_type)}</span></td>
                    <td class="ax-num">${esc(a.contact_value)}</td>
                    <td>${stBadge}${notifAt}</td>
                </tr>
            `;
        }).join('');
    } catch (err) {
        tbody.innerHTML = '<tr><td colspan="6" style="text-align:center; padding:24px; color:var(--ax-live);">재입고 알림 목록 조회 중 오류가 발생했습니다.</td></tr>';
    }
}

let adminAuditCurrentPage = 1;

function _formatOpsBytes(bytesVal) {
    const n = Number(bytesVal || 0);
    if (n < 1024) return `${n} B`;
    if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
    return `${(n / (1024 * 1024)).toFixed(2)} MB`;
}

async function loadAdminOpsPanel() {
    const hrsTextEl = document.getElementById('adminOpsCancelHoursText');
    const storeHrsEl = document.getElementById('asUnpaidCancelHours');
    if (hrsTextEl && storeHrsEl) {
        hrsTextEl.textContent = String(storeHrsEl.value || '72');
    }
    await Promise.all([
        loadAdminBackups(),
        loadAdminAuditLogs(adminAuditCurrentPage || 1),
        (async () => {
            try {
                const { ok, status, data } = await mallFetchJson('/api/admin/store-info');
                const res = { ok, status };
                if (res.ok && data.status === 'ok' && data.store_info && hrsTextEl) {
                    hrsTextEl.textContent = String(data.store_info.unpaid_cancel_hours ?? 72);
                }
            } catch (err) {}
        })()
    ]);
}

async function loadAdminBackups() {
    const tbody = document.getElementById('adminBackupsTbody');
    const badge = document.getElementById('adminBackupsCountBadge');
    const schedBadge = document.getElementById('adminOpsSchedulerBadge');
    if (!tbody) return;
    tbody.innerHTML = '<tr><td colspan="4" class="ax-ops-empty-cell">백업 목록을 불러오는 중...</td></tr>';
    try {
        const { ok, status, data } = await mallFetchJson('/api/admin/system/backups');
        const res = { ok, status };
        if (!res.ok || data.status !== 'ok') {
            tbody.innerHTML = '<tr><td colspan="4" class="ax-ops-error-cell">백업 목록 조회에 실패했습니다.</td></tr>';
            return;
        }
        if (schedBadge && data.scheduler) {
            const isRunning = Boolean(data.scheduler.running);
            const isEnabled = Boolean(data.scheduler.enabled);
            schedBadge.textContent = isRunning ? '자동 스케줄러 가동중' : (isEnabled ? '스케줄러 대기' : '수동/테스트 모드');
            schedBadge.className = 'ax-badge ' + (isRunning ? 'ax-badge-success' : 'ax-badge-indigo');
        }
        const backups = Array.isArray(data.backups) ? data.backups : [];
        if (badge) badge.textContent = `${backups.length}건`;
        if (backups.length === 0) {
            tbody.innerHTML = '<tr><td colspan="4" class="ax-ops-empty-cell">생성된 백업 파일이 없습니다.</td></tr>';
            return;
        }
        const esc = window.mallEscapeHtml;
        tbody.innerHTML = backups.map(b => {
            const fname = String(b.filename || '');
            const href = window.__mallUrl('/api/admin/system/backup/' + encodeURIComponent(fname));
            return `
                <tr>
                    <td><span class="ax-code-chip">${esc(fname)}</span></td>
                    <td class="ax-num">${esc(_formatOpsBytes(b.size_bytes ?? b.size))}</td>
                    <td class="ax-num">${esc(b.created_at || '-')}</td>
                    <td><a href="${href}" class="ax-btn ax-btn-secondary ax-btn-sm">다운로드</a></td>
                </tr>
            `;
        }).join('');
    } catch (err) {
        tbody.innerHTML = '<tr><td colspan="4" class="ax-ops-error-cell">백업 목록 조회 중 오류가 발생했습니다.</td></tr>';
    }
}

async function createAdminDbBackup() {
    const btn = document.getElementById('btnCreateDbBackup');
    if (btn) btn.disabled = true;
    try {
        const { ok, status, data } = await mallFetchJson('/api/admin/system/backup', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({})
        });
        const res = { ok, status };
        if (!res.ok || data.status !== 'ok') {
            alert((data && data.message) || 'DB 백업 생성에 실패했습니다.');
            return;
        }
        showMallToast(`백업 파일이 생성되었습니다: ${data.filename || ''}`);
        await Promise.all([loadAdminBackups(), loadAdminAuditLogs(1)]);
    } catch (err) {
        alert('DB 백업 생성 오류: ' + err.message);
    } finally {
        if (btn) btn.disabled = false;
    }
}

async function runAdminMaintenanceNow() {
    const btn = document.getElementById('btnRunMaintenanceNow');
    const resBox = document.getElementById('adminOpsMaintenanceResult');
    if (btn) btn.disabled = true;
    try {
        const { ok, status, data } = await mallFetchJson('/api/admin/system/run-maintenance', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({})
        });
        const res = { ok, status };
        if (!res.ok || data.status !== 'ok') {
            alert((data && data.message) || '유지보수 실행에 실패했습니다.');
            return;
        }
        const esc = window.mallEscapeHtml;
        const cCount = Number(data.cancelled_count || 0);
        const ordersList = Array.isArray(data.cancelled_orders) ? data.cancelled_orders : [];
        if (resBox) {
            resBox.classList.remove('ax-is-hidden');
            if (data.enabled === false) {
                resBox.innerHTML = '<strong>미입금 자동 취소가 비활성화되어 있습니다 (0시간 설정).</strong>';
            } else if (cCount > 0) {
                resBox.innerHTML = `<strong class="ax-num">자동 취소 완료: ${cCount}건</strong> (${esc(ordersList.join(', '))}) · 재고·쿠폰·적립금 복구 완료`;
            } else {
                resBox.innerHTML = `<strong class="ax-num">점검 완료: 기한 경과 미입금 주문 0건</strong> (기준: ${Number(data.expire_hours || 72)}시간)`;
            }
        }
        showMallToast(`유지보수 실행 완료 (자동 취소 ${cCount}건)`);
        await loadAdminAuditLogs(1);
    } catch (err) {
        alert('유지보수 실행 오류: ' + err.message);
    } finally {
        if (btn) btn.disabled = false;
    }
}

async function loadAdminAuditLogs(page = 1) {
    adminAuditCurrentPage = Math.max(1, Number(page || 1));
    const tbody = document.getElementById('adminAuditLogsTbody');
    const badge = document.getElementById('adminAuditTotalBadge');
    const pagNav = document.getElementById('adminAuditPagination');
    if (!tbody) return;

    const actionVal = document.getElementById('adminAuditActionFilter')?.value || 'ALL';
    const qVal = String(document.getElementById('adminAuditSearchInput')?.value || '').trim();
    const params = new URLSearchParams();
    params.set('page', String(adminAuditCurrentPage));
    params.set('per_page', '20');
    if (actionVal && actionVal !== 'ALL') params.set('action', actionVal);
    if (qVal) params.set('q', qVal);

    tbody.innerHTML = '<tr><td colspan="6" class="ax-ops-empty-cell">감사 로그를 불러오는 중...</td></tr>';
    try {
        const { ok, status, data } = await mallFetchJson('/api/admin/audit-logs?' + params.toString());
        const res = { ok, status };
        if (!res.ok || data.status !== 'ok') {
            tbody.innerHTML = '<tr><td colspan="6" class="ax-ops-error-cell">감사 로그 조회에 실패했습니다.</td></tr>';
            return;
        }
        const logs = Array.isArray(data.logs) ? data.logs : [];
        const totalCount = Number(data.total_count ?? logs.length);
        const curPage = Number(data.page || 1);
        const totalPages = Math.max(1, Number(data.total_pages || 1));
        if (badge) badge.textContent = `${totalCount.toLocaleString()}건`;

        if (logs.length === 0) {
            tbody.innerHTML = '<tr><td colspan="6" class="ax-ops-empty-cell">조건에 해당하는 감사 로그가 없습니다.</td></tr>';
        } else {
            const esc = window.mallEscapeHtml;
            tbody.innerHTML = logs.map(row => {
                const detailStr = typeof row.detail_json === 'string' ? row.detail_json : JSON.stringify(row.detail || {});
                return `
                    <tr>
                        <td class="ax-num">
                            <span class="ax-code-chip">#${Number(row.id)}</span>
                            <div class="ax-ops-helper-text">${esc(row.created_at || '')}</div>
                        </td>
                        <td>
                            <div><strong>${esc(row.admin_name || '-')}</strong></div>
                            <div class="ax-ops-helper-text">${esc(row.admin_email || '-')}</div>
                        </td>
                        <td><span class="ax-badge ax-badge-indigo">${esc(row.action || '')}</span></td>
                        <td>
                            <div>${esc(row.target_type || '-')}</div>
                            <div class="ax-num"><span class="ax-code-chip">${esc(row.target_id || '-')}</span></div>
                        </td>
                        <td class="ax-ops-detail-cell">${esc(detailStr)}</td>
                        <td class="ax-num">${esc(row.ip_address || '-')}</td>
                    </tr>
                `;
            }).join('');
        }

        if (pagNav) {
            if (totalPages <= 1) {
                pagNav.innerHTML = '';
            } else {
                const btns = [];
                const prevDisabled = curPage <= 1 ? ' is-disabled' : '';
                btns.push(`<button type="button" class="ax-page-btn${prevDisabled}" data-audit-page="${Math.max(1, curPage - 1)}" ${curPage <= 1 ? 'disabled' : ''}>이전</button>`);
                const startP = Math.max(1, curPage - 2);
                const endP = Math.min(totalPages, curPage + 2);
                for (let p = startP; p <= endP; p++) {
                    const actCls = p === curPage ? ' active' : '';
                    btns.push(`<button type="button" class="ax-page-btn${actCls}" data-audit-page="${p}">${p}</button>`);
                }
                const nextDisabled = curPage >= totalPages ? ' is-disabled' : '';
                btns.push(`<button type="button" class="ax-page-btn${nextDisabled}" data-audit-page="${Math.min(totalPages, curPage + 1)}" ${curPage >= totalPages ? 'disabled' : ''}>다음</button>`);
                pagNav.innerHTML = btns.join('');
            }
        }
    } catch (err) {
        tbody.innerHTML = '<tr><td colspan="6" class="ax-ops-error-cell">감사 로그 조회 중 오류가 발생했습니다.</td></tr>';
    }
}

const STORE_LOGO_ALLOWED_EXTS = new Set(['png', 'webp', 'jpg', 'jpeg']);
const STORE_LOGO_MAX_BYTES = 2 * 1024 * 1024;

function _syncStoreLogoDom(resolvedLogoUrl, rawLogoUrl, brandName) {
    const sectionEl = document.getElementById('adminStoreLogoSection');
    const previewImg = document.getElementById('asLogoPreviewImg');
    const fallbackEl = document.getElementById('asLogoPreviewFallback');
    const statusTextEl = document.getElementById('asLogoStatusText');
    const resetBtn = document.getElementById('btnResetStoreLogo');
    const safeResolved = window.mallSafeImageUrl(resolvedLogoUrl || '');
    const safeRaw = String(rawLogoUrl || '').trim();
    const brandLabel = String(
        brandName || document.getElementById('asBrandName')?.value || '골라방 LIVE'
    ).trim() || '골라방 LIVE';
    const defaultOgUrl = String(mallParseDataset(sectionEl, 'defaultOgUrl', '') || '').trim();

    if (previewImg) {
        if (safeResolved) {
            previewImg.src = safeResolved;
            previewImg.classList.remove('ax-is-hidden');
        } else {
            previewImg.removeAttribute('src');
            previewImg.classList.add('ax-is-hidden');
        }
    }
    if (fallbackEl) {
        fallbackEl.classList.toggle('ax-is-hidden', Boolean(safeResolved));
    }

    const headerBrand = document.querySelector('.ax-header .ax-brand') || document.querySelector('.ax-brand');
    if (headerBrand) {
        if (safeResolved) {
            const img = document.createElement('img');
            img.src = safeResolved;
            img.alt = brandLabel;
            img.className = 'ax-brand-logo-img';
            headerBrand.replaceChildren(img);
        } else {
            const mark = document.createElement('span');
            mark.className = 'ax-logo-mark';
            mark.textContent = 'G';
            const textWrap = document.createElement('span');
            textWrap.appendChild(document.createTextNode('골라방 '));
            const accent = document.createElement('span');
            accent.className = 'ax-brand-accent';
            accent.textContent = 'LIVE';
            textWrap.appendChild(accent);
            headerBrand.replaceChildren(mark, textWrap);
        }
    }

    const footerBrand = document.querySelector('.ax-footer-brand');
    if (footerBrand) {
        const oldMarkOrImg = footerBrand.querySelector('.ax-footer-logo-img, .ax-logo-mark');
        let nextNode;
        if (safeResolved) {
            nextNode = document.createElement('img');
            nextNode.src = safeResolved;
            nextNode.alt = brandLabel;
            nextNode.className = 'ax-footer-logo-img';
        } else {
            nextNode = document.createElement('span');
            nextNode.className = 'ax-logo-mark ax-footer-logo-mark';
            nextNode.textContent = 'G';
        }
        if (oldMarkOrImg) {
            oldMarkOrImg.replaceWith(nextNode);
        } else {
            footerBrand.insertBefore(nextNode, footerBrand.firstChild);
        }
    }

    if (document.head) {
        const iconLink = document.head.querySelector('link[rel="icon"]');
        if (safeResolved) {
            if (iconLink) {
                iconLink.setAttribute('href', safeResolved);
            } else {
                const newIcon = document.createElement('link');
                newIcon.setAttribute('rel', 'icon');
                newIcon.setAttribute('href', safeResolved);
                document.head.appendChild(newIcon);
            }
        } else if (iconLink) {
            iconLink.remove();
        }

        const ogImageMeta = document.head.querySelector('meta[property="og:image"]');
        if (ogImageMeta) {
            if (safeResolved) {
                const absOg = /^https?:\/\//i.test(safeResolved)
                    ? safeResolved
                    : (window.location.origin + safeResolved);
                ogImageMeta.setAttribute('content', absOg);
            } else if (defaultOgUrl) {
                ogImageMeta.setAttribute('content', defaultOgUrl);
            } else {
                const slug = String(window.MALL_TENANT_SLUG || '').trim();
                const fallbackPath = slug ? `/${slug}/mall/static/og-default.png` : '/static/og-default.png';
                ogImageMeta.setAttribute('content', window.location.origin + fallbackPath);
            }
        }
    }

    if (sectionEl) {
        sectionEl.dataset.logoUrl = JSON.stringify(safeResolved || '');
        sectionEl.dataset.rawLogoUrl = JSON.stringify(safeRaw || '');
    }
    if (resetBtn) {
        resetBtn.disabled = !safeResolved;
    }
    if (statusTextEl) {
        statusTextEl.textContent = safeResolved
            ? `커스텀 브랜드 로고가 적용되어 있습니다. (${safeRaw || safeResolved})`
            : '현재 기본 브랜드 마크(골라방 LIVE)가 적용되어 있습니다.';
    }
}

function initAdminStoreLogoSettings() {
    const sectionEl = document.getElementById('adminStoreLogoSection');
    const fileInput = document.getElementById('asLogoFileInput');
    const uploadBtn = document.getElementById('btnUploadStoreLogo');
    const resetBtn = document.getElementById('btnResetStoreLogo');
    if (!sectionEl) return;

    const initialLogoUrl = String(mallParseDataset(sectionEl, 'logoUrl', '') || '').trim();
    if (resetBtn) {
        resetBtn.disabled = !initialLogoUrl;
    }

    if (uploadBtn && fileInput) {
        uploadBtn.addEventListener('click', () => {
            fileInput.click();
        });
    }

    if (fileInput) {
        fileInput.addEventListener('change', async () => {
            const file = fileInput.files && fileInput.files[0];
            if (!file) return;

            const fileName = String(file.name || '');
            const ext = fileName.includes('.') ? fileName.split('.').pop().toLowerCase() : '';
            if (!STORE_LOGO_ALLOWED_EXTS.has(ext)) {
                alert('PNG, WebP, JPG 형식의 이미지 파일만 업로드할 수 있습니다.');
                fileInput.value = '';
                return;
            }
            if (Number(file.size || 0) > STORE_LOGO_MAX_BYTES) {
                alert('브랜드 로고 파일 크기는 2MB 이하여야 합니다.');
                fileInput.value = '';
                return;
            }

            if (uploadBtn) uploadBtn.disabled = true;
            if (resetBtn) resetBtn.disabled = true;
            const fd = new FormData();
            fd.append('logo', file);
            try {
                const { ok, data } = await mallFetchJson('/api/admin/store-info/logo', {
                    method: 'POST',
                    body: fd
                });
                if (!ok || !data || data.status !== 'ok') {
                    alert((data && data.message) || '브랜드 로고 업로드에 실패했습니다.');
                    return;
                }
                const nextResolved = data.resolved_logo_url || data.logo_url || '';
                const nextRaw = data.logo_url || '';
                _syncStoreLogoDom(nextResolved, nextRaw, data.store_info && data.store_info.brand_name);
                showMallToast('브랜드 로고가 업로드되어 즉시 반영되었습니다.');
            } catch (err) {
                alert('브랜드 로고 업로드 오류: ' + err.message);
            } finally {
                fileInput.value = '';
                if (uploadBtn) uploadBtn.disabled = false;
                if (resetBtn) {
                    const curLogoUrl = String(mallParseDataset(sectionEl, 'logoUrl', '') || '').trim();
                    resetBtn.disabled = !curLogoUrl;
                }
            }
        });
    }

    if (resetBtn) {
        resetBtn.addEventListener('click', async () => {
            if (uploadBtn) uploadBtn.disabled = true;
            resetBtn.disabled = true;
            try {
                const { ok, data } = await mallFetchJson('/api/admin/store-info/logo', {
                    method: 'DELETE'
                });
                if (!ok || !data || data.status !== 'ok') {
                    alert((data && data.message) || '기본 로고 초기화에 실패했습니다.');
                    return;
                }
                _syncStoreLogoDom('', '', data.store_info && data.store_info.brand_name);
                showMallToast('기본 브랜드 로고로 초기화되었습니다.');
            } catch (err) {
                alert('기본 로고 초기화 오류: ' + err.message);
            } finally {
                if (uploadBtn) uploadBtn.disabled = false;
                const curLogoUrl = String(mallParseDataset(sectionEl, 'logoUrl', '') || '').trim();
                resetBtn.disabled = !curLogoUrl;
            }
        });
    }
}

document.addEventListener('keydown', (ev) => {
    if (ev.key === 'Escape') {
        closeAdminProductModal();
    }
});

document.addEventListener('DOMContentLoaded', () => {
    document.getElementById('adminTabCs')?.addEventListener('click', () => switchAdminTab('cs'));
    document.getElementById('adminTabReviews')?.addEventListener('click', () => switchAdminTab('reviews'));
    document.getElementById('adminTabPromos')?.addEventListener('click', () => switchAdminTab('promos'));
    document.getElementById('adminTabRestock')?.addEventListener('click', () => switchAdminTab('restock'));
    document.getElementById('adminTabNotifications')?.addEventListener('click', () => switchAdminTab('notifications'));
    document.getElementById('adminTabOps')?.addEventListener('click', () => switchAdminTab('ops'));
    document.getElementById('btnRefreshAdminOps')?.addEventListener('click', loadAdminOpsPanel);
    document.getElementById('btnRunMaintenanceNow')?.addEventListener('click', runAdminMaintenanceNow);
    document.getElementById('btnCreateDbBackup')?.addEventListener('click', createAdminDbBackup);
    document.getElementById('btnAdminAuditSearch')?.addEventListener('click', () => loadAdminAuditLogs(1));
    document.getElementById('adminAuditActionFilter')?.addEventListener('change', () => loadAdminAuditLogs(1));
    let auditSearchTimer = null;
    document.getElementById('adminAuditSearchInput')?.addEventListener('input', () => {
        clearTimeout(auditSearchTimer);
        auditSearchTimer = setTimeout(() => loadAdminAuditLogs(1), 200);
    });
    document.getElementById('adminAuditSearchInput')?.addEventListener('keydown', (ev) => {
        if (ev.key === 'Enter') {
            ev.preventDefault();
            loadAdminAuditLogs(1);
        }
    });
    document.getElementById('adminAuditPagination')?.addEventListener('click', (ev) => {
        const btn = ev.target.closest('.ax-page-btn[data-audit-page]');
        if (!btn || btn.disabled) return;
        loadAdminAuditLogs(Number(btn.dataset.auditPage || 1));
    });
    document.getElementById('btnRefreshAdminRestock')?.addEventListener('click', loadAdminRestockAlerts);
    document.getElementById('adminRestockStatusFilter')?.addEventListener('change', loadAdminRestockAlerts);
    let restockSearchTimer = null;
    document.getElementById('adminRestockSearchInput')?.addEventListener('input', () => {
        clearTimeout(restockSearchTimer);
        restockSearchTimer = setTimeout(loadAdminRestockAlerts, 180);
    });

    document.getElementById('btnRefreshAdminReviews')?.addEventListener('click', loadAdminReviews);
    document.getElementById('adminReviewVisFilter')?.addEventListener('change', loadAdminReviews);
    let reviewSearchTimer = null;
    document.getElementById('adminReviewSearchInput')?.addEventListener('input', () => {
        clearTimeout(reviewSearchTimer);
        reviewSearchTimer = setTimeout(loadAdminReviews, 180);
    });
    document.getElementById('adminReviewsList')?.addEventListener('click', async (ev) => {
        try {
            const replyBtn = ev.target.closest('.js-admin-review-reply-btn');
            if (replyBtn) {
                const rid = Number(replyBtn.dataset.reviewId);
                const inp = document.querySelector(`.js-admin-review-reply-input[data-review-id="${rid}"]`);
                const admin_reply = inp ? inp.value.trim() : '';
                const { ok, status, data } = await mallFetchJson('/api/admin/reviews/moderate', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ review_id: rid, action: 'reply', admin_reply })
                });
                const res = { ok, status };
                if (!res.ok || data.status !== 'ok') {
                    alert((data && data.message) || '판매자 답글 저장 실패');
                    return;
                }
                showMallToast('판매자 답글이 저장되었습니다.');
                await loadAdminReviews();
                return;
            }
            const toggleBtn = ev.target.closest('.js-admin-review-toggle-btn');
            if (toggleBtn) {
                const rid = Number(toggleBtn.dataset.reviewId);
                const act = toggleBtn.dataset.action || 'hide';
                const { ok, status, data } = await mallFetchJson('/api/admin/reviews/moderate', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ review_id: rid, action: act, is_hidden: act === 'hide' })
                });
                const res = { ok, status };
                if (!res.ok || data.status !== 'ok') {
                    alert((data && data.message) || '리뷰 노출 상태 변경 실패');
                    return;
                }
                showMallToast(act === 'hide' ? '리뷰를 숨김 처리했습니다.' : '리뷰 숨김을 해제했습니다.');
                await loadAdminReviews();
                return;
            }
            const delBtn = ev.target.closest('.js-admin-review-delete-btn');
            if (delBtn) {
                if (!confirm('이 리뷰를 영구 삭제하시겠습니까?')) return;
                const rid = Number(delBtn.dataset.reviewId);
                const { ok, status, data } = await mallFetchJson('/api/admin/reviews/moderate', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ review_id: rid, action: 'delete', is_deleted: true })
                });
                const res = { ok, status };
                if (res.ok) {
                    showMallToast('리뷰가 삭제되었습니다.');
                    await loadAdminReviews();
                } else {
                    alert((data && data.message) || '리뷰 삭제 실패');
                }
            }
        } catch (err) {
            alert('리뷰 처리 오류: ' + err.message);
        }
    });

    document.getElementById('btnAdminCouponReset')?.addEventListener('click', resetAdminCouponForm);
    document.getElementById('adminCouponForm')?.addEventListener('submit', async (ev) => {
        ev.preventDefault();
        const payload = {
            id: Number(document.getElementById('acCouponId')?.value || 0),
            code: document.getElementById('acCode')?.value.trim().toUpperCase() || '',
            name: document.getElementById('acName')?.value.trim() || '',
            discount_type: document.getElementById('acDiscountType')?.value || 'FIXED',
            discount_value: Number(document.getElementById('acDiscountValue')?.value || 0),
            max_discount_amount: Number(document.getElementById('acMaxDiscount')?.value || 0),
            min_order_amount: Number(document.getElementById('acMinOrder')?.value || 0),
            usage_limit: Number(document.getElementById('acUsageLimit')?.value || 0),
            start_at: document.getElementById('acStartAt')?.value.trim() || '',
            end_at: document.getElementById('acEndAt')?.value.trim() || '',
            live_only: Boolean(document.getElementById('acLiveOnly')?.checked),
            is_welcome_auto: Boolean(document.getElementById('acWelcomeAuto')?.checked),
            is_active: Boolean(document.getElementById('acIsActive')?.checked)
        };
        try {
            const { ok, status, data } = await mallFetchJson('/api/admin/coupons/save', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload)
            });
            const res = { ok, status };
            if (!res.ok || data.status !== 'ok') {
                alert((data && data.message) || '쿠폰 저장에 실패했습니다.');
                return;
            }
            resetAdminCouponForm();
            adminCouponsList = data.coupons || [];
            renderAdminCoupons();
            showMallToast('쿠폰이 저장되었습니다.');
        } catch (err) {
            alert('쿠폰 저장 오류: ' + err.message);
        }
    });
    document.getElementById('adminCouponsTbody')?.addEventListener('click', async (ev) => {
        const editBtn = ev.target.closest('.js-admin-coupon-edit');
        if (editBtn) {
            const cid = Number(editBtn.dataset.couponId);
            const found = adminCouponsList.find(c => Number(c.id) === cid);
            if (found) {
                document.getElementById('acCouponId').value = String(found.id);
                document.getElementById('acCode').value = found.code || '';
                document.getElementById('acName').value = found.name || '';
                document.getElementById('acDiscountType').value = found.discount_type || 'FIXED';
                document.getElementById('acDiscountValue').value = String(found.discount_value || 0);
                document.getElementById('acMaxDiscount').value = String(found.max_discount || 0);
                document.getElementById('acMinOrder').value = String(found.min_order_amount || 0);
                document.getElementById('acUsageLimit').value = String(found.usage_limit || 0);
                document.getElementById('acStartAt').value = found.start_at || '';
                document.getElementById('acEndAt').value = found.end_at || '';
                document.getElementById('acLiveOnly').checked = Boolean(found.live_only);
                document.getElementById('acWelcomeAuto').checked = Boolean(found.is_welcome_auto);
                document.getElementById('acIsActive').checked = Boolean(found.is_active);
            }
            return;
        }
        const delBtn = ev.target.closest('.js-admin-coupon-del');
        if (delBtn) {
            if (!confirm('선택한 쿠폰을 삭제하시겠습니까?')) return;
            const cid = Number(delBtn.dataset.couponId);
            try {
                const { ok, status, data } = await mallFetchJson('/api/admin/coupons/delete', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ id: cid })
                });
                const res = { ok, status };
                if (res.ok && data.status === 'ok') {
                    adminCouponsList = data.coupons || [];
                    renderAdminCoupons();
                    showMallToast('쿠폰이 삭제되었습니다.');
                } else {
                    alert((data && data.message) || '쿠폰 삭제 실패');
                }
            } catch (err) {
                alert('쿠폰 삭제 오류: ' + err.message);
            }
        }
    });
    document.querySelectorAll('.js-admin-cs-subtab').forEach(btn => {
        btn.addEventListener('click', () => switchAdminCsSubtab(btn.dataset.csSubtab));
    });
    document.getElementById('btnRefreshAdminCs')?.addEventListener('click', loadAdminCsData);
    document.getElementById('adminQnaStatusFilter')?.addEventListener('change', loadAdminQna);
    document.getElementById('adminInquiryStatusFilter')?.addEventListener('change', loadAdminInquiries);

    document.getElementById('adminQnaList')?.addEventListener('click', async (ev) => {
        try {
            const ansBtn = ev.target.closest('.js-admin-qna-answer-btn');
            if (ansBtn) {
                const qid = Number(ansBtn.dataset.qnaId);
                const inp = document.querySelector(`.js-admin-qna-answer-input[data-qna-id="${qid}"]`);
                const answer_content = inp ? inp.value.trim() : '';
                const { ok, status, data } = await mallFetchJson('/api/admin/qna/answer', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ qna_id: qid, answer_content })
                });
                const res = { ok, status };
                if (!res.ok || data.status !== 'ok') {
                    alert((data && data.message) || 'Q&A 답변 등록 실패');
                    return;
                }
                showMallToast('Q&A 답변이 저장되었습니다.');
                await loadAdminQna();
                return;
            }
            const delBtn = ev.target.closest('.js-admin-qna-del');
            if (delBtn) {
                const qid = Number(delBtn.dataset.qnaId);
                const { ok, status, data } = await mallFetchJson('/api/admin/qna/delete', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ qna_id: qid })
                });
                const res = { ok, status };
                if (res.ok) {
                    showMallToast('Q&A 글이 삭제되었습니다.');
                    await loadAdminQna();
                } else {
                    alert((data && data.message) || 'Q&A 삭제 실패');
                }
            }
        } catch (err) {
            alert('Q&A 처리 오류: ' + err.message);
        }
    });

    document.getElementById('adminInquiriesList')?.addEventListener('click', async (ev) => {
        const ansBtn = ev.target.closest('.js-admin-inq-answer-btn');
        if (!ansBtn) return;
        const iid = Number(ansBtn.dataset.inquiryId);
        const inp = document.querySelector(`.js-admin-inq-answer-input[data-inquiry-id="${iid}"]`);
        const answer_content = inp ? inp.value.trim() : '';
        try {
            const { ok, status, data } = await mallFetchJson('/api/admin/inquiries/answer', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ inquiry_id: iid, answer_content, status: '답변완료' })
            });
            const res = { ok, status };
            if (!res.ok || data.status !== 'ok') {
                alert((data && data.message) || '1:1 문의 답변 실패');
                return;
            }
            showMallToast('1:1 문의 답변이 저장되었습니다.');
            await loadAdminInquiries();
        } catch (err) {
            alert('1:1 문의 답변 오류: ' + err.message);
        }
    });

    document.getElementById('btnAdminNoticeReset')?.addEventListener('click', () => {
        document.getElementById('adminNoticeId').value = '0';
        document.getElementById('adminNoticeTitle').value = '';
        document.getElementById('adminNoticeContent').value = '';
        document.getElementById('adminNoticePinned').checked = false;
    });

    document.getElementById('adminNoticeForm')?.addEventListener('submit', async (ev) => {
        ev.preventDefault();
        const payload = {
            id: Number(document.getElementById('adminNoticeId')?.value || 0),
            title: document.getElementById('adminNoticeTitle')?.value.trim() || '',
            content: document.getElementById('adminNoticeContent')?.value.trim() || '',
            is_pinned: Boolean(document.getElementById('adminNoticePinned')?.checked)
        };
        try {
            const { ok, status, data } = await mallFetchJson('/api/admin/notices/save', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload)
            });
            const res = { ok, status };
            if (!res.ok || data.status !== 'ok') {
                alert((data && data.message) || '공지사항 저장 실패');
                return;
            }
            document.getElementById('btnAdminNoticeReset')?.click();
            showMallToast('공지사항이 저장되었습니다.');
            await loadAdminNotices();
        } catch (err) {
            alert('공지사항 저장 오류: ' + err.message);
        }
    });

    document.getElementById('adminNoticesTbody')?.addEventListener('click', async (ev) => {
        const editBtn = ev.target.closest('.js-admin-notice-edit');
        if (editBtn) {
            const nid = Number(editBtn.dataset.noticeId);
            const found = adminNoticesList.find(n => Number(n.id) === nid);
            if (found) {
                document.getElementById('adminNoticeId').value = String(found.id);
                document.getElementById('adminNoticeTitle').value = found.title || '';
                document.getElementById('adminNoticeContent').value = found.content || '';
                document.getElementById('adminNoticePinned').checked = Boolean(found.is_pinned);
            }
            return;
        }
        const delBtn = ev.target.closest('.js-admin-notice-del');
        if (delBtn) {
            const nid = Number(delBtn.dataset.noticeId);
            try {
                const { ok, status, data } = await mallFetchJson('/api/admin/notices/delete', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ notice_id: nid })
                });
                const res = { ok, status };
                if (res.ok) {
                    showMallToast('공지사항이 삭제되었습니다.');
                    await loadAdminNotices();
                } else {
                    alert((data && data.message) || '공지사항 삭제 실패');
                }
            } catch (err) {
                alert('공지사항 삭제 오류: ' + err.message);
            }
        }
    });

    document.getElementById('btnAdminFaqReset')?.addEventListener('click', () => {
        document.getElementById('adminFaqId').value = '0';
        document.getElementById('adminFaqCategory').value = '주문/결제';
        document.getElementById('adminFaqSortOrder').value = '10';
        document.getElementById('adminFaqQuestion').value = '';
        document.getElementById('adminFaqAnswer').value = '';
        document.getElementById('adminFaqActive').checked = true;
    });

    document.getElementById('adminFaqForm')?.addEventListener('submit', async (ev) => {
        ev.preventDefault();
        const payload = {
            id: Number(document.getElementById('adminFaqId')?.value || 0),
            category: document.getElementById('adminFaqCategory')?.value || '주문/결제',
            sort_order: Number(document.getElementById('adminFaqSortOrder')?.value || 10),
            question: document.getElementById('adminFaqQuestion')?.value.trim() || '',
            answer: document.getElementById('adminFaqAnswer')?.value.trim() || '',
            is_active: Boolean(document.getElementById('adminFaqActive')?.checked)
        };
        try {
            const { ok, status, data } = await mallFetchJson('/api/admin/faqs/save', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload)
            });
            const res = { ok, status };
            if (!res.ok || data.status !== 'ok') {
                alert((data && data.message) || 'FAQ 저장 실패');
                return;
            }
            document.getElementById('btnAdminFaqReset')?.click();
            showMallToast('FAQ가 저장되었습니다.');
            await loadAdminFaqs();
        } catch (err) {
            alert('FAQ 저장 오류: ' + err.message);
        }
    });

    document.getElementById('adminFaqsTbody')?.addEventListener('click', async (ev) => {
        const editBtn = ev.target.closest('.js-admin-faq-edit');
        if (editBtn) {
            const fid = Number(editBtn.dataset.faqId);
            const found = adminFaqsList.find(f => Number(f.id) === fid);
            if (found) {
                document.getElementById('adminFaqId').value = String(found.id);
                document.getElementById('adminFaqCategory').value = found.category || '주문/결제';
                document.getElementById('adminFaqSortOrder').value = String(found.sort_order || 10);
                document.getElementById('adminFaqQuestion').value = found.question || '';
                document.getElementById('adminFaqAnswer').value = found.answer || '';
                document.getElementById('adminFaqActive').checked = Boolean(found.is_active);
            }
            return;
        }
        const delBtn = ev.target.closest('.js-admin-faq-del');
        if (delBtn) {
            const fid = Number(delBtn.dataset.faqId);
            try {
                const { ok, status, data } = await mallFetchJson('/api/admin/faqs/delete', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ faq_id: fid })
                });
                const res = { ok, status };
                if (res.ok) {
                    showMallToast('FAQ가 삭제되었습니다.');
                    await loadAdminFaqs();
                } else {
                    alert((data && data.message) || 'FAQ 삭제 실패');
                }
            } catch (err) {
                alert('FAQ 삭제 오류: ' + err.message);
            }
        }
    });

    document.getElementById('btnRefreshAdminNotifications')?.addEventListener('click', loadAdminNotificationLogs);
    document.getElementById('adminNotifyEventFilter')?.addEventListener('change', loadAdminNotificationLogs);
    document.getElementById('adminNotifyChannelFilter')?.addEventListener('change', loadAdminNotificationLogs);
    document.getElementById('adminNotifyStatusFilter')?.addEventListener('change', loadAdminNotificationLogs);
    let notifyTimer = null;
    document.getElementById('adminNotifySearchInput')?.addEventListener('input', () => {
        clearTimeout(notifyTimer);
        notifyTimer = setTimeout(loadAdminNotificationLogs, 180);
    });

    const modal = document.getElementById('adminProductModal');
    if (modal && modal.parentElement !== document.body) {
        document.body.appendChild(modal);
    }
    rebuildCategoryLabelsMap();
    populateCategorySelects();
    populateSupplierSelects();
    document.getElementById('catNewParent')?.addEventListener('change', updateCategoryDepthHint);
    document.getElementById('apCatL1')?.addEventListener('change', () => populateAdminProductCatL2('', ''));
    document.getElementById('apCatL2')?.addEventListener('change', () => populateAdminProductCatL3(''));
    document.getElementById('apCatL3')?.addEventListener('change', syncAdminProductCategoryValue);
    const settlePaidEl = document.getElementById('settlePaidAt');
    if (settlePaidEl && !settlePaidEl.value) {
        settlePaidEl.value = _formatIsoLocalDate(new Date());
    }
    document.getElementById('btnImportTrackingCsv')?.addEventListener('click', () => {
        document.getElementById('adminTrackingCsvInput')?.click();
    });
    document.getElementById('adminTrackingCsvInput')?.addEventListener('change', async (ev) => {
        const file = ev.target && ev.target.files && ev.target.files[0];
        if (file) {
            await uploadTrackingCsvFile(file);
        }
        ev.target.value = '';
    });
    document.getElementById('btnRefreshAdminMembers')?.addEventListener('click', loadAdminUsers);
    document.getElementById('adminMemberStatusFilter')?.addEventListener('change', loadAdminUsers);
    let memberSearchTimer = null;
    document.getElementById('adminMemberSearchInput')?.addEventListener('input', () => {
        clearTimeout(memberSearchTimer);
        memberSearchTimer = setTimeout(loadAdminUsers, 180);
    });
    document.getElementById('adminMembersTbody')?.addEventListener('click', (ev) => {
        const btn = ev.target.closest('.js-admin-user-status-btn');
        if (!btn) return;
        toggleAdminUserStatus(Number(btn.dataset.userId), Number(btn.dataset.nextActive));
    });
    renderAdminCategoriesTable();
    renderAdminProductsList();
    renderAdminOrdersPanel();
    renderAdminClaimsPanel();
    renderAdminBannersList();
    initAdminStoreLogoSettings();
    const hqModal = document.getElementById('hqCatalogModal');
    if (hqModal && hqModal.parentElement !== document.body) {
        document.body.appendChild(hqModal);
    }
    if (isTenantMall) {
        renderTenantHqBankLine();
        loadTenantSettlements();
    } else if (document.getElementById('adminTabHqDispatches')) {
        loadHqDispatches();
    }
});

// ==============================================================================
// 🔗 본사 상품 가져오기 · 진열 토글 · 분양몰 발주/송장 · 본사 입금 정산
// ==============================================================================

function _settlementBadgeHtml(status) {
    const st = String(status || '미입금');
    if (st === '입금확인') return '<span class="ax-badge ax-badge-success">입금확인</span>';
    if (st === '입금요청') return '<span class="ax-badge ax-badge-warning">입금 확인 대기</span>';
    if (st === '정산취소') return '<span class="ax-badge ax-badge-neutral">정산취소</span>';
    return '<span class="ax-badge ax-badge-danger">미입금</span>';
}

async function toggleAdminProductVisibility(productId, isVisible) {
    try {
        const { ok, data } = await mallFetchJson('/api/admin/products/toggle-visibility', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ id: productId, is_visible: Boolean(isVisible) })
        });
        if (!ok || !data || data.status !== 'ok') {
            alert((data && data.message) || '진열 상태 변경 실패');
            return;
        }
        const updated = data.product;
        if (updated) {
            const idx = adminProducts.findIndex(p => Number(p.id) === Number(updated.id));
            if (idx >= 0) adminProducts[idx] = updated;
        }
        renderAdminProductsList();
        showMallToast(isVisible ? '쇼핑몰·라이브몰·OBS에 진열되었습니다.' : '쇼핑몰·라이브몰·OBS에서 숨김 처리되었습니다.');
    } catch (err) {
        alert('진열 상태 변경 오류: ' + err.message);
    }
}

const HQ_CATALOG_PER_PAGE = 20;
let hqCatalogPage = 0;
let hqCatalogTotalCount = 0;
let hqCatalogHasMore = false;
let hqCatalogLoading = false;
let hqCatalogRequestSeq = 0;
let hqCatalogObserver = null;
const hqCatalogDraftMap = new Map();

let _hqCatalogSearchTimer = null;
function debouncedLoadHqCatalog() {
    clearTimeout(_hqCatalogSearchTimer);
    _hqCatalogSearchTimer = setTimeout(() => loadHqCatalog({ reset: true }), 180);
}

function setupHqCatalogInfiniteScroll() {
    const scrollRoot = document.getElementById('hqCatalogScrollContainer');
    const sentinel = document.getElementById('hqCatalogScrollSentinel');
    if (hqCatalogObserver) {
        hqCatalogObserver.disconnect();
        hqCatalogObserver = null;
    }
    if (!scrollRoot || !sentinel) return;
    if (typeof IntersectionObserver === 'function') {
        hqCatalogObserver = new IntersectionObserver((entries) => {
            if (entries.some(e => e.isIntersecting) && hqCatalogHasMore && !hqCatalogLoading) {
                loadHqCatalog({ reset: false });
            }
        }, { root: scrollRoot, rootMargin: '120px' });
        hqCatalogObserver.observe(sentinel);
    } else if (!scrollRoot.dataset.hqScrollBound) {
        scrollRoot.dataset.hqScrollBound = '1';
        scrollRoot.addEventListener('scroll', () => {
            if (hqCatalogHasMore && !hqCatalogLoading && scrollRoot.scrollTop + scrollRoot.clientHeight >= scrollRoot.scrollHeight - 120) {
                loadHqCatalog({ reset: false });
            }
        });
    }
}

function openHqCatalogModal() {
    const modal = document.getElementById('hqCatalogModal');
    if (!modal) return;
    hqCatalogDraftMap.clear();
    modal.classList.add('is-open');
    setupHqCatalogInfiniteScroll();
    loadHqCatalog({ reset: true });
}

function closeHqCatalogModal() {
    const modal = document.getElementById('hqCatalogModal');
    if (modal) modal.classList.remove('is-open');
    if (hqCatalogObserver) {
        hqCatalogObserver.disconnect();
        hqCatalogObserver = null;
    }
}

function _renderHqCatalogLoadStatus() {
    const statusEl = document.getElementById('hqCatalogLoadStatus');
    if (!statusEl) return;
    if (hqCatalogLoading) {
        statusEl.textContent = hqCatalogItems.length > 0
            ? `다음 ${HQ_CATALOG_PER_PAGE}개 상품을 불러오는 중...`
            : '본사 상품 목록을 불러오는 중...';
        return;
    }
    if (hqCatalogHasMore) {
        statusEl.innerHTML = `<button type="button" class="ax-btn ax-btn-secondary ax-btn-sm" onclick="loadHqCatalog({ reset: false })">${HQ_CATALOG_PER_PAGE}개 더 불러오기 (${hqCatalogItems.length} / ${hqCatalogTotalCount})</button>`;
        return;
    }
    if (hqCatalogTotalCount > 0) {
        statusEl.textContent = `전체 ${hqCatalogTotalCount}개 상품을 모두 불러왔습니다.`;
        return;
    }
    statusEl.textContent = '';
}

async function loadHqCatalog(opts = { reset: true }) {
    const reset = !(opts && opts.reset === false);
    const listEl = document.getElementById('hqCatalogList');
    const scrollRoot = document.getElementById('hqCatalogScrollContainer');
    if (!reset && (hqCatalogLoading || !hqCatalogHasMore)) return;

    if (reset) {
        hqCatalogPage = 0;
        hqCatalogHasMore = true;
        hqCatalogTotalCount = 0;
        hqCatalogItems = [];
        if (listEl) listEl.innerHTML = '';
        if (scrollRoot) scrollRoot.scrollTop = 0;
        updateHqCatalogSelectedCount();
    }

    const nextPage = hqCatalogPage + 1;
    const reqSeq = ++hqCatalogRequestSeq;
    hqCatalogLoading = true;
    _renderHqCatalogLoadStatus();

    const q = String(document.getElementById('hqCatalogSearchInput')?.value || '').trim();
    const cat = String(document.getElementById('hqCatFilter')?.value || 'ALL');
    const onlyUn = document.getElementById('hqOnlyUnimportedCheck')?.checked ? '1' : '0';
    const params = new URLSearchParams({
        q,
        category: cat,
        only_unimported: onlyUn,
        page: String(nextPage),
        per_page: String(HQ_CATALOG_PER_PAGE)
    });
    try {
        const { ok, data } = await mallFetchJson(`/api/admin/hq-catalog?${params.toString()}`);
        if (reqSeq !== hqCatalogRequestSeq) return;
        if (!ok || !data || data.status !== 'ok') {
            if (reset && listEl) {
                listEl.innerHTML = `<div class="ax-detail-empty-box">${window.mallEscapeHtml((data && data.message) || '본사 상품 조회 실패')}</div>`;
            }
            hqCatalogHasMore = false;
            return;
        }
        const incoming = Array.isArray(data.products) ? data.products : [];
        if (Array.isArray(data.categories) && data.categories.length > 0 && hqCatalogCategories.length === 0) {
            hqCatalogCategories = data.categories;
            const catSel = document.getElementById('hqCatFilter');
            if (catSel) {
                catSel.innerHTML = '<option value="ALL">전체 카테고리</option>' + hqCatalogCategories.map(c =>
                    `<option value="${window.mallEscapeHtml(c.code)}">${window.mallEscapeHtml(c.name)}</option>`
                ).join('');
            }
        }
        hqCatalogPage = Number(data.page || nextPage);
        hqCatalogTotalCount = Number(data.total_count ?? (hqCatalogItems.length + incoming.length));
        hqCatalogHasMore = Boolean(data.has_more);

        const existingIds = new Set(hqCatalogItems.map(x => Number(x.hq_product_id)));
        const newItems = incoming.filter(p => !existingIds.has(Number(p.hq_product_id)));
        hqCatalogItems = hqCatalogItems.concat(newItems);
        appendHqCatalogCards(newItems, reset);
        updateHqCatalogSelectedCount();
    } catch (err) {
        if (reqSeq !== hqCatalogRequestSeq) return;
        if (reset && listEl) {
            listEl.innerHTML = `<div class="ax-detail-empty-box">조회 오류: ${window.mallEscapeHtml(err.message)}</div>`;
        }
        hqCatalogHasMore = false;
    } finally {
        if (reqSeq === hqCatalogRequestSeq) {
            hqCatalogLoading = false;
            _renderHqCatalogLoadStatus();
        }
    }
}

function _ensureHqDraftEntry(hqPid, defaults = {}) {
    const pid = Number(hqPid);
    if (!hqCatalogDraftMap.has(pid)) {
        hqCatalogDraftMap.set(pid, {
            selected: false,
            price: defaults.price !== undefined && defaults.price !== null ? String(defaults.price) : '',
            live_price: defaults.live_price !== undefined && defaults.live_price !== null ? String(defaults.live_price) : '',
            category: String(defaults.category || '').trim()
        });
    }
    return hqCatalogDraftMap.get(pid);
}

function onHqCatalogCheckChange(hqPid, checked) {
    const card = document.querySelector(`.ax-sourcing-cat-card[data-hq-pid="${Number(hqPid)}"]`);
    const entry = _ensureHqDraftEntry(hqPid, {
        price: card?.querySelector('.js-hq-price')?.value ?? '',
        live_price: card?.querySelector('.js-hq-live-price')?.value ?? '',
        category: card?.querySelector('.js-hq-category')?.value || ''
    });
    entry.selected = Boolean(checked);
    updateHqCatalogSelectedCount();
}

function onHqCatalogInputChange(hqPid) {
    const card = document.querySelector(`.ax-sourcing-cat-card[data-hq-pid="${Number(hqPid)}"]`);
    if (!card) return;
    const entry = _ensureHqDraftEntry(hqPid);
    entry.price = String(card.querySelector('.js-hq-price')?.value ?? '').trim();
    entry.live_price = String(card.querySelector('.js-hq-live-price')?.value ?? '').trim();
    entry.category = String(card.querySelector('.js-hq-category')?.value || '').trim();
    updateHqCatalogMargin(hqPid);
}

function updateHqCatalogMargin(hqPid) {
    const card = document.querySelector(`.ax-sourcing-cat-card[data-hq-pid="${Number(hqPid)}"]`);
    if (!card) return;
    const supply = Number(card.dataset.supplyPrice || 0);
    const sellRaw = String(card.querySelector('.js-hq-price')?.value ?? '').trim();
    const liveRaw = String(card.querySelector('.js-hq-live-price')?.value ?? '').trim();
    const marginEl = card.querySelector('.js-hq-margin-preview');
    if (!marginEl) return;
    if (!sellRaw && !liveRaw) {
        marginEl.textContent = '판매가·라이브가 입력 시 마진 표시';
        return;
    }
    const sellPart = sellRaw !== '' ? `쇼핑몰 ${(Number(sellRaw) - supply).toLocaleString()}원` : '쇼핑몰 -';
    const livePart = liveRaw !== '' ? `LIVE ${(Number(liveRaw) - supply).toLocaleString()}원` : 'LIVE -';
    marginEl.textContent = `마진 ${sellPart} / ${livePart}`;
}

function updateHqCatalogSelectedCount() {
    let selectedCnt = 0;
    hqCatalogDraftMap.forEach((v) => {
        if (v && v.selected) selectedCnt += 1;
    });
    const el = document.getElementById('hqCatalogSelectedCount');
    if (el) el.textContent = `선택 ${selectedCnt}개`;
    const loadedEl = document.getElementById('hqCatalogLoadedCount');
    if (loadedEl) loadedEl.textContent = `표시 ${hqCatalogItems.length} / 전체 ${hqCatalogTotalCount}개`;
}

function appendHqCatalogCards(newItems, reset = false) {
    const listEl = document.getElementById('hqCatalogList');
    if (!listEl) return;
    if (reset && !hqCatalogItems.length) {
        listEl.innerHTML = '<div class="ax-detail-empty-box">조건에 맞는 본사 상품이 없습니다.</div>';
        return;
    }
    if (!newItems || !newItems.length) return;

    const defaultCat = (adminCategories[0] && adminCategories[0].code) || 'TOP';
    const html = newItems.map(p => {
        const pid = Number(p.hq_product_id);
        const already = Boolean(p.already_imported);
        const safeImg = window.mallSafeImageUrl(p.image_url);
        const thumb = safeImg
            ? `<img src="${window.mallEscapeHtml(safeImg)}" alt="${window.mallEscapeHtml(p.name)}" class="ax-sourcing-cat-thumb">`
            : `<div class="ax-sourcing-cat-thumb"></div>`;
        const optSummary = Array.isArray(p.options) && p.options.length
            ? p.options.map(o => `${o.color}/${o.size}: ${Number(o.stock || 0)}개`).join(', ')
            : '옵션 없음';
        const supply = Number(p.seller_supply_price || p.hq_supply_price || 0);
        const draft = (!already && hqCatalogDraftMap.has(pid)) ? hqCatalogDraftMap.get(pid) : null;
        const isChecked = Boolean(draft && draft.selected);
        const sellInit = draft && draft.price !== '' ? String(draft.price) : '';
        const liveInit = draft && draft.live_price !== '' ? String(draft.live_price) : '';
        const marginInitText = (sellInit || liveInit)
            ? `마진 ${sellInit !== '' ? `쇼핑몰 ${(Number(sellInit) - supply).toLocaleString()}원` : '쇼핑몰 -'} / ${liveInit !== '' ? `LIVE ${(Number(liveInit) - supply).toLocaleString()}원` : 'LIVE -'}`
            : '판매가·라이브가 입력 시 마진 표시';
        const selectedCat = draft && draft.category ? draft.category : defaultCat;
        const catOptsHtml = (adminCategories.length ? adminCategories : [{ code: 'TOP', name: '상의/탑' }]).map(c =>
            `<option value="${window.mallEscapeHtml(c.code)}" ${c.code === selectedCat ? 'selected' : ''}>${window.mallEscapeHtml(c.name)}</option>`
        ).join('');
        const stateBadge = already
            ? `<span class="ax-badge ax-badge-success">이미 가져옴 (#${Number(p.tenant_num || 0)})</span>`
            : (p.is_sold_out ? '<span class="ax-badge ax-badge-danger">품절</span>' : `<span class="ax-badge ax-badge-indigo ax-num">실시간 재고 ${Number(p.total_stock || 0)}개</span>`);
        return `
            <div class="ax-sourcing-cat-card ${already ? 'is-imported' : ''}" data-hq-pid="${pid}" data-supply-price="${supply}">
                <div class="ax-sourcing-cat-top">
                    <input type="checkbox" class="js-hq-select-check" value="${pid}" ${already ? 'disabled' : ''} ${isChecked ? 'checked' : ''} onchange="onHqCatalogCheckChange(${pid}, this.checked)">
                    ${thumb}
                    <div class="ax-sourcing-cat-meta">
                        <div style="display:flex; align-items:center; gap:6px; flex-wrap:wrap; margin-bottom:2px;">
                            <span class="ax-code-chip">#${Number(p.num)}</span>
                            <span class="ax-badge ax-badge-neutral">${window.mallEscapeHtml(p.category_name || p.category)}</span>
                            ${stateBadge}
                        </div>
                        <div class="ax-sourcing-cat-name">${window.mallEscapeHtml(p.name)}</div>
                        <div class="ax-sourcing-cat-ref ax-num">
                            <strong>셀러 배급가 ${supply.toLocaleString()}원</strong>
                        </div>
                        <div class="ax-sourcing-cat-ref ax-num">${window.mallEscapeHtml(optSummary)}</div>
                    </div>
                </div>
                ${already ? '' : `
                <div class="ax-sourcing-cat-inputs">
                    <div>
                        <label class="ax-label">독립쇼핑몰 판매가 *</label>
                        <input type="number" class="ax-input ax-input-compact ax-num js-hq-price" min="1" placeholder="판매가 직접 입력" value="${window.mallEscapeHtml(sellInit)}" oninput="onHqCatalogInputChange(${pid})">
                    </div>
                    <div>
                        <label class="ax-label">라이브 특가 *</label>
                        <input type="number" class="ax-input ax-input-compact ax-num js-hq-live-price" min="1" placeholder="라이브가 직접 입력" value="${window.mallEscapeHtml(liveInit)}" oninput="onHqCatalogInputChange(${pid})">
                    </div>
                    <div>
                        <label class="ax-label">분양몰 카테고리</label>
                        <select class="ax-select ax-select-compact js-hq-category" onchange="onHqCatalogInputChange(${pid})">${catOptsHtml}</select>
                    </div>
                    <div>
                        <div class="ax-sourcing-margin-pill ax-num js-hq-margin-preview">${marginInitText}</div>
                    </div>
                </div>`}
            </div>
        `;
    }).join('');
    listEl.insertAdjacentHTML('beforeend', html);
}

function renderHqCatalogList() {
    const listEl = document.getElementById('hqCatalogList');
    if (listEl) listEl.innerHTML = '';
    appendHqCatalogCards(hqCatalogItems, true);
    updateHqCatalogSelectedCount();
}

async function importSelectedHqProducts() {
    const items = [];
    for (const [pid, draft] of hqCatalogDraftMap.entries()) {
        if (!draft || !draft.selected) continue;
        const card = document.querySelector(`.ax-sourcing-cat-card[data-hq-pid="${Number(pid)}"]`);
        const rawPrice = String(card ? (card.querySelector('.js-hq-price')?.value ?? '') : (draft.price ?? '')).trim();
        const rawLive = String(card ? (card.querySelector('.js-hq-live-price')?.value ?? '') : (draft.live_price ?? '')).trim();
        const price = Number(rawPrice);
        const livePrice = Number(rawLive);
        const prodName = card?.querySelector('.ax-sourcing-cat-name')?.textContent || `상품 #${pid}`;
        if (!rawPrice || !Number.isFinite(price) || price <= 0) {
            alert(`"${prodName}" 상품의 독립쇼핑몰 판매가를 입력해 주세요.`);
            card?.querySelector('.js-hq-price')?.focus();
            return;
        }
        if (!rawLive || !Number.isFinite(livePrice) || livePrice <= 0) {
            alert(`"${prodName}" 상품의 라이브 특가를 입력해 주세요.`);
            card?.querySelector('.js-hq-live-price')?.focus();
            return;
        }
        const category = String(card ? (card.querySelector('.js-hq-category')?.value || '') : (draft.category || '')).trim();
        items.push({ hq_product_id: Number(pid), price, live_price: livePrice, category, is_visible: true });
    }
    if (!items.length) {
        alert('가져올 본사 상품을 1개 이상 선택해 주세요.');
        return;
    }
    const btn = document.getElementById('btnImportSelectedHqProducts');
    if (btn) { btn.disabled = true; btn.innerText = '가져오는 중...'; }
    try {
        const { ok, data } = await mallFetchJson('/api/admin/hq-catalog/import', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ items })
        });
        if (!ok || !data || data.status !== 'ok') {
            alert((data && data.message) || '본사 상품 가져오기 실패');
            return;
        }
        const imported = Array.isArray(data.imported) ? data.imported : [];
        imported.forEach(p => {
            hqCatalogDraftMap.delete(Number(p.source_hq_product_id || 0));
            const idx = adminProducts.findIndex(x => Number(x.id) === Number(p.id));
            if (idx >= 0) adminProducts[idx] = p;
            else adminProducts.push(p);
        });
        adminProducts.sort((a, b) => Number(a.num) - Number(b.num));
        renderAdminProductsList();
        showMallToast(`${imported.length}개 본사 상품을 내 쇼핑몰·라이브몰·OBS로 가져왔습니다.`);
        await loadHqCatalog({ reset: true });
    } catch (err) {
        alert('가져오기 오류: ' + err.message);
    } finally {
        if (btn) { btn.disabled = false; btn.innerText = '선택 상품 내 쇼핑몰로 가져오기'; }
    }
}

function renderTenantHqBankLine() {
    const el = document.getElementById('tenantHqBankLine');
    if (!el) return;
    const b = adminHqBank || {};
    const bankLine = [b.bank_name, b.bank_account].filter(Boolean).join(' ');
    const holder = b.bank_holder ? ` (예금주: ${b.bank_holder})` : '';
    el.textContent = bankLine ? `${bankLine}${holder}` : '본사 계좌 정보가 아직 등록되지 않았습니다.';
}

function copyTenantHqBankAccount() {
    const b = adminHqBank || {};
    const txt = [b.bank_name, b.bank_account, b.bank_holder].filter(Boolean).join(' ');
    if (!txt) return;
    navigator.clipboard?.writeText(txt).then(() => showMallToast('본사 입금 계좌가 복사되었습니다.')).catch(() => {});
}

let _tsSearchTimer = null;
function debouncedLoadTenantSettlements() {
    clearTimeout(_tsSearchTimer);
    _tsSearchTimer = setTimeout(loadTenantSettlements, 180);
}

function setTenantSettlementFilter(status) {
    tenantSettlementStatusFilter = status || 'ALL';
    document.querySelectorAll('#tsStatusTabs [data-ts-status]').forEach(btn => {
        btn.classList.toggle('active', btn.dataset.tsStatus === tenantSettlementStatusFilter);
    });
    loadTenantSettlements();
}

async function loadTenantSettlements() {
    const listEl = document.getElementById('tenantSettlementsList');
    const q = String(document.getElementById('tsSearchInput')?.value || '').trim();
    const params = new URLSearchParams({ settlement_status: tenantSettlementStatusFilter, q });
    try {
        const { ok, data } = await mallFetchJson(`/api/admin/hq-settlements?${params.toString()}`);
        if (!ok || !data || data.status !== 'ok') {
            if (listEl) listEl.innerHTML = `<div class="ax-detail-empty-box">${window.mallEscapeHtml((data && data.message) || '정산 내역 조회 실패')}</div>`;
            return;
        }
        tenantSettlementsData = data;
        if (data.hq_bank) {
            adminHqBank = data.hq_bank;
            renderTenantHqBankLine();
        }
        const s = data.summary || {};
        const tabCnt = document.getElementById('adminTabTenantSettlementsCount');
        if (tabCnt) tabCnt.textContent = String(s.unpaid_count || 0);
        const setTxt = (id, v) => { const el = document.getElementById(id); if (el) el.textContent = v; };
        setTxt('tsKpiUnpaidAmt', `${Number(s.unpaid_amount || 0).toLocaleString()}원`);
        setTxt('tsKpiUnpaidCnt', `${Number(s.unpaid_count || 0)}건`);
        setTxt('tsKpiReportedAmt', `${Number(s.reported_amount || 0).toLocaleString()}원`);
        setTxt('tsKpiReportedCnt', `${Number(s.reported_count || 0)}건`);
        setTxt('tsKpiConfirmedAmt', `${Number(s.confirmed_amount || 0).toLocaleString()}원`);
        setTxt('tsKpiConfirmedCnt', `${Number(s.confirmed_count || 0)}건`);
        renderTenantSettlementsList();
    } catch (err) {
        if (listEl) listEl.innerHTML = `<div class="ax-detail-empty-box">정산 조회 오류: ${window.mallEscapeHtml(err.message)}</div>`;
    }
}

function updateTenantSettlementSelectedSummary() {
    let cnt = 0;
    let total = 0;
    document.querySelectorAll('.js-ts-check:checked').forEach(chk => {
        cnt += 1;
        total += Number(chk.dataset.supplyAmt || 0);
    });
    const el = document.getElementById('tsSelectedSummary');
    if (el) el.textContent = `선택 ${cnt}건 · ${total.toLocaleString()}원`;
}

function renderTenantSettlementsList() {
    const listEl = document.getElementById('tenantSettlementsList');
    if (!listEl) return;
    const rows = (tenantSettlementsData && Array.isArray(tenantSettlementsData.dispatches)) ? tenantSettlementsData.dispatches : [];
    if (!rows.length) {
        listEl.innerHTML = '<div class="ax-detail-empty-box">표시할 본사 정산·입금 내역이 없습니다.</div>';
        updateTenantSettlementSelectedSummary();
        return;
    }
    listEl.innerHTML = rows.map(d => {
        const did = Number(d.id);
        const sst = String(d.settlement_status || '미입금');
        const canReport = (sst === '미입금');
        const canCancelReport = (sst === '입금요청');
        const itemsHtml = (d.items || []).map(it =>
            `<div class="ax-num">#${Number(it.hq_product_num || 0)} ${window.mallEscapeHtml(it.product_name || '')} (${window.mallEscapeHtml(it.color || '-')}/${window.mallEscapeHtml(it.size || '-')}) × ${Number(it.quantity || 1)} — 본사입금 ${Number(it.hq_supply_line_total || 0).toLocaleString()}원</div>`
        ).join('');
        const remitInfo = d.remit_depositor
            ? `<span class="ax-num">입금자: <strong>${window.mallEscapeHtml(d.remit_depositor)}</strong>${d.remit_reported_at ? ` · ${window.mallEscapeHtml(d.remit_reported_at)}` : ''}</span>`
            : '';
        const trackingInfo = d.tracking_number
            ? `<span class="ax-badge ax-badge-indigo ax-num">${window.mallEscapeHtml(d.carrier_name || d.carrier_code)} ${window.mallEscapeHtml(d.tracking_number)}</span>`
            : '';
        return `
            <div class="ax-sourcing-order-card">
                <div class="ax-sourcing-order-head">
                    <div class="ax-sourcing-order-meta">
                        ${canReport ? `<input type="checkbox" class="js-ts-check" value="${did}" data-supply-amt="${Number(d.total_supply_amount || 0)}" onchange="updateTenantSettlementSelectedSummary()">` : ''}
                        <span class="ax-code-chip">${window.mallEscapeHtml(d.tenant_order_code)}</span>
                        ${_settlementBadgeHtml(sst)}
                        <span class="ax-badge ax-badge-neutral">${window.mallEscapeHtml(d.order_status)}</span>
                        ${trackingInfo}
                    </div>
                    <span class="ax-num" style="font-size:0.78rem; color:var(--ax-text-muted);">${window.mallEscapeHtml(d.created_at || '')}</span>
                </div>
                <div class="ax-sourcing-order-items">${itemsHtml}</div>
                <div class="ax-sourcing-order-amounts ax-num">
                    <span>본사 입금해야 할 금액: <strong style="color:var(--ax-accent-primary);">${Number(d.total_supply_amount || 0).toLocaleString()}원</strong></span>
                    <span>셀러 판매액: <strong>${Number(d.total_seller_amount || 0).toLocaleString()}원</strong></span>
                    <span>예상 마진: <strong>${Number(d.margin_amount || 0).toLocaleString()}원</strong></span>
                    <span>구매자: ${window.mallEscapeHtml(d.buyer_name || '')}</span>
                </div>
                <div class="ax-sourcing-order-actions">
                    <div>${remitInfo}</div>
                    <div class="ax-sourcing-inline-form">
                        ${canReport ? `<button type="button" class="ax-btn ax-btn-primary ax-btn-sm" onclick="reportSingleTenantSettlement(${did}, ${Number(d.total_supply_amount || 0)})">본사 입금 완료 표시</button>` : ''}
                        ${canCancelReport ? `<button type="button" class="ax-btn ax-btn-secondary ax-btn-sm" onclick="cancelTenantSettlementReport(${did})">입금 표시 취소</button>` : ''}
                    </div>
                </div>
            </div>
        `;
    }).join('');
    updateTenantSettlementSelectedSummary();
}

async function reportSingleTenantSettlement(dispatchId, supplyAmt) {
    const depositor = String(prompt(`본사 입금자명을 입력해 주세요. (입금 예정액: ${Number(supplyAmt || 0).toLocaleString()}원)`, '') || '').trim();
    if (!depositor) return;
    try {
        const { ok, data } = await mallFetchJson('/api/admin/hq-settlements/report', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ dispatch_ids: [dispatchId], depositor_name: depositor, remit_amount: supplyAmt })
        });
        if (!ok || !data || data.status !== 'ok') {
            alert((data && data.message) || '입금 완료 표시 실패');
            return;
        }
        showMallToast('본사 입금 완료(확인 대기)로 표시되었습니다.');
        loadTenantSettlements();
    } catch (err) {
        alert('입금 표시 오류: ' + err.message);
    }
}

async function submitBulkTenantSettlementReport() {
    const ids = Array.from(document.querySelectorAll('.js-ts-check:checked')).map(c => Number(c.value));
    if (!ids.length) {
        alert('입금 완료 표시할 정산 건을 선택해 주세요.');
        return;
    }
    const depositor = String(document.getElementById('tsBulkDepositor')?.value || '').trim();
    if (!depositor) {
        alert('입금자명을 입력해 주세요.');
        document.getElementById('tsBulkDepositor')?.focus();
        return;
    }
    const memo = String(document.getElementById('tsBulkMemo')?.value || '').trim();
    try {
        const { ok, data } = await mallFetchJson('/api/admin/hq-settlements/report', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ dispatch_ids: ids, depositor_name: depositor, memo })
        });
        if (!ok || !data || data.status !== 'ok') {
            alert((data && data.message) || '일괄 입금 표시 실패');
            return;
        }
        const memoEl = document.getElementById('tsBulkMemo');
        if (memoEl) memoEl.value = '';
        showMallToast(`${ids.length}건이 본사 입금 확인 대기로 표시되었습니다.`);
        loadTenantSettlements();
    } catch (err) {
        alert('일괄 입금 표시 오류: ' + err.message);
    }
}

async function cancelTenantSettlementReport(dispatchId) {
    if (!confirm('입금 완료 표시를 취소하고 미입금 상태로 되돌릴까요?')) return;
    try {
        const { ok, data } = await mallFetchJson('/api/admin/hq-settlements/cancel-report', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ dispatch_id: dispatchId })
        });
        if (!ok || !data || data.status !== 'ok') {
            alert((data && data.message) || '입금 표시 취소 실패');
            return;
        }
        showMallToast('미입금 상태로 되돌렸습니다.');
        loadTenantSettlements();
    } catch (err) {
        alert('취소 오류: ' + err.message);
    }
}

let _hqDispSearchTimer = null;
function debouncedLoadHqDispatches() {
    clearTimeout(_hqDispSearchTimer);
    _hqDispSearchTimer = setTimeout(loadHqDispatches, 180);
}

function setHqDispatchSettlementFilter(status) {
    hqDispatchSettlementFilter = status || 'ALL';
    document.querySelectorAll('#hqDispStatusTabs [data-hq-status]').forEach(btn => {
        btn.classList.toggle('active', btn.dataset.hqStatus === hqDispatchSettlementFilter);
    });
    loadHqDispatches();
}

function selectHqDispatchTenantChip(slug) {
    hqDispatchTenantFilter = slug || 'ALL';
    const sel = document.getElementById('hqDispTenantFilter');
    if (sel) sel.value = hqDispatchTenantFilter;
    loadHqDispatches();
}

async function loadHqDispatches() {
    const listEl = document.getElementById('hqDispatchesList');
    const tenantSelVal = String(document.getElementById('hqDispTenantFilter')?.value || hqDispatchTenantFilter || 'ALL');
    hqDispatchTenantFilter = tenantSelVal;
    const orderStatus = String(document.getElementById('hqDispOrderFilter')?.value || 'ALL');
    const q = String(document.getElementById('hqDispSearchInput')?.value || '').trim();
    const params = new URLSearchParams({
        tenant_slug: tenantSelVal,
        settlement_status: hqDispatchSettlementFilter,
        order_status: orderStatus,
        q
    });
    try {
        const { ok, data } = await mallFetchJson(`/api/admin/hq-dispatches?${params.toString()}`);
        if (!ok || !data || data.status !== 'ok') {
            if (listEl) listEl.innerHTML = `<div class="ax-detail-empty-box">${window.mallEscapeHtml((data && data.message) || '발주·정산 조회 실패')}</div>`;
            return;
        }
        hqDispatchesData = data;
        const s = data.summary || {};
        const tabCnt = document.getElementById('adminTabHqDispatchesCount');
        if (tabCnt) tabCnt.textContent = String(s.receivable_count || 0);
        const setTxt = (id, v) => { const el = document.getElementById(id); if (el) el.textContent = v; };
        setTxt('hqKpiReceivableAmt', `${Number(s.receivable_total || 0).toLocaleString()}원`);
        setTxt('hqKpiReceivableCnt', `${Number(s.receivable_count || 0)}건`);
        setTxt('hqKpiUnpaidAmt', `${Number(s.unpaid_amount || 0).toLocaleString()}원`);
        setTxt('hqKpiUnpaidCnt', `${Number(s.unpaid_count || 0)}건`);
        setTxt('hqKpiReportedAmt', `${Number(s.reported_amount || 0).toLocaleString()}원`);
        setTxt('hqKpiReportedCnt', `${Number(s.reported_count || 0)}건`);
        setTxt('hqKpiConfirmedAmt', `${Number(s.confirmed_amount || 0).toLocaleString()}원`);
        setTxt('hqKpiConfirmedCnt', `${Number(s.confirmed_count || 0)}건`);

        const byTenant = Array.isArray(data.by_tenant) ? data.by_tenant : [];
        const sel = document.getElementById('hqDispTenantFilter');
        if (sel) {
            const curVal = sel.value || 'ALL';
            sel.innerHTML = '<option value="ALL">전체 분양몰</option>' + byTenant.map(t =>
                `<option value="${window.mallEscapeHtml(t.tenant_slug)}">${window.mallEscapeHtml(t.tenant_brand_name || t.tenant_slug)} (${t.tenant_slug})</option>`
            ).join('');
            sel.value = curVal;
        }
        const chipBox = document.getElementById('hqDispatchTenantSummary');
        if (chipBox) {
            chipBox.innerHTML = byTenant.length
                ? `<button type="button" class="ax-sourcing-tenant-chip ${hqDispatchTenantFilter === 'ALL' ? 'active' : ''}" onclick="selectHqDispatchTenantChip('ALL')">전체 분양몰</button>` +
                  byTenant.map(t =>
                      `<button type="button" class="ax-sourcing-tenant-chip ax-num ${hqDispatchTenantFilter === t.tenant_slug ? 'active' : ''}" onclick="selectHqDispatchTenantChip('${window.mallEscapeHtml(t.tenant_slug)}')">${window.mallEscapeHtml(t.tenant_brand_name || t.tenant_slug)} · 받을 금액 ${Number(t.receivable_amount || 0).toLocaleString()}원</button>`
                  ).join('')
                : '';
        }
        renderHqDispatchesList();
    } catch (err) {
        if (listEl) listEl.innerHTML = `<div class="ax-detail-empty-box">조회 오류: ${window.mallEscapeHtml(err.message)}</div>`;
    }
}

function renderHqDispatchesList() {
    const listEl = document.getElementById('hqDispatchesList');
    if (!listEl) return;
    const rows = (hqDispatchesData && Array.isArray(hqDispatchesData.dispatches)) ? hqDispatchesData.dispatches : [];
    if (!rows.length) {
        listEl.innerHTML = '<div class="ax-detail-empty-box">조건에 맞는 분양몰 발주·정산 내역이 없습니다.</div>';
        return;
    }
    const carrierOpts = (adminCarriers || []).map(c =>
        `<option value="${window.mallEscapeHtml(c.code)}">${window.mallEscapeHtml(c.name)}</option>`
    ).join('');
    listEl.innerHTML = rows.map(d => {
        const did = Number(d.id);
        const sst = String(d.settlement_status || '미입금');
        const isCancelled = (sst === '정산취소' || d.order_status === '주문취소' || d.order_status === '환불완료');
        const itemsHtml = (d.items || []).map(it =>
            `<div class="ax-num">#${Number(it.hq_product_num || 0)} ${window.mallEscapeHtml(it.product_name || '')} (${window.mallEscapeHtml(it.color || '-')}/${window.mallEscapeHtml(it.size || '-')}) × ${Number(it.quantity || 1)} — 공급가 ${Number(it.hq_supply_line_total || 0).toLocaleString()}원</div>`
        ).join('');
        const remitNote = d.remit_depositor
            ? `<div class="ax-num" style="font-size:0.79rem; color:var(--ax-text-secondary);">셀러 입금표시: <strong>${window.mallEscapeHtml(d.remit_depositor)}</strong> · ${Number(d.remit_amount || d.total_supply_amount || 0).toLocaleString()}원 ${d.remit_memo ? `(${window.mallEscapeHtml(d.remit_memo)})` : ''} ${d.remit_reported_at ? `· ${window.mallEscapeHtml(d.remit_reported_at)}` : ''}</div>`
            : '';
        return `
            <div class="ax-sourcing-order-card" data-dispatch-id="${did}">
                <div class="ax-sourcing-order-head">
                    <div class="ax-sourcing-order-meta">
                        <span class="ax-badge ax-badge-indigo">${window.mallEscapeHtml(d.tenant_brand_name || d.tenant_slug)} (${window.mallEscapeHtml(d.tenant_slug)})</span>
                        <span class="ax-code-chip">${window.mallEscapeHtml(d.tenant_order_code)}</span>
                        ${_settlementBadgeHtml(sst)}
                        <span class="ax-badge ax-badge-neutral">${window.mallEscapeHtml(d.order_status)}</span>
                    </div>
                    <span class="ax-num" style="font-size:0.78rem; color:var(--ax-text-muted);">${window.mallEscapeHtml(d.created_at || '')}</span>
                </div>
                <div class="ax-sourcing-order-items">
                    ${itemsHtml}
                    <div style="color:var(--ax-text-secondary); margin-top:4px;">배송지: ${window.mallEscapeHtml(d.buyer_name)} (${window.mallEscapeHtml(d.buyer_phone)}) · ${window.mallEscapeHtml([d.zipcode, d.address, d.address_detail].filter(Boolean).join(' '))}</div>
                </div>
                <div class="ax-sourcing-order-amounts ax-num">
                    <span>입금 받아야 할 금액: <strong style="color:var(--ax-accent-primary);">${Number(d.total_supply_amount || 0).toLocaleString()}원</strong></span>
                    <span>셀러 판매액: <strong>${Number(d.total_seller_amount || 0).toLocaleString()}원</strong></span>
                </div>
                ${remitNote}
                <div class="ax-sourcing-order-actions">
                    <div class="ax-sourcing-inline-form">
                        ${!isCancelled && sst !== '입금확인' ? `<button type="button" class="ax-btn ax-btn-primary ax-btn-sm" onclick="updateHqDispatchSettlement(${did}, '입금확인')">입금 확인 완료</button>` : ''}
                        ${!isCancelled && sst !== '미입금' ? `<button type="button" class="ax-btn ax-btn-secondary ax-btn-sm" onclick="updateHqDispatchSettlement(${did}, '미입금')">미입금으로 변경</button>` : ''}
                    </div>
                    ${!isCancelled ? `
                    <div class="ax-sourcing-inline-form">
                        <select class="ax-select ax-select-compact js-hq-carrier" data-init="${window.mallEscapeHtml(d.carrier_code || '')}">
                            <option value="">택배사</option>
                            ${carrierOpts}
                        </select>
                        <input type="text" class="ax-input ax-input-compact ax-num js-hq-tracking" placeholder="운송장 번호" value="${window.mallEscapeHtml(d.tracking_number || '')}">
                        <button type="button" class="ax-btn ax-btn-charcoal ax-btn-sm" onclick="saveHqDispatchTracking(${did}, true)">송장 저장·배송중</button>
                    </div>` : ''}
                </div>
            </div>
        `;
    }).join('');
    document.querySelectorAll('#hqDispatchesList .js-hq-carrier').forEach(sel => {
        if (sel.dataset.init) sel.value = sel.dataset.init;
    });
}

async function updateHqDispatchSettlement(dispatchId, targetStatus) {
    try {
        const { ok, data } = await mallFetchJson('/api/admin/hq-dispatches/settlement', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ dispatch_ids: [dispatchId], settlement_status: targetStatus })
        });
        if (!ok || !data || data.status !== 'ok') {
            alert((data && data.message) || '정산 상태 변경 실패');
            return;
        }
        showMallToast(`정산 상태가 [${targetStatus}]으로 변경되었습니다.`);
        loadHqDispatches();
    } catch (err) {
        alert('정산 변경 오류: ' + err.message);
    }
}

async function saveHqDispatchTracking(dispatchId, markShipped) {
    const card = document.querySelector(`.ax-sourcing-order-card[data-dispatch-id="${Number(dispatchId)}"]`);
    const carrierCode = String(card?.querySelector('.js-hq-carrier')?.value || '').trim();
    const trackingNumber = String(card?.querySelector('.js-hq-tracking')?.value || '').trim();
    try {
        const { ok, data } = await mallFetchJson('/api/admin/hq-dispatches/tracking', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                dispatch_id: dispatchId,
                carrier_code: carrierCode,
                tracking_number: trackingNumber,
                mark_shipped: Boolean(markShipped)
            })
        });
        if (!ok || !data || data.status !== 'ok') {
            alert((data && data.message) || '송장 등록 실패');
            return;
        }
        showMallToast(data.tenant_synced ? '송장이 저장되고 분양몰 주문에 자동 반영되었습니다.' : '송장이 저장되었습니다.');
        loadHqDispatches();
    } catch (err) {
        alert('송장 저장 오류: ' + err.message);
    }
}
