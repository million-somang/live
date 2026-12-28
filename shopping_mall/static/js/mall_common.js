/* 골라방 LIVE 쇼핑몰 공용 프론트엔드 모듈 (mall_common.js) */
(function (global) {
    'use strict';

    function _resolveStorage(storageOrType) {
        try {
            if (storageOrType === 'local') return global.localStorage;
            if (storageOrType === 'session') return global.sessionStorage;
            return storageOrType || null;
        } catch (e) {
            return null;
        }
    }

    function mallParseDataset(el, key, fallback) {
        if (!el || !el.dataset) return fallback;
        const raw = el.dataset[key];
        if (raw === undefined || raw === null || raw === '') return fallback;
        try {
            const parsed = JSON.parse(raw);
            return parsed === undefined ? fallback : parsed;
        } catch (e) {
            return fallback;
        }
    }

    function mallReadStorageJson(storageOrType, key, fallback) {
        try {
            const st = _resolveStorage(storageOrType);
            if (!st || typeof st.getItem !== 'function') return fallback;
            const raw = st.getItem(key);
            if (!raw) return fallback;
            const parsed = JSON.parse(raw);
            return (parsed === undefined || parsed === null) ? fallback : parsed;
        } catch (e) {
            return fallback;
        }
    }

    function mallWriteStorageJson(storageOrType, key, value) {
        try {
            const st = _resolveStorage(storageOrType);
            if (!st || typeof st.setItem !== 'function') return false;
            st.setItem(key, JSON.stringify(value));
            return true;
        } catch (e) {
            return false;
        }
    }

    function mallRemoveStorageItem(storageOrType, key) {
        try {
            const st = _resolveStorage(storageOrType);
            if (!st || typeof st.removeItem !== 'function') return false;
            st.removeItem(key);
            return true;
        } catch (e) {
            return false;
        }
    }

    async function mallFetchJson(url, options) {
        const res = await fetch(url, options);
        const contentType = String((res.headers && res.headers.get && res.headers.get('content-type')) || '').toLowerCase();
        let data = null;
        if (contentType.includes('application/json') || contentType.includes('+json')) {
            try {
                data = await res.json();
            } catch (e) {
                data = null;
            }
        } else {
            try {
                const txt = await res.text();
                const trimmed = String(txt || '').trim();
                if (trimmed && (trimmed.startsWith('{') || trimmed.startsWith('['))) {
                    data = JSON.parse(trimmed);
                }
            } catch (e) {
                data = null;
            }
        }
        if (!data || typeof data !== 'object') {
            data = {
                status: res.ok ? 'ok' : 'error',
                message: res.ok ? '' : `서버 응답 오류 (HTTP ${res.status})`
            };
        }
        return { ok: res.ok, status: res.status, headers: res.headers, data, res };
    }

    function mallEscapeHtml(text) {
        return String(text == null ? '' : text)
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#39;');
    }

    function mallSafeImageUrl(url) {
        const raw = String(url == null ? '' : url).replace(/[\x00-\x1f\x7f]/g, '').trim();
        if (!raw) return '';
        if (raw.startsWith('/') && !raw.startsWith('//') && !raw.startsWith('/\\')) {
            const mallBase = String(global.__MALL_BASE_URL__ || '').replace(/\/+$/, '');
            if (
                mallBase
                && raw.startsWith('/static/')
                && !raw.startsWith('/static/uploads/tenants/')
                && !raw.startsWith(mallBase + '/')
            ) {
                return mallBase + raw;
            }
            return raw;
        }
        if (/^https?:\/\//i.test(raw)) return raw;
        return '';
    }

    function mallSafeHref(url) {
        const raw = String(url == null ? '' : url).replace(/[\x00-\x1f\x7f]/g, '').trim();
        if (!raw) return '';
        if (raw.startsWith('#')) return raw;
        if (raw.startsWith('/') && !raw.startsWith('//') && !raw.startsWith('/\\')) return raw;
        if (/^https?:\/\//i.test(raw)) return raw;
        if (/^mailto:/i.test(raw)) return raw;
        return '';
    }

    function mallFormatWon(val) {
        return `${Math.round(Number(val) || 0).toLocaleString()}원`;
    }

    function mallFormatPoints(val) {
        return `${Math.round(Number(val) || 0).toLocaleString()}P`;
    }

    function mallFormatCouponDiscount(coupon) {
        if (!coupon || typeof coupon !== 'object') return '0원';
        if (String(coupon.discount_type || '').toUpperCase() === 'PERCENT') {
            const pct = Number(coupon.discount_value || 0);
            const maxD = Number(coupon.max_discount || 0);
            return maxD > 0 ? `${pct}% (최대 ${maxD.toLocaleString()}원)` : `${pct}%`;
        }
        return `${Number(coupon.discount_value || 0).toLocaleString()}원`;
    }

    function mallPickFirstAvailableOption(options, fallbackStock) {
        const fbStock = fallbackStock === undefined ? 10 : Number(fallbackStock);
        if (Array.isArray(options) && options.length > 0) {
            return options.find(o => Number(o && o.stock) > 0) || options[0];
        }
        return { color: '기본', size: 'FREE', stock: fbStock };
    }

    function mallGetOrderItems(ord) {
        if (!ord || typeof ord !== 'object') return [];
        if (Array.isArray(ord.order_items)) return ord.order_items;
        if (Array.isArray(ord.items)) return ord.items;
        return [];
    }

    global.mallParseDataset = mallParseDataset;
    global.mallReadStorageJson = mallReadStorageJson;
    global.mallWriteStorageJson = mallWriteStorageJson;
    global.mallRemoveStorageItem = mallRemoveStorageItem;
    global.mallFetchJson = mallFetchJson;
    global.mallEscapeHtml = mallEscapeHtml;
    global.mallSafeImageUrl = mallSafeImageUrl;
    global.mallSafeHref = mallSafeHref;
    global.mallFormatWon = mallFormatWon;
    global.mallFormatPoints = mallFormatPoints;
    global.mallFormatCouponDiscount = mallFormatCouponDiscount;
    global.mallPickFirstAvailableOption = mallPickFirstAvailableOption;
    global.mallGetOrderItems = mallGetOrderItems;
})(window);

const __baseBootEl = document.getElementById('mallBaseBootstrap');
window.MALL_TENANT_SLUG = String(mallParseDataset(__baseBootEl, 'tenantSlug', '') || '');
window.tenantStorageKey = function (baseKey) {
    const slug = String(window.MALL_TENANT_SLUG || '').trim().toLowerCase();
    return slug ? ('t:' + slug + ':' + baseKey) : baseKey;
};
const MALL_CART_KEY = window.tenantStorageKey('gollabang_mall_cart_v1');
const MALL_CHECKOUT_ITEMS_KEY = window.tenantStorageKey('gollabang_mall_checkout_items_v1');
const MALL_RECENT_KEY = window.tenantStorageKey('gollabang_mall_recent_v1');
const MALL_WISHLIST_KEY = window.tenantStorageKey('golabang_mall_wishlist_v1');

window.__MALL_USER_LOGGED_IN__ = Boolean(mallParseDataset(__baseBootEl, 'loggedIn', false));
window.__MALL_USER_POINTS__ = Math.max(0, Number(mallParseDataset(__baseBootEl, 'pointsBalance', 0)) || 0);
window.__LIVE_ORDER_TOKEN__ = String(mallParseDataset(__baseBootEl, 'liveOrderToken', '') || '');
let __mallWishlistNums = mallParseDataset(__baseBootEl, 'wishlistNums', []);
if (!Array.isArray(__mallWishlistNums)) __mallWishlistNums = [];

const __mallBankInfo = {
    name: String(mallParseDataset(__baseBootEl, 'bankName', '') || ''),
    account: String(mallParseDataset(__baseBootEl, 'bankAccount', '') || ''),
    holder: String(mallParseDataset(__baseBootEl, 'bankHolder', '') || '')
};
const __mallShippingConfig = {
    shipping_fee: Math.max(0, Number(mallParseDataset(__baseBootEl, 'shippingFee', 4000)) || 0),
    free_shipping_threshold: Math.max(0, Number(mallParseDataset(__baseBootEl, 'freeShippingThreshold', 0)) || 0),
    point_earn_rate: Math.max(0, Number(mallParseDataset(__baseBootEl, 'pointEarnRate', 1)) || 0)
};

window.getMallShippingConfig = function () {
    return {
        shipping_fee: __mallShippingConfig.shipping_fee,
        free_shipping_threshold: __mallShippingConfig.free_shipping_threshold
    };
};

window.getMallPointEarnRate = function () {
    return Math.max(0, Number(__mallShippingConfig.point_earn_rate) || 0);
};

window.updateMallStoreConfig = function (storeInfo) {
    if (!storeInfo || typeof storeInfo !== 'object') return;
    if (storeInfo.bank_name) __mallBankInfo.name = String(storeInfo.bank_name);
    if (storeInfo.bank_account) __mallBankInfo.account = String(storeInfo.bank_account);
    if (storeInfo.bank_holder) __mallBankInfo.holder = String(storeInfo.bank_holder);
    if (storeInfo.shipping_fee !== undefined && storeInfo.shipping_fee !== null && String(storeInfo.shipping_fee).trim() !== '') {
        const feeNum = Number(storeInfo.shipping_fee);
        if (Number.isFinite(feeNum) && feeNum >= 0) {
            __mallShippingConfig.shipping_fee = Math.round(feeNum);
        }
    }
    if (storeInfo.free_shipping_threshold !== undefined && storeInfo.free_shipping_threshold !== null && String(storeInfo.free_shipping_threshold).trim() !== '') {
        const thNum = Number(storeInfo.free_shipping_threshold);
        if (Number.isFinite(thNum) && thNum >= 0) {
            __mallShippingConfig.free_shipping_threshold = Math.round(thNum);
        }
    }
    if (storeInfo.point_earn_rate !== undefined && storeInfo.point_earn_rate !== null && String(storeInfo.point_earn_rate).trim() !== '') {
        const rateNum = Number(storeInfo.point_earn_rate);
        if (Number.isFinite(rateNum) && rateNum >= 0 && rateNum <= 100) {
            __mallShippingConfig.point_earn_rate = rateNum;
        }
    }
};

window.calculateMallShippingFee = function (subtotal) {
    const sub = Math.max(0, Math.round(Number(subtotal) || 0));
    if (sub <= 0) return 0;
    const fee = Math.max(0, Math.round(Number(__mallShippingConfig.shipping_fee) || 0));
    const threshold = Math.max(0, Math.round(Number(__mallShippingConfig.free_shipping_threshold) || 0));
    if (threshold > 0 && sub >= threshold) return 0;
    return fee;
};

window.getMallShippingGuide = function (subtotal) {
    const sub = Math.max(0, Math.round(Number(subtotal) || 0));
    const baseFee = Math.max(0, Math.round(Number(__mallShippingConfig.shipping_fee) || 0));
    const threshold = Math.max(0, Math.round(Number(__mallShippingConfig.free_shipping_threshold) || 0));
    const shipFee = window.calculateMallShippingFee(sub);
    const remaining = (sub > 0 && baseFee > 0 && threshold > 0 && sub < threshold) ? (threshold - sub) : 0;
    return {
        subtotal: sub,
        shipping_fee: shipFee,
        base_shipping_fee: baseFee,
        free_shipping_threshold: threshold,
        is_free: sub > 0 && shipFee === 0,
        remaining_for_free: remaining
    };
};

window.renderMallShippingGuideBox = function (el, subtotal) {
    if (!el) return;
    const guide = window.getMallShippingGuide(subtotal);
    el.classList.remove('ax-callout-indigo', 'ax-callout-success', 'ax-is-hidden');
    if (guide.subtotal <= 0) {
        el.classList.add('ax-is-hidden');
        el.innerHTML = '';
        return;
    }
    if (guide.remaining_for_free > 0) {
        el.classList.add('ax-callout-indigo');
        el.innerHTML = `<strong>${guide.remaining_for_free.toLocaleString()}원</strong> 더 담으면 무료배송! <span class="ax-shipping-guide-sub">(${guide.free_shipping_threshold.toLocaleString()}원 이상 무료배송)</span>`;
        return;
    }
    if (guide.is_free) {
        el.classList.add('ax-callout-success');
        const subTxt = (guide.base_shipping_fee > 0 && guide.free_shipping_threshold > 0)
            ? `<span class="ax-shipping-guide-sub">(${guide.free_shipping_threshold.toLocaleString()}원 이상 무료배송)</span>`
            : '';
        el.innerHTML = `<strong>무료배송 적용 (0원)</strong>${subTxt}`;
        return;
    }
    el.classList.add('ax-is-hidden');
    el.innerHTML = '';
};

let __daumPostcodeLoadPromise = null;
function _getPostcodeConstructor() {
    if (window.kakao && typeof window.kakao.Postcode === 'function') {
        return window.kakao.Postcode;
    }
    if (window.daum && typeof window.daum.Postcode === 'function') {
        return window.daum.Postcode;
    }
    return null;
}

function _ensureDaumPostcodeSdk() {
    if (_getPostcodeConstructor()) {
        return Promise.resolve(true);
    }
    if (__daumPostcodeLoadPromise) return __daumPostcodeLoadPromise;
    __daumPostcodeLoadPromise = new Promise((resolve) => {
        let settled = false;
        const done = (ok) => {
            if (settled) return;
            settled = true;
            resolve(ok);
        };
        const existing = document.querySelector('script[data-mall-daum-postcode="1"]');
        if (existing) {
            const checkTimer = setTimeout(() => done(Boolean(_getPostcodeConstructor())), 2500);
            existing.addEventListener('load', () => {
                clearTimeout(checkTimer);
                done(Boolean(_getPostcodeConstructor()));
            }, { once: true });
            existing.addEventListener('error', () => {
                clearTimeout(checkTimer);
                done(false);
            }, { once: true });
            return;
        }
        const script = document.createElement('script');
        script.src = 'https://t1.kakaocdn.net/mapjsapi/bundle/postcode/prod/postcode.v2.js';
        script.async = true;
        script.setAttribute('data-mall-daum-postcode', '1');
        const timer = setTimeout(() => {
            done(Boolean(_getPostcodeConstructor()));
        }, 2500);
        script.onload = () => {
            clearTimeout(timer);
            done(Boolean(_getPostcodeConstructor()));
        };
        script.onerror = () => {
            clearTimeout(timer);
            done(false);
        };
        document.head.appendChild(script);
    }).then((ok) => {
        if (!ok) __daumPostcodeLoadPromise = null;
        return ok;
    });
    return __daumPostcodeLoadPromise;
}

window.openMallPostcodeSearch = async function (opts) {
    const cfg = opts || {};
    const zipId = cfg.zipId || cfg.zipcodeId || '';
    const addrId = cfg.addrId || cfg.addressId || '';
    const detailId = cfg.detailId || '';
    const zipEl = zipId ? document.getElementById(zipId) : null;
    const addrEl = addrId ? document.getElementById(addrId) : null;
    const detailEl = detailId ? document.getElementById(detailId) : null;
    const sdkReady = await _ensureDaumPostcodeSdk();
    const PostcodeCtor = _getPostcodeConstructor();
    if (!sdkReady || !PostcodeCtor) {
        showMallToast('우편번호 검색 서비스를 불러올 수 없습니다. 우편번호와 주소를 직접 입력해 주세요.');
        if (zipEl) zipEl.focus();
        else if (addrEl) addrEl.focus();
        return false;
    }
    try {
        new PostcodeCtor({
            oncomplete: function (data) {
                const zonecode = String((data && data.zonecode) || '').trim();
                let addr = '';
                if (data && data.userSelectedType === 'R') {
                    addr = data.roadAddress || data.address || '';
                } else if (data) {
                    addr = data.jibunAddress || data.address || '';
                }
                if (data && data.userSelectedType === 'R') {
                    const extras = [];
                    if (data.bname && /[동|로|가]$/.test(data.bname)) extras.push(data.bname);
                    if (data.buildingName && data.apartment === 'Y') extras.push(data.buildingName);
                    if (extras.length > 0) addr += ` (${extras.join(', ')})`;
                }
                if (zipEl && zonecode) {
                    zipEl.value = zonecode;
                    zipEl.dispatchEvent(new Event('input', { bubbles: true }));
                }
                if (addrEl && addr) {
                    addrEl.value = addr;
                    addrEl.dispatchEvent(new Event('input', { bubbles: true }));
                }
                if (detailEl) detailEl.focus();
            }
        }).open();
        return true;
    } catch (e) {
        showMallToast('우편번호 검색 서비스를 불러올 수 없습니다. 우편번호와 주소를 직접 입력해 주세요.');
        if (zipEl) zipEl.focus();
        else if (addrEl) addrEl.focus();
        return false;
    }
};

let pendingInstantBuyItem = null;

function _normalizeWishNums(arr) {
    const out = [];
    const seen = new Set();
    (Array.isArray(arr) ? arr : []).forEach(v => {
        const n = Number(v);
        if (Number.isInteger(n) && n > 0 && !seen.has(n)) {
            seen.add(n);
            out.push(n);
        }
    });
    return out.slice(0, 100);
}

function _getGuestWishlistNums() {
    return _normalizeWishNums(mallReadStorageJson('local', MALL_WISHLIST_KEY, []));
}

function _saveGuestWishlistNums(nums) {
    mallWriteStorageJson('local', MALL_WISHLIST_KEY, _normalizeWishNums(nums));
}

window.getMallWishlistNums = function () {
    if (window.__MALL_USER_LOGGED_IN__) {
        return _normalizeWishNums(__mallWishlistNums);
    }
    return _getGuestWishlistNums();
};

window.syncMallWishlistUI = function () {
    const nums = window.getMallWishlistNums();
    const numSet = new Set(nums);
    const badge = document.getElementById('navWishlistBadge');
    if (badge) badge.innerText = String(nums.length);
    const mobBadge = document.getElementById('mobileTabWishlistBadge');
    if (mobBadge) {
        mobBadge.innerText = String(nums.length);
        mobBadge.classList.toggle('is-zero', nums.length === 0);
    }
    document.querySelectorAll('[data-wish-num]').forEach(btn => {
        const n = Number(btn.getAttribute('data-wish-num') || btn.dataset.wishNum || 0);
        const active = numSet.has(n);
        btn.classList.toggle('is-active', active);
        btn.setAttribute('aria-pressed', active ? 'true' : 'false');
        btn.setAttribute('title', active ? '찜 해제' : '상품 찜하기');
    });
};

window.toggleMallWishlist = async function (productNum, ev) {
    if (ev) {
        ev.preventDefault();
        ev.stopPropagation();
    }
    const num = Number(productNum);
    if (!num || num <= 0) return;

    if (window.__MALL_USER_LOGGED_IN__) {
        try {
            const { ok, data } = await mallFetchJson('/api/wishlist/toggle', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ product_num: num })
            });
            if (!ok || data.status !== 'ok') {
                showMallToast((data && data.message) || '찜하기 처리에 실패했습니다.');
                return;
            }
            __mallWishlistNums = _normalizeWishNums(data.wishlist_nums || []);
            const pdBtn = document.getElementById('pdWishBtn');
            const pdCnt = document.getElementById('pdWishCount');
            if (pdBtn && pdCnt && Number(pdBtn.dataset.wishNum) === num && data.product_wish_count !== undefined) {
                pdCnt.innerText = String(Number(data.product_wish_count || 0));
            }
            window.syncMallWishlistUI();
            showMallToast(data.wished ? '찜 목록에 추가되었습니다.' : '찜 목록에서 제거되었습니다.');
            if (typeof window.__onMallWishlistChanged === 'function') {
                window.__onMallWishlistChanged(num, Boolean(data.wished), __mallWishlistNums);
            }
        } catch (err) {
            showMallToast('찜하기 요청 중 오류가 발생했습니다.');
        }
        return;
    }

    const cur = _getGuestWishlistNums();
    const exists = cur.includes(num);
    const nextList = exists ? cur.filter(x => x !== num) : [num].concat(cur).slice(0, 100);
    _saveGuestWishlistNums(nextList);

    const pdBtn = document.getElementById('pdWishBtn');
    const pdCnt = document.getElementById('pdWishCount');
    if (pdBtn && pdCnt && Number(pdBtn.dataset.wishNum) === num) {
        const curCnt = Number(pdCnt.innerText || 0);
        pdCnt.innerText = String(Math.max(0, curCnt + (exists ? -1 : 1)));
    }
    window.syncMallWishlistUI();
    showMallToast(!exists ? '찜 목록에 추가되었습니다.' : '찜 목록에서 제거되었습니다.');
    if (typeof window.__onMallWishlistChanged === 'function') {
        window.__onMallWishlistChanged(num, !exists, nextList);
    }
};

window.clearMallWishlist = async function () {
    if (window.__MALL_USER_LOGGED_IN__) {
        try {
            const { ok, data } = await mallFetchJson('/api/wishlist/clear', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({})
            });
            if (!ok || data.status !== 'ok') {
                showMallToast((data && data.message) || '찜 목록 비우기에 실패했습니다.');
                return;
            }
            __mallWishlistNums = [];
        } catch (err) {
            showMallToast('찜 목록 비우기 중 오류가 발생했습니다.');
            return;
        }
    } else {
        mallRemoveStorageItem('local', MALL_WISHLIST_KEY);
    }
    window.syncMallWishlistUI();
    showMallToast('찜 목록을 모두 비웠습니다.');
    if (typeof window.__onMallWishlistChanged === 'function') {
        window.__onMallWishlistChanged(0, false, []);
    }
};

function getMallCart() {
    const parsed = mallReadStorageJson('local', MALL_CART_KEY, []);
    return Array.isArray(parsed) ? parsed : [];
}

function saveMallCart(items, opts) {
    mallWriteStorageJson('local', MALL_CART_KEY, items || []);
    if (!(opts && opts.preserveCheckoutSelection)) {
        mallRemoveStorageItem('session', MALL_CHECKOUT_ITEMS_KEY);
    }
    updateNavCartBadge();
}

function updateNavCartBadge() {
    const cart = getMallCart();
    const totalQty = cart.reduce((acc, it) => acc + (Number(it.quantity) || 1), 0);
    const badge = document.getElementById('navCartBadge');
    if (badge) badge.innerText = String(totalQty);
    const mobBadge = document.getElementById('mobileTabCartBadge');
    if (mobBadge) {
        mobBadge.innerText = String(totalQty);
        mobBadge.classList.toggle('is-zero', totalQty === 0);
    }
}

function addItemToMallCart(item) {
    if (!item || !item.num) return;
    const cart = getMallCart();
    const color = String(item.color || '-').trim();
    const size = String(item.size || '-').trim();
    const qty = Math.max(1, Number(item.quantity) || 1);
    const existing = cart.find(c => Number(c.num) === Number(item.num) && c.color === color && c.size === size);
    if (existing) {
        existing.quantity = Math.min(99, (Number(existing.quantity) || 1) + qty);
        existing.price = Number(item.price || existing.price || 0);
        existing.name = item.name || existing.name;
        existing.image_url = item.image_url || existing.image_url;
        existing.selected = true;
    } else {
        cart.push({
            num: Number(item.num),
            name: item.name || `상품 #${item.num}`,
            price: Number(item.price || 0),
            consumer_price: Number(item.consumer_price || item.price || 0),
            image_url: item.image_url || '',
            color: color,
            size: size,
            quantity: qty,
            selected: true
        });
    }
    saveMallCart(cart);
    showMallToast(`[${item.name} (${color}/${size}) ${qty}개] 장바구니에 담았습니다.`);
}

window.getMallRecentProducts = function () {
    const parsed = mallReadStorageJson('local', MALL_RECENT_KEY, []);
    if (!Array.isArray(parsed)) return [];
    return parsed.filter(it => it && Number(it.num) > 0).slice(0, 5);
};

window.recordMallRecentProduct = function (prod) {
    if (!prod || !Number(prod.num)) return;
    const num = Number(prod.num);
    const entry = {
        num: num,
        name: String(prod.name || `상품 #${num}`),
        price: Math.max(0, Number(prod.price || 0)),
        image_url: window.mallSafeImageUrl ? window.mallSafeImageUrl(prod.image_url || '') : ''
    };
    const list = window.getMallRecentProducts().filter(it => Number(it.num) !== num);
    list.unshift(entry);
    mallWriteStorageJson('local', MALL_RECENT_KEY, list.slice(0, 5));
    window.renderMallRecentBar();
};

window.renderMallRecentBar = function () {
    const bar = document.getElementById('mallRecentViewedBar');
    const listEl = document.getElementById('mallRecentViewedList');
    if (!bar || !listEl) return;
    const p = window.location.pathname || '/';
    const mallBase = window.__MALL_BASE_URL__ || '';
    const relPath = (mallBase && p.startsWith(mallBase)) ? (p.slice(mallBase.length) || '/') : p;
    if (relPath.startsWith('/admin') || relPath.startsWith('/live') || relPath.startsWith('/auth/') || relPath.startsWith('/checkout') || relPath.startsWith('/order-complete/')) {
        bar.classList.add('ax-is-hidden');
        listEl.innerHTML = '';
        return;
    }
    const items = window.getMallRecentProducts();
    if (!items || items.length === 0) {
        bar.classList.add('ax-is-hidden');
        listEl.innerHTML = '';
        return;
    }
    const esc = window.mallEscapeHtml;
    listEl.innerHTML = items.map(it => {
        const safeNum = Number(it.num) || 0;
        const safeImg = window.mallSafeImageUrl(it.image_url || '');
        const thumbHtml = safeImg
            ? `<img src="${esc(safeImg)}" alt="" class="ax-recent-item-thumb">`
            : `<span class="ax-recent-item-thumb ax-recent-item-thumb-empty"><svg class="ax-icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M6 2 3 6v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2V6l-3-4Z"/><path d="M3 6h18"/></svg></span>`;
        return `
            <a href="${esc(window.__mallUrl('/product/' + safeNum))}" class="ax-recent-item">
                ${thumbHtml}
                <div class="ax-recent-item-info">
                    <div class="ax-recent-item-name">${esc(it.name || '')}</div>
                    <div class="ax-recent-item-price ax-num">${mallFormatWon(it.price)}</div>
                </div>
            </a>
        `;
    }).join('');
    bar.classList.remove('ax-is-hidden');
};

function showMallToast(msg) {
    const box = document.getElementById('mallToastContainer');
    if (!box) return;
    const el = document.createElement('div');
    el.className = 'ax-toast';
    el.innerText = msg;
    box.appendChild(el);
    setTimeout(() => {
        el.style.opacity = '0';
        el.style.transition = 'opacity 0.25s';
        setTimeout(() => el.remove(), 260);
    }, 2800);
}

let __ibPromoState = { coupon_code: '', coupon_discount: 0, points_used: 0 };

function _computeIbEffectivePricing(subtotal) {
    const sub = Math.max(0, Math.round(Number(subtotal) || 0));
    const ship = window.calculateMallShippingFee(sub);
    const cDisc = Math.min(sub, Math.max(0, Math.round(Number(__ibPromoState.coupon_discount) || 0)));
    const maxPts = window.__MALL_USER_LOGGED_IN__
        ? Math.min(window.__MALL_USER_POINTS__ || 0, Math.max(0, sub - cDisc))
        : 0;
    const rawPts = Math.max(0, Math.round(Number(__ibPromoState.points_used) || 0));
    const ptsUsed = Math.min(maxPts, rawPts);
    __ibPromoState.points_used = ptsUsed;
    const total = Math.max(0, sub - cDisc - ptsUsed) + ship;
    const rate = window.getMallPointEarnRate ? window.getMallPointEarnRate() : 1;
    const earned = window.__MALL_USER_LOGGED_IN__ ? Math.floor(sub * rate / 100 + 1e-9) : 0;
    return { sub, ship, cDisc, ptsUsed, total, earned, maxPts };
}

function renderInstantBuySummary() {
    if (!pendingInstantBuyItem) return;
    const item = pendingInstantBuyItem;
    const sumEl = document.getElementById('instantBuyItemSummary');
    const subtotal = (Number(item.price) || 0) * (Number(item.quantity) || 1);
    const p = _computeIbEffectivePricing(subtotal);
    const shipText = p.ship === 0 ? '무료배송 0원' : `택배비 ${p.ship.toLocaleString()}원`;
    const discParts = [];
    if (p.cDisc > 0) discParts.push(`쿠폰 -${p.cDisc.toLocaleString()}원`);
    if (p.ptsUsed > 0) discParts.push(`포인트 -${p.ptsUsed.toLocaleString()}P`);
    const discTxt = discParts.length > 0 ? ` · ${discParts.join(' · ')}` : '';
    const earnTxt = p.earned > 0 ? ` <span class="ax-promo-summary-earn">(배송완료 시 +${p.earned.toLocaleString()}P 적립)</span>` : '';
    const safeImg = window.mallSafeImageUrl(item.image_url);
    const safeNum = Number(item.num) || 0;
    const safeQty = Number(item.quantity) || 1;
    const imgHtml = safeImg
        ? `<img src="${window.mallEscapeHtml(safeImg)}" alt="" style="width:60px; height:60px; border-radius:10px; object-fit:cover; border:1px solid var(--ax-border-subtle); flex-shrink:0;">`
        : `<div style="width:60px; height:60px; border-radius:10px; background:var(--ax-surface-tertiary); border:1px solid var(--ax-border-subtle); display:flex; align-items:center; justify-content:center; color:var(--ax-text-muted); flex-shrink:0;"><svg class="ax-icon-lg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M6 2 3 6v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2V6l-3-4Z"/><path d="M3 6h18"/><path d="M16 10a4 4 0 0 1-8 0"/></svg></div>`;
    if (sumEl) {
        sumEl.innerHTML = `
            ${imgHtml}
            <div style="flex:1; min-width:0; overflow-wrap:anywhere;">
                <div style="display:flex; align-items:center; gap:6px; margin-bottom:2px;">
                    <span class="ax-code-chip">#${safeNum}</span>
                    <span style="font-size:0.75rem; font-weight:700; color:var(--ax-accent-primary);">바로구매 상품</span>
                </div>
                <div style="font-size:0.94rem; font-weight:800; color:var(--ax-text-primary);">${window.mallEscapeHtml(item.name)}</div>
                <div style="font-size:0.8rem; color:var(--ax-text-secondary); margin-top:2px;">옵션: <strong>${window.mallEscapeHtml(item.color)} / ${window.mallEscapeHtml(item.size)}</strong> · 수량: <strong class="ax-num">${safeQty}개</strong></div>
                <div class="ax-num" style="font-size:0.94rem; font-weight:800; color:var(--ax-accent-primary); margin-top:4px;">총 결제금액: ${p.total.toLocaleString()}원 <span style="font-size:0.75rem; color:var(--ax-text-secondary); font-weight:600;">(상품 ${p.sub.toLocaleString()}원${discTxt} + ${shipText})</span>${earnTxt}</div>
            </div>
        `;
    }
    window.renderMallShippingGuideBox(document.getElementById('ibShippingGuide'), p.sub);
    const bankNoticeEl = document.getElementById('ibBankShippingNotice');
    if (bankNoticeEl) {
        bankNoticeEl.innerText = `입금 계좌 안내 (${p.ship === 0 ? '무료배송 적용' : `택배비 ${p.ship.toLocaleString()}원 포함`} 금액 입금)`;
    }
}

function onChangeInstantBuyOptionQty() {
    if (!pendingInstantBuyItem) return;
    const selEl = document.getElementById('ibOptionSelect');
    const qtyEl = document.getElementById('ibQtyInput');
    if (selEl && Array.isArray(pendingInstantBuyItem.options) && pendingInstantBuyItem.options.length > 0) {
        const opt = pendingInstantBuyItem.options[Number(selEl.value) || 0] || pendingInstantBuyItem.options[0];
        if (opt) {
            pendingInstantBuyItem.color = opt.color;
            pendingInstantBuyItem.size = opt.size;
        }
    }
    if (qtyEl) {
        pendingInstantBuyItem.quantity = Math.max(1, Math.min(99, Number(qtyEl.value) || 1));
    }
    renderInstantBuySummary();
}

let __instantBuyCatalogCache__ = null;

async function openQuickGuestBuyAnyWhere(sourcePage = 'MALL') {
    try {
        const cart = getMallCart();
        if (Array.isArray(cart) && cart.length > 0 && window.location.pathname.startsWith(window.__mallUrl('/auth/'))) {
            window.location.href = window.__mallUrl('/checkout');
            return;
        }
        if (!__instantBuyCatalogCache__) {
            const { ok, data } = await mallFetchJson('/api/catalog');
            __instantBuyCatalogCache__ = (ok && data && Array.isArray(data.products)) ? data.products : [];
        }
        if (!__instantBuyCatalogCache__ || __instantBuyCatalogCache__.length === 0) {
            window.location.href = window.__mallUrl('/');
            return;
        }
        const firstProd = __instantBuyCatalogCache__[0];
        const opts = (Array.isArray(firstProd.options) && firstProd.options.length > 0)
            ? firstProd.options
            : [{ color: '기본', size: 'FREE', stock: 10 }];
        const firstOpt = mallPickFirstAvailableOption(opts, 10);
        const effPrice = Number(firstProd.price || 0);

        const prodRow = document.getElementById('ibProductSelectorRow');
        const prodSel = document.getElementById('ibProductSelect');
        if (prodRow && prodSel && __instantBuyCatalogCache__.length > 1) {
            prodSel.innerHTML = __instantBuyCatalogCache__.map((p, idx) => {
                const pr = Number(p.price || 0);
                return `<option value="${idx}">#${Number(p.num) || 0}번 ${window.mallEscapeHtml(p.name)} (${pr.toLocaleString()}원)</option>`;
            }).join('');
            prodRow.style.display = 'block';
        }

        openInstantBuyModal({
            num: firstProd.num,
            name: firstProd.name,
            price: effPrice,
            consumer_price: firstProd.consumer_price,
            image_url: firstProd.image_url,
            color: firstOpt.color,
            size: firstOpt.size,
            quantity: 1,
            options: opts
        }, sourcePage);
    } catch (e) {
        window.location.href = window.__mallUrl('/');
    }
}

function onChangeInstantBuyProduct(idxStr) {
    if (!__instantBuyCatalogCache__) return;
    const prod = __instantBuyCatalogCache__[Number(idxStr) || 0];
    if (!prod) return;
    const opts = (Array.isArray(prod.options) && prod.options.length > 0)
        ? prod.options
        : [{ color: '기본', size: 'FREE', stock: 10 }];
    const firstOpt = mallPickFirstAvailableOption(opts, 10);
    const effPrice = Number(prod.price || 0);
    openInstantBuyModal({
        num: prod.num,
        name: prod.name,
        price: effPrice,
        consumer_price: prod.consumer_price,
        image_url: prod.image_url,
        color: firstOpt.color,
        size: firstOpt.size,
        quantity: 1,
        options: opts
    }, 'MALL');
}

let __ibSavedAddresses = [];
async function loadInstantBuyAddresses() {
    if (!window.__MALL_USER_LOGGED_IN__) return;
    const bar = document.getElementById('ibAddressBookBar');
    const sel = document.getElementById('ibAddressBookSelect');
    if (!bar || !sel) return;
    try {
        const { ok, data } = await mallFetchJson('/api/mypage/addresses');
        if (!ok || data.status !== 'ok' || !Array.isArray(data.addresses) || data.addresses.length === 0) {
            bar.classList.add('ax-is-hidden');
            return;
        }
        __ibSavedAddresses = data.addresses;
        sel.innerHTML = '<option value="">저장된 배송지 선택...</option>' + __ibSavedAddresses.map((a) => {
            const defTag = a.is_default ? '[기본] ' : '';
            const zipTxt = a.zipcode ? `[${a.zipcode}] ` : '';
            return `<option value="${Number(a.id)}">${window.mallEscapeHtml(defTag + (a.label || '배송지') + ' - ' + zipTxt + a.address)}</option>`;
        }).join('');
        bar.classList.remove('ax-is-hidden');
        if (!sel.dataset.boundChange) {
            sel.dataset.boundChange = '1';
            sel.addEventListener('change', () => {
                const chosen = __ibSavedAddresses.find((x) => Number(x.id) === Number(sel.value));
                if (!chosen) return;
                const nmEl = document.getElementById('ibBuyerName');
                const phEl = document.getElementById('ibBuyerPhone');
                const zpEl = document.getElementById('ibZipcode');
                const adEl = document.getElementById('ibAddress');
                const dtEl = document.getElementById('ibAddressDetail');
                if (nmEl && chosen.recipient_name) nmEl.value = chosen.recipient_name;
                if (phEl && chosen.recipient_phone) phEl.value = chosen.recipient_phone;
                if (zpEl) zpEl.value = chosen.zipcode || '';
                if (adEl && chosen.address) adEl.value = chosen.address;
                if (dtEl) dtEl.value = chosen.address_detail || '';
            });
        }
    } catch (e) {}
}

function openInstantBuyModal(item, sourcePage = 'LIVE') {
    pendingInstantBuyItem = Object.assign({}, item, { source_page: sourcePage });
    __ibPromoState = { coupon_code: '', coupon_discount: 0, points_used: 0 };
    const ibCInp = document.getElementById('ibCouponCode');
    const ibCClear = document.getElementById('btnIbClearCoupon');
    const ibCMsg = document.getElementById('ibCouponMessage');
    const ibPtsBox = document.getElementById('ibPointsBox');
    const ibPtsInp = document.getElementById('ibPointsUsed');
    const ibAvailPts = document.getElementById('ibAvailablePoints');
    if (ibCInp) ibCInp.value = '';
    if (ibCClear) ibCClear.classList.add('ax-is-hidden');
    if (ibCMsg) {
        ibCMsg.textContent = '';
        ibCMsg.className = 'ax-promo-feedback';
    }
    if (ibPtsInp) ibPtsInp.value = '0';
    if (ibAvailPts) ibAvailPts.textContent = `${(window.__MALL_USER_POINTS__ || 0).toLocaleString()}P`;
    if (ibPtsBox) ibPtsBox.classList.toggle('ax-is-hidden', !window.__MALL_USER_LOGGED_IN__);
    const optRow = document.getElementById('ibOptionQtyRow');
    const selEl = document.getElementById('ibOptionSelect');
    const qtyEl = document.getElementById('ibQtyInput');
    if (optRow && selEl && qtyEl) {
        const opts = Array.isArray(item.options) && item.options.length > 0
            ? item.options
            : [{ color: item.color || '기본', size: item.size || 'FREE', stock: 99 }];
        pendingInstantBuyItem.options = opts;
        selEl.innerHTML = opts.map((o, idx) => {
            const isSelected = (o.color === item.color && o.size === item.size);
            const optStock = Number(o.stock) || 0;
            const disabled = optStock <= 0 ? 'disabled' : '';
            const stockTxt = optStock <= 0 ? ' - 품절' : ` (잔여 ${optStock}개)`;
            return `<option value="${idx}" ${isSelected ? 'selected' : ''} ${disabled}>${window.mallEscapeHtml(o.color)} / ${window.mallEscapeHtml(o.size)}${stockTxt}</option>`;
        }).join('');
        qtyEl.value = String(Math.max(1, Number(item.quantity) || 1));
        optRow.style.display = 'grid';
    }
    renderInstantBuySummary();
    if (window.__MALL_USER_LOGGED_IN__) {
        loadInstantBuyAddresses();
    } else {
        const savedBuyer = mallReadStorageJson('local', window.tenantStorageKey('mall_last_buyer_v1'), {});
        if (savedBuyer && typeof savedBuyer === 'object') {
            if (savedBuyer.name) document.getElementById('ibBuyerName').value = savedBuyer.name;
            if (savedBuyer.phone) document.getElementById('ibBuyerPhone').value = savedBuyer.phone;
            if (savedBuyer.zipcode) {
                const zipEl = document.getElementById('ibZipcode');
                if (zipEl) zipEl.value = savedBuyer.zipcode;
            }
            if (savedBuyer.address) document.getElementById('ibAddress').value = savedBuyer.address;
            if (savedBuyer.address_detail) document.getElementById('ibAddressDetail').value = savedBuyer.address_detail;
        }
    }
    const modal = document.getElementById('instantBuyModal');
    if (modal) modal.style.display = 'flex';
}

function closeInstantBuyModal() {
    const modal = document.getElementById('instantBuyModal');
    if (modal) modal.style.display = 'none';
    const prodRow = document.getElementById('ibProductSelectorRow');
    if (prodRow) prodRow.style.display = 'none';
    pendingInstantBuyItem = null;
}

function handleDialogBackdropPointerDown(ev, backdropEl) {
    if (!backdropEl) return;
    backdropEl.dataset.backdropPointerDown = (ev.target === backdropEl) ? '1' : '0';
}

function handleDialogBackdropPointerUp(ev, backdropEl) {
    if (!backdropEl) return;
    if (ev.target !== backdropEl) {
        backdropEl.dataset.backdropPointerDown = '0';
    }
}

function handleDialogBackdropClick(ev, backdropEl, closeFn) {
    if (!backdropEl) return;
    const startedOnBackdrop = backdropEl.dataset.backdropPointerDown === '1';
    backdropEl.dataset.backdropPointerDown = '0';
    if (startedOnBackdrop && ev.target === backdropEl && typeof closeFn === 'function') {
        closeFn();
    }
}

function copyMallBankAccount() {
    const acc = __mallBankInfo.account || '';
    const fullDesc = `${__mallBankInfo.name} ${acc} ${__mallBankInfo.holder}`.trim();
    if (!acc) return;
    if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(acc).then(() => {
            showMallToast(`입금 계좌번호(${fullDesc})가 복사되었습니다.`);
        }).catch(() => {
            showMallToast(`입금 계좌: ${fullDesc}`);
        });
    } else {
        showMallToast(`입금 계좌: ${fullDesc}`);
    }
}

async function submitInstantBuyOrder(e) {
    e.preventDefault();
    if (!pendingInstantBuyItem) return;
    const btn = document.getElementById('ibSubmitBtn');
    const buyer_name = document.getElementById('ibBuyerName').value.trim();
    const buyer_phone = document.getElementById('ibBuyerPhone').value.trim();
    const zipcode = (document.getElementById('ibZipcode')?.value || '').trim();
    const address = document.getElementById('ibAddress').value.trim();
    const address_detail = document.getElementById('ibAddressDetail').value.trim();
    const delivery_memo = document.getElementById('ibMemo').value.trim();
    const payment_method = document.getElementById('ibPaymentMethod').value;
    const depositor_name = (document.getElementById('ibDepositorName')?.value || '').trim();
    const cash_receipt_type = (document.getElementById('ibCashReceiptType')?.value || 'NONE').trim();
    const cash_receipt_no = (document.getElementById('ibCashReceiptNo')?.value || '').trim();
    const guestPwEl = document.getElementById('ibGuestPassword');
    const guest_password = guestPwEl ? guestPwEl.value.trim() : '';

    if (payment_method === 'BANK' && cash_receipt_type !== 'NONE' && !cash_receipt_no) {
        alert('현금영수증 발급번호를 입력해 주세요.');
        document.getElementById('ibCashReceiptNo')?.focus();
        return;
    }

    if (!window.__MALL_USER_LOGGED_IN__ && guest_password.length < 4) {
        alert('비회원 주문 조회 시 사용할 비밀번호를 4자 이상 입력해 주세요.');
        if (guestPwEl) guestPwEl.focus();
        return;
    }

    mallWriteStorageJson('local', window.tenantStorageKey('mall_last_buyer_v1'), {
        name: buyer_name, phone: buyer_phone, zipcode: zipcode, address: address, address_detail: address_detail
    });

    try {
        if (btn) {
            btn.disabled = true;
            btn.innerText = '주문 처리 중...';
        }
        const { ok, data } = await mallFetchJson('/api/orders/create', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                buyer_name,
                buyer_phone,
                zipcode,
                address,
                address_detail,
                delivery_memo,
                payment_method,
                depositor_name: payment_method === 'BANK' ? depositor_name : '',
                cash_receipt_type: payment_method === 'BANK' ? cash_receipt_type : 'NONE',
                cash_receipt_no: payment_method === 'BANK' && cash_receipt_type !== 'NONE' ? cash_receipt_no : '',
                guest_password,
                coupon_code: __ibPromoState.coupon_code || '',
                points_used: window.__MALL_USER_LOGGED_IN__ ? Math.max(0, Number(__ibPromoState.points_used) || 0) : 0,
                live_order_token: window.__LIVE_ORDER_TOKEN__ || '',
                source_page: pendingInstantBuyItem.source_page || 'LIVE',
                items: [{
                    num: pendingInstantBuyItem.num,
                    color: pendingInstantBuyItem.color,
                    size: pendingInstantBuyItem.size,
                    quantity: pendingInstantBuyItem.quantity
                }]
            })
        });
        if (!ok || data.status !== 'ok') {
            alert((data && data.message) || '주문에 실패했습니다.');
            return;
        }
        const orderSrc = String(pendingInstantBuyItem.source_page || 'LIVE').toUpperCase();
        closeInstantBuyModal();
        if (!window.__MALL_USER_LOGGED_IN__) {
            mallWriteStorageJson('session', window.tenantStorageKey('mall_last_guest_lookup_v1'), {
                order_code: data.order.order_code,
                buyer_phone: buyer_phone,
                guest_password: guest_password
            });
        }
        showMallToast(`주문 완료! 주문번호 [${data.order.order_code}] · 총 ${data.order.total_amount.toLocaleString()}원 (${__mallBankInfo.name} ${__mallBankInfo.account} ${__mallBankInfo.holder})`);
        if (typeof onLiveOrderCompleted === 'function') {
            onLiveOrderCompleted(data.order);
        } else if (orderSrc !== 'LIVE') {
            const nextUrl = window.__mallUrl(data.redirect_url || ('/order-complete/' + encodeURIComponent(data.order.order_code)));
            setTimeout(() => {
                window.location.href = nextUrl;
            }, 900);
        }
    } catch (err) {
        alert('주문 요청 중 오류가 발생했습니다: ' + err.message);
    } finally {
        if (btn) {
            btn.disabled = false;
            btn.innerText = '지금 바로 주문 완료하기';
        }
    }
}

// 전역 CSR 경량 상태 반영기 (네비게이션 라이브 메뉴 활성/방송중 배지 및 상품 실시간 재고 동기화)
let __mallLastIsLive = Boolean(mallParseDataset(__baseBootEl, 'isLive', false));
window.__mallApplyLiteState = function (state) {
    if (!state || typeof state !== 'object') return;
    const isLive = Boolean(state.is_live);
    const navSlot = document.getElementById('mallNavLiveSlot');
    if (navSlot && isLive !== __mallLastIsLive) {
        const isLiveNav = navSlot.getAttribute('data-active-nav') === 'live';
        if (isLive) {
            navSlot.innerHTML = `<a href="${window.mallEscapeHtml(window.__mallUrl('/live'))}" class="ax-nav-link ax-nav-live ${isLiveNav ? 'active' : ''}"><span class="ax-live-dot"></span><span>라이브 커머스</span><span class="ax-nav-status-tag">방송중</span></a>`;
        } else {
            navSlot.innerHTML = `<span class="ax-nav-link ax-nav-disabled" role="link" aria-disabled="true" title="현재 진행 중인 라이브가 없습니다"><svg class="ax-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect width="18" height="14" x="3" y="5" rx="2"/><path d="m10 9 5 3-5 3Z"/></svg><span>라이브 커머스</span></span>`;
        }
    }
    const mobLiveSlot = document.getElementById('mallMobileLiveSlot');
    if (mobLiveSlot && isLive !== __mallLastIsLive) {
        const isMobLive = mobLiveSlot.getAttribute('data-active-nav') === 'live';
        if (isLive) {
            mobLiveSlot.innerHTML = `<a href="${window.mallEscapeHtml(window.__mallUrl('/live'))}" class="ax-mobile-tab-item ax-mobile-tab-live ${isMobLive ? 'active' : ''}"><span class="ax-mobile-tab-live-wrap"><svg class="ax-mobile-tab-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect width="18" height="14" x="3" y="5" rx="2"/><path d="m10 9 5 3-5 3Z"/></svg><span class="ax-live-dot ax-mobile-tab-dot"></span></span><span>라이브</span></a>`;
        } else {
            mobLiveSlot.innerHTML = `<span class="ax-mobile-tab-item is-disabled" role="link" aria-disabled="true" title="현재 진행 중인 라이브가 없습니다"><svg class="ax-mobile-tab-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect width="18" height="14" x="3" y="5" rx="2"/><path d="m10 9 5 3-5 3Z"/></svg><span>라이브</span></span>`;
        }
    }
    __mallLastIsLive = isLive;

    // 스토어 홈 상품 카드 실시간 재고 CSR 반영
    if (state.product_stocks && typeof state.product_stocks === 'object') {
        document.querySelectorAll('[data-csr-stock-num]').forEach(el => {
            const num = el.getAttribute('data-csr-stock-num');
            const cat = el.getAttribute('data-csr-cat') || '';
            const meta = state.product_stocks[num];
            if (meta) {
                el.innerText = `${cat} · 잔여 ${Number(meta.total_stock || 0)}개`;
            }
        });
    }
};

document.addEventListener('keydown', (ev) => {
    if (ev.key === 'Escape') {
        const modal = document.getElementById('instantBuyModal');
        if (modal && modal.style.display === 'flex') {
            closeInstantBuyModal();
        }
    }
});

document.addEventListener('DOMContentLoaded', async () => {
    updateNavCartBadge();
    window.renderMallRecentBar();
    const recentToggleBtn = document.getElementById('btnToggleRecentBar');
    if (recentToggleBtn) {
        recentToggleBtn.addEventListener('click', () => {
            const bar = document.getElementById('mallRecentViewedBar');
            if (!bar) return;
            const collapsed = bar.classList.toggle('is-collapsed');
            recentToggleBtn.textContent = collapsed ? '펼치기' : '접기';
        });
    }
    const recentClearBtn = document.getElementById('btnClearRecentBar');
    if (recentClearBtn) {
        recentClearBtn.addEventListener('click', () => {
            mallRemoveStorageItem('local', MALL_RECENT_KEY);
            window.renderMallRecentBar();
        });
    }
    if (window.__MALL_USER_LOGGED_IN__) {
        const guestNums = _getGuestWishlistNums();
        if (guestNums.length > 0) {
            try {
                const { ok, data } = await mallFetchJson('/api/wishlist/sync', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ product_nums: guestNums })
                });
                if (ok && data.status === 'ok') {
                    __mallWishlistNums = _normalizeWishNums(data.product_nums || []);
                    mallRemoveStorageItem('local', MALL_WISHLIST_KEY);
                    if (typeof window.__onMallWishlistSynced === 'function') {
                        window.__onMallWishlistSynced(__mallWishlistNums);
                    }
                }
            } catch (e) { }
        }
    }
    window.syncMallWishlistUI();
    _initHeaderProductSearch();
    document.addEventListener('click', (ev) => {
        const disabledTab = ev.target && ev.target.closest ? ev.target.closest('.ax-mobile-tab-item.is-disabled, .ax-nav-link.ax-nav-disabled') : null;
        if (disabledTab) {
            showMallToast('현재 진행 중인 라이브가 없습니다.');
        }
    });
    // /live 이외의 페이지에서도 SSE로 방송 시작/종료 및 재고 변동을 초경량 CSR 구독
    const livePath = window.__mallUrl ? window.__mallUrl('/live') : '/live';
    if (window.location.pathname !== '/live' && window.location.pathname !== livePath && window.EventSource) {
        try {
            const es = new EventSource('/api/live/stream');
            es.addEventListener('live_state', (ev) => {
                try { window.__mallApplyLiteState(JSON.parse(ev.data)); } catch (e) { }
            });
            const _closeMallEs = () => {
                try { es.close(); } catch (e) { }
            };
            window.addEventListener('pagehide', _closeMallEs);
            window.addEventListener('beforeunload', _closeMallEs);
        } catch (e) { }
    }
});

function _initHeaderProductSearch() {
    const formEl = document.getElementById('headerSearchForm');
    const inputEl = document.getElementById('headerSearchInput');
    const clearBtn = document.getElementById('headerSearchClearBtn');
    const submitBtn = document.getElementById('headerSearchSubmitBtn');
    const dropEl = document.getElementById('headerSearchDropdown');
    if (!formEl || !inputEl || !dropEl) return;

    let debounceTimer = null;
    let activeIdx = -1;
    let currentQuery = '';

    function syncClearBtn() {
        if (!clearBtn) return;
        clearBtn.classList.toggle('ax-is-hidden', !inputEl.value.trim());
    }

    function hideDropdown() {
        dropEl.classList.add('ax-is-hidden');
        activeIdx = -1;
    }

    function highlightOption(nextIdx) {
        const opts = Array.from(dropEl.querySelectorAll('[data-suggest-href]'));
        if (opts.length === 0) {
            activeIdx = -1;
            return;
        }
        if (nextIdx < 0) nextIdx = opts.length - 1;
        if (nextIdx >= opts.length) nextIdx = 0;
        activeIdx = nextIdx;
        opts.forEach((el, idx) => el.classList.toggle('is-active', idx === activeIdx));
    }

    function renderSuggestions(queryText, payload) {
        const items = (payload && Array.isArray(payload.items)) ? payload.items : [];
        const total = Number((payload && payload.total) || items.length);
        const esc = window.mallEscapeHtml;
        if (items.length === 0) {
            dropEl.innerHTML = `<div class="ax-search-suggest-empty">'<strong>${esc(queryText)}</strong>'에 해당하는 상품이 없습니다.</div>`;
            dropEl.classList.remove('ax-is-hidden');
            activeIdx = -1;
            return;
        }
        const listHtml = items.map((it, idx) => {
            const safeImg = window.mallSafeImageUrl(it.image_url);
            const thumb = safeImg
                ? `<img src="${esc(safeImg)}" alt="" class="ax-search-suggest-thumb">`
                : `<span class="ax-search-suggest-thumb ax-search-suggest-thumb-empty"><svg class="ax-icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M6 2 3 6v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2V6l-3-4Z"/><path d="M3 6h18"/></svg></span>`;
            const discBadge = Number(it.discount_rate) > 0
                ? `<span class="ax-discount-pct ax-num" style="font-size:0.74rem;">${Number(it.discount_rate)}%</span>`
                : '';
            const prodHref = window.__mallUrl('/product/' + Number(it.num));
            return `
                <a href="${esc(prodHref)}" class="ax-search-suggest-item" role="option" data-suggest-href="${esc(prodHref)}" data-suggest-idx="${idx}">
                    ${thumb}
                    <div class="ax-search-suggest-info">
                        <div class="ax-search-suggest-meta ax-num">#${Number(it.num)} · ${esc(it.category_label)}</div>
                        <div class="ax-search-suggest-title">${esc(it.name)}</div>
                    </div>
                    <div class="ax-search-suggest-price">
                        ${discBadge}
                        <strong class="ax-num">${mallFormatWon(it.price)}</strong>
                    </div>
                </a>`;
        }).join('');
        const allHref = window.__mallUrl('/?q=' + encodeURIComponent(queryText));
        dropEl.innerHTML = `${listHtml}<a href="${esc(allHref)}" class="ax-search-suggest-footer" data-suggest-href="${esc(allHref)}">'<strong>${esc(queryText)}</strong>' 전체 검색 결과 보기 (<span class="ax-num">${total}</span>건)</a>`;
        dropEl.classList.remove('ax-is-hidden');
        activeIdx = -1;
    }

    async function querySuggest(rawVal) {
        const q = String(rawVal || '').trim();
        currentQuery = q;
        if (!q) {
            hideDropdown();
            return;
        }
        try {
            const { ok, data } = await mallFetchJson('/api/search/suggest?q=' + encodeURIComponent(q) + '&limit=6', { cache: 'no-store' });
            if (!ok) return;
            if (inputEl.value.trim() !== q) return;
            renderSuggestions(q, data);
        } catch (e) { }
    }

    syncClearBtn();

    inputEl.addEventListener('input', () => {
        syncClearBtn();
        clearTimeout(debounceTimer);
        const q = inputEl.value.trim();
        if (!q) {
            hideDropdown();
            return;
        }
        debounceTimer = setTimeout(() => querySuggest(q), 180);
    });

    inputEl.addEventListener('focus', () => {
        const q = inputEl.value.trim();
        if (q && dropEl.innerHTML.trim() && currentQuery === q) {
            dropEl.classList.remove('ax-is-hidden');
        }
    });

    inputEl.addEventListener('keydown', (ev) => {
        const isOpen = !dropEl.classList.contains('ax-is-hidden');
        if (ev.key === 'Escape') {
            hideDropdown();
            return;
        }
        if (ev.key === 'ArrowDown') {
            ev.preventDefault();
            if (!isOpen && inputEl.value.trim()) {
                querySuggest(inputEl.value.trim());
            } else if (isOpen) {
                highlightOption(activeIdx + 1);
            }
            return;
        }
        if (ev.key === 'ArrowUp' && isOpen) {
            ev.preventDefault();
            highlightOption(activeIdx - 1);
            return;
        }
        if (ev.key === 'Enter' && isOpen && activeIdx >= 0) {
            const activeEl = dropEl.querySelector(`[data-suggest-idx="${activeIdx}"]`);
            if (activeEl && activeEl.getAttribute('href')) {
                ev.preventDefault();
                window.location.href = activeEl.getAttribute('href');
            }
        }
    });

    formEl.addEventListener('submit', (ev) => {
        const q = inputEl.value.trim();
        if (!q) {
            ev.preventDefault();
            hideDropdown();
            const homePath = window.__mallUrl('/');
            if ((window.location.pathname === homePath || window.location.pathname === homePath + '/') && new URLSearchParams(window.location.search).get('q')) {
                window.location.href = homePath;
            } else {
                inputEl.focus();
            }
            return;
        }
        inputEl.value = q;
    });

    if (clearBtn) {
        clearBtn.addEventListener('click', () => {
            inputEl.value = '';
            syncClearBtn();
            hideDropdown();
            if (new URLSearchParams(window.location.search).get('q')) {
                window.location.href = window.__mallUrl('/');
                return;
            }
            inputEl.focus();
        });
    }

    if (submitBtn) {
        submitBtn.addEventListener('click', () => {
            const q = inputEl.value.trim();
            if (!q) {
                hideDropdown();
                inputEl.focus();
                return;
            }
            inputEl.value = q;
            if (typeof formEl.requestSubmit === 'function') {
                formEl.requestSubmit();
            } else {
                formEl.submit();
            }
        });
    }

    document.addEventListener('click', (ev) => {
        if (!formEl.contains(ev.target)) {
            hideDropdown();
        }
    });
}

(function initInstantBuyBankExtras() {
    const pmSel = document.getElementById('ibPaymentMethod');
    const bankExtras = document.getElementById('ibBankExtras');
    const crSel = document.getElementById('ibCashReceiptType');
    const crNoWrap = document.getElementById('ibCashReceiptNoWrap');
    const crNoInput = document.getElementById('ibCashReceiptNo');
    function syncIbPayUi() {
        const isBank = !pmSel || pmSel.value === 'BANK';
        if (bankExtras) bankExtras.classList.toggle('ax-is-hidden', !isBank);
        const needsCrNo = isBank && crSel && crSel.value !== 'NONE';
        if (crNoWrap) crNoWrap.classList.toggle('ax-is-hidden', !needsCrNo);
        if (crNoInput) crNoInput.required = Boolean(needsCrNo);
    }
    if (pmSel) pmSel.addEventListener('change', syncIbPayUi);
    if (crSel) crSel.addEventListener('change', syncIbPayUi);
    syncIbPayUi();

    const ibApplyBtn = document.getElementById('btnIbApplyCoupon');
    const ibClearBtn = document.getElementById('btnIbClearCoupon');
    const ibCouponInp = document.getElementById('ibCouponCode');
    const ibCouponMsg = document.getElementById('ibCouponMessage');
    const ibPtsInp = document.getElementById('ibPointsUsed');
    const ibUseAllBtn = document.getElementById('btnIbUseAllPoints');

    async function applyIbCoupon() {
        if (!pendingInstantBuyItem) return;
        const code = (ibCouponInp?.value || '').trim().toUpperCase();
        if (!code) {
            if (ibCouponMsg) {
                ibCouponMsg.textContent = '쿠폰 코드를 입력해 주세요.';
                ibCouponMsg.className = 'ax-promo-feedback is-err';
            }
            return;
        }
        const sub = (Number(pendingInstantBuyItem.price) || 0) * (Number(pendingInstantBuyItem.quantity) || 1);
        try {
            const { ok, data } = await mallFetchJson('/api/coupons/validate', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    code,
                    subtotal: sub,
                    source_page: pendingInstantBuyItem.source_page || 'LIVE'
                })
            });
            if (!ok || !data.valid) {
                __ibPromoState.coupon_code = '';
                __ibPromoState.coupon_discount = 0;
                if (ibClearBtn) ibClearBtn.classList.add('ax-is-hidden');
                if (ibCouponMsg) {
                    ibCouponMsg.textContent = (data && data.message) || '사용할 수 없는 쿠폰입니다.';
                    ibCouponMsg.className = 'ax-promo-feedback is-err';
                }
                renderInstantBuySummary();
                return;
            }
            __ibPromoState.coupon_code = data.coupon ? data.coupon.code : code;
            __ibPromoState.coupon_discount = Number(data.discount_amount || 0);
            if (ibCouponInp) ibCouponInp.value = __ibPromoState.coupon_code;
            if (ibClearBtn) ibClearBtn.classList.remove('ax-is-hidden');
            if (ibCouponMsg) {
                ibCouponMsg.textContent = `적용 완료 (-${__ibPromoState.coupon_discount.toLocaleString()}원)`;
                ibCouponMsg.className = 'ax-promo-feedback is-ok';
            }
            renderInstantBuySummary();
        } catch (err) {
            if (ibCouponMsg) {
                ibCouponMsg.textContent = '쿠폰 검증 요청 중 오류가 발생했습니다.';
                ibCouponMsg.className = 'ax-promo-feedback is-err';
            }
        }
    }

    if (ibApplyBtn) ibApplyBtn.addEventListener('click', applyIbCoupon);
    if (ibClearBtn) {
        ibClearBtn.addEventListener('click', () => {
            __ibPromoState.coupon_code = '';
            __ibPromoState.coupon_discount = 0;
            if (ibCouponInp) ibCouponInp.value = '';
            ibClearBtn.classList.add('ax-is-hidden');
            if (ibCouponMsg) {
                ibCouponMsg.textContent = '';
                ibCouponMsg.className = 'ax-promo-feedback';
            }
            renderInstantBuySummary();
        });
    }
    if (ibPtsInp) {
        ibPtsInp.addEventListener('input', () => {
            __ibPromoState.points_used = Math.max(0, Math.floor(Number(ibPtsInp.value) || 0));
            renderInstantBuySummary();
        });
    }
    if (ibUseAllBtn) {
        ibUseAllBtn.addEventListener('click', () => {
            if (!pendingInstantBuyItem) return;
            const sub = (Number(pendingInstantBuyItem.price) || 0) * (Number(pendingInstantBuyItem.quantity) || 1);
            const maxP = Math.min(window.__MALL_USER_POINTS__ || 0, Math.max(0, sub - (__ibPromoState.coupon_discount || 0)));
            __ibPromoState.points_used = maxP;
            if (ibPtsInp) ibPtsInp.value = String(maxP);
            renderInstantBuySummary();
        });
    }
})();
