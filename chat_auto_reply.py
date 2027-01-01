# -*- coding: utf-8 -*-
"""
비용 0원 오프라인 문맥 기반 채팅 자동 답변 엔진 (chat_auto_reply.py)
- 외부 AI/LLM(OpenAI 등) API 호출 0회 (Pure Python 문맥 해석 + 규칙 매칭 + 템플릿 치환)
- 현재 핀 고정 상품, 채팅 언급 상품, 최근 N초 동일 시청자 대화 문맥, 실시간 옵션 재고/정책 자동 바인딩
- 3단 모드(OFF / ASSIST / AUTO), 유형별 토글, 규칙별 ON/OFF, 스마트 쿨다운(도배 방지), 테넌트 격리 지원
"""

import re
import time
from threading import RLock
from typing import Any, Dict, List, Optional, Tuple

import database


DEFAULT_AUTO_REPLY_CONFIG: Dict[str, Any] = {
    "mode": "AUTO",  # "OFF" | "ASSIST" | "AUTO"
    "enable_question": True,
    "enable_order": True,
    "enable_greeting": False,
    "enable_new_user_welcome": True,
    "welcome_message_template": "{user}님, 어서오세요! 오늘 라이브 편하게 구경하시고 궁금한 점은 언제든 채팅 남겨주세요 😊",
    "enable_purchase_reply": True,
    "purchase_link_url": "",
    "purchase_reply_template": "{user}님, 아래 링크에서 바로 구매하실 수 있어요! 👉 {purchase_link}",
    "product_reply_target": "PROMPTER",  # "PROMPTER" | "BOTH" | "CHAT"
    "enable_policy_faq": True,
    "shipping_policy_reply": "",
    "exchange_policy_reply": "",
    "enable_praise_reply": True,
    "praise_reply_template": "{user}님, 따뜻한 응원 정말 감사합니다! 오늘도 좋은 혜택으로 보답할게요 💖",
    "praise_cooldown_sec": 25,
    "default_cooldown_sec": 15,
    "user_cooldown_sec": 10,
    "context_memory_sec": 60,
    "sync_obs_ticker": False,
}

TEMPLATE_VARIABLES: List[Dict[str, str]] = [
    {"key": "user", "label": "시청자 닉네임", "example": "민지"},
    {"key": "purchase_link", "label": "대표 구매 링크", "example": "https://example.com/mall"},
    {"key": "product", "label": "해석된 상품명", "example": "1번 기모 후드"},
    {"key": "product_num", "label": "상품 번호", "example": "1"},
    {"key": "price", "label": "일반 판매가", "example": "49,000원"},
    {"key": "live_price", "label": "라이브 특가", "example": "34,900원"},
    {"key": "discount_rate", "label": "할인율", "example": "29%"},
    {"key": "specs", "label": "사양/소재/사이즈", "example": "면 100%, 오버핏"},
    {"key": "total_stock", "label": "전체 잔여 재고", "example": "24개"},
    {"key": "option_name", "label": "감지된 옵션", "example": "블랙 / L"},
    {"key": "option_stock", "label": "옵션 실시간 재고", "example": "7개 남음"},
    {"key": "available_options", "label": "구매 가능 옵션", "example": "블랙 M(5), 블랙 L(7)"},
    {"key": "shipping_info", "label": "배송 안내", "example": "오후 3시 이전 당일 출고"},
    {"key": "exchange_info", "label": "교환·반품 안내", "example": "수령 후 7일 이내 가능"},
    {"key": "as_info", "label": "A/S 안내", "example": "구매 후 6개월 무상 수선"},
]

_PRODUCT_DEPENDENT_VARS = {
    "product",
    "product_num",
    "price",
    "live_price",
    "discount_rate",
    "specs",
    "total_stock",
    "option_stock",
    "available_options",
}

DEFAULT_PRESET_RULES: List[Dict[str, Any]] = [
    {
        "name": "주문 접수 완료 안내",
        "category": "ORDER",
        "is_enabled": True,
        "priority": 95,
        "match_mode": "ANY",
        "keywords": ["주문", "살게요", "구매", "할게요", "주세요", "신청", "개요"],
        "exclude_keywords": ["주문방법", "어떻게 주문", "주문 어떻게"],
        "reply_template": "{user}님, {product} ({option_name}) 주문 정상 접수되었습니다! 관리자 확인 후 안내드릴게요.",
        "fallback_reply": "{user}님, 주문 정상 접수되었습니다! 관리자 확인 후 안내드리겠습니다.",
        "cooldown_sec": 0,
        "require_product_context": False,
        "is_preset": True,
    },
    {
        "name": "가격·라이브특가 안내",
        "category": "QUESTION",
        "is_enabled": True,
        "priority": 90,
        "match_mode": "ANY",
        "keywords": ["가격", "얼마", "특가", "라방가", "라이브가", "할인", "세일", "쿠폰"],
        "exclude_keywords": ["주문할", "살게요", "구매할", "개주세요", "벌주세요"],
        "reply_template": "{user}님, {product} 라이브 특가는 {live_price} (정가 {price})입니다!",
        "fallback_reply": "{user}님, 방송 화면에 표시된 상품별 라이브 특가 가격을 확인해 주세요!",
        "cooldown_sec": 15,
        "require_product_context": False,
        "is_preset": True,
    },
    {
        "name": "실시간 옵션 재고 확인",
        "category": "QUESTION",
        "is_enabled": True,
        "priority": 88,
        "match_mode": "ANY",
        "keywords": ["재고", "남았", "남아", "품절", "매진", "솔드아웃", "수량", "몇개", "재입고"],
        "exclude_keywords": ["주문할", "살게요", "구매할"],
        "reply_template": "{user}님, {product} {option_name} 현재 {option_stock}입니다. (구매 가능: {available_options})",
        "fallback_reply": "{user}님, 궁금하신 상품 번호와 옵션을 함께 남겨주시면 실시간 재고를 바로 확인해 드릴게요!",
        "cooldown_sec": 12,
        "require_product_context": False,
        "is_preset": True,
    },
    {
        "name": "사이즈·소재·스펙 안내",
        "category": "QUESTION",
        "is_enabled": True,
        "priority": 80,
        "match_mode": "ANY",
        "keywords": ["사이즈", "핏", "기장", "총장", "키", "몸무게", "소재", "원단", "재질", "스펙", "사양", "두께", "비침", "세탁"],
        "exclude_keywords": ["주문할", "살게요", "구매할", "개주세요", "벌주세요"],
        "reply_template": "{user}님, {product} 상세 안내: {specs}",
        "fallback_reply": "{user}님, 보통 정사이즈를 추천드리며 넉넉한 핏을 원하시면 한 사이즈 업을 권장합니다!",
        "cooldown_sec": 15,
        "require_product_context": False,
        "is_preset": True,
    },
    {
        "name": "배송·출고 안내",
        "category": "QUESTION",
        "is_enabled": True,
        "priority": 75,
        "match_mode": "ANY",
        "keywords": ["배송", "출고", "발송", "택배", "언제와", "언제오", "언제도착", "무료배송", "배송비", "무배", "합배송", "당일출고"],
        "exclude_keywords": [],
        "reply_template": "{user}님, 배송 안내드립니다: {shipping_info}",
        "fallback_reply": "{user}님, 오후 3시 이전 결제 완료 건은 당일 출고됩니다! 자세한 배송 정책은 상세 페이지를 확인해 주세요.",
        "cooldown_sec": 20,
        "require_product_context": False,
        "is_preset": True,
    },
    {
        "name": "교환·반품·A/S 안내",
        "category": "QUESTION",
        "is_enabled": True,
        "priority": 70,
        "match_mode": "ANY",
        "keywords": ["교환", "반품", "환불", "취소", "수선", "as", "a/s", "불량"],
        "exclude_keywords": [],
        "reply_template": "{user}님, 교환/반품 안내드립니다: {exchange_info}",
        "fallback_reply": "{user}님, 수령 후 7일 이내 교환/반품 신청이 가능하며 자세한 기준은 상품 상세 안내를 참고해 주세요.",
        "cooldown_sec": 20,
        "require_product_context": False,
        "is_preset": True,
    },
    {
        "name": "주문 방법 안내",
        "category": "QUESTION",
        "is_enabled": True,
        "priority": 65,
        "match_mode": "ANY",
        "keywords": ["주문방법", "어떻게주문", "주문어떻게", "구매링크", "주문링크", "계좌", "입금", "결제방법", "어디로"],
        "exclude_keywords": [],
        "reply_template": "{user}님, 채팅창에 [상품번호/색상/사이즈/수량]을 남겨주시거나 하단 쇼핑몰 링크에서 바로 주문하실 수 있어요!",
        "fallback_reply": "{user}님, 채팅창에 [상품번호/색상/사이즈/수량]을 남겨주시거나 하단 쇼핑몰 링크에서 바로 주문하실 수 있어요!",
        "cooldown_sec": 20,
        "require_product_context": False,
        "is_preset": True,
    },
    {
        "name": "첫 인사·환영",
        "category": "GREETING",
        "is_enabled": False,
        "priority": 40,
        "match_mode": "ANY",
        "keywords": ["안녕하세요", "안녕하세여", "반가워요", "반갑습니다", "하이", "처음왔", "어서오"],
        "exclude_keywords": [],
        "reply_template": "{user}님, 어서오세요! 오늘 방송 편하게 구경하시고 궁금한 점은 언제든 채팅 남겨주세요 😊",
        "fallback_reply": "{user}님, 어서오세요! 오늘 방송 편하게 구경하시고 궁금한 점은 언제든 채팅 남겨주세요 😊",
        "cooldown_sec": 30,
        "require_product_context": False,
        "is_preset": True,
    },
]

_COLOR_TOKENS = (
    "블랙", "검정", "화이트", "흰색", "아이보리", "베이지", "네이비",
    "그레이", "회색", "연청", "진청", "차콜", "브라운", "카키",
    "핑크", "소라", "민트", "오트밀", "크림",
)
_SIZE_ALPHA_RE = re.compile(
    r"(?<![A-Za-z0-9])(3XL|2XL|XXL|XL|FREE|XS|S|M|L)(?![A-Za-z0-9])",
    re.IGNORECASE,
)
_SIZE_NUM_RE = re.compile(r"(?<!\d)(44|55|66|77|88)(?!\d)")
_PROD_NUM_RE = re.compile(r"(?:#|(?<!\d))(\d{1,3})\s*번")
_PROD_HASH_RE = re.compile(r"#(\d{1,3})(?!\d)")
_QTY_RE = re.compile(r"(\d+)\s*(?:개|벌|장|EA|ea|pcs|세트|박스)")
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_TEMPLATE_VAR_RE = re.compile(r"\{([a-z_]+)\}")

_DIRECT_ORDER_PHRASES = (
    "주문할", "주문하", "주문요", "주문합", "살게요", "살게", "구매할",
    "구매요", "구매합", "개주세요", "벌주세요", "장주세요", "하나주세요",
    "두개주세요", "세개주세요", "주세요",
)
_ORDER_KEYWORDS = (
    "주문", "살게요", "할게요", "구매", "개요", "주세요", "신청",
)
_QUESTION_KEYWORDS = (
    "?", "언제", "얼마", "가격", "배송", "출고", "택배", "사이즈", "핏",
    "교환", "환불", "반품", "재고", "남았", "남아", "품절", "매진", "추천",
    "소재", "원단", "사양", "스펙", "어떻게", "있나요", "되나요", "나요",
    "가요", "까요", "문의", "수선", "as", "a/s", "세탁", "두께", "비침",
    "기장", "할인", "특가", "쿠폰", "무료배송", "배송비", "재입고",
)
_KEYWORD_STOPWORDS = {
    "이거", "저거", "그거", "혹시", "진짜", "정말", "오늘", "지금", "너무",
    "완전", "그냥", "제가", "저는", "우리", "있나요", "되나요", "알려주세요",
    "부탁드립니다", "감사합니다", "안녕하세요", "하나요", "어때요", "말해주세요",
    "궁금해요", "궁금합니다", "확인", "문의", "입니다", "이에요", "예요", "있어요",
}

_PURCHASE_INQUIRY_KEYWORDS = (
    "구매링크", "주문링크", "구매방법", "주문방법", "어떻게주문", "주문어떻게",
    "어떻게사", "어디서사", "어디로", "쇼핑몰", "결제방법", "입금", "계좌",
    "링크주", "링크알려", "링크어디", "사고싶", "구매하고싶", "살수있",
)
_SHIPPING_KEYWORDS = (
    "배송", "출고", "발송", "택배", "언제와", "언제오", "언제도착",
    "무료배송", "배송비", "무배", "합배송", "당일출고",
)
_EXCHANGE_KEYWORDS = (
    "교환", "반품", "환불", "취소", "수선", "as", "a/s", "불량",
)
_PRAISE_KEYWORDS = (
    "예뻐요", "이뻐요", "예쁘", "이쁘", "잘받았", "재구매", "또샀", "또살",
    "최고", "좋아요", "응원", "기대돼", "기대되", "감사합니다", "고마워요",
    "대박", "맘에들", "마음에들", "짱이에요", "멋져요",
)
_PRAISE_EXCLUDES = (
    "?", "얼마", "가격", "배송", "교환", "반품", "환불", "불량",
    "취소", "품절", "재고", "링크", "주문",
)

_runtime_lock = RLock()
_user_context_memory: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
_rule_cooldowns: Dict[Tuple[str, int], float] = {}
_user_cooldowns: Dict[Tuple[str, str, str], float] = {}
_greeted_users = set()
_praise_cooldowns: Dict[str, float] = {}


def _tenant_scope_key() -> str:
    slug = database.get_tenant_slug_context()
    if slug:
        return f"tenant:{slug}"
    return f"db:{database.get_obs_db_path()}"


def clear_runtime_state(scope_key: Optional[str] = None) -> None:
    """런타임 문맥 기억, 쿨다운, 신규 유저 환영 이력을 초기화합니다."""
    with _runtime_lock:
        if scope_key is None:
            _user_context_memory.clear()
            _rule_cooldowns.clear()
            _user_cooldowns.clear()
            _greeted_users.clear()
            _praise_cooldowns.clear()
            return
        for store in (_user_context_memory, _rule_cooldowns, _user_cooldowns):
            for k in [key for key in list(store.keys()) if key[0] == scope_key]:
                store.pop(k, None)
        for k in [key for key in list(_greeted_users) if key[0] == scope_key]:
            _greeted_users.discard(k)
        _praise_cooldowns.pop(scope_key, None)


def _is_official_or_system_sender(user: str) -> bool:
    u = str(user or "").strip()
    if not u:
        return True
    if u.startswith(("📢", "🎤", "👑")):
        return True
    u_low = u.lstrip("@").strip().lower()
    return u_low in ("", "-", "system", "관리자", "호스트", "admin", "host", "livebridge", "pd")


def _norm_compact(text: str) -> str:
    return re.sub(r"\s+", "", str(text or "")).lower()


def _clean_plain(message: str) -> str:
    return _HTML_TAG_RE.sub("", str(message or "")).strip()


def _clamp_int(val: Any, default: int, min_val: int, max_val: int) -> int:
    try:
        return max(min_val, min(max_val, int(val)))
    except Exception:
        return default


def _clean_str_cfg(val: Any, max_len: int = 400) -> str:
    return str(val or "").strip()[:max_len]


def get_auto_reply_config() -> Dict[str, Any]:
    """현재 테넌트의 자동 답변 글로벌 설정을 조회합니다."""
    raw = database.get_overlay_state("auto_reply_config", None)
    cfg = dict(DEFAULT_AUTO_REPLY_CONFIG)
    if isinstance(raw, dict):
        mode = str(raw.get("mode") or cfg["mode"]).strip().upper()
        if mode in ("OFF", "ASSIST", "AUTO"):
            cfg["mode"] = mode
        target = str(raw.get("product_reply_target") or cfg["product_reply_target"]).strip().upper()
        if target in ("PROMPTER", "BOTH", "CHAT"):
            cfg["product_reply_target"] = target
        for bkey in (
            "enable_question",
            "enable_order",
            "enable_greeting",
            "enable_new_user_welcome",
            "enable_purchase_reply",
            "enable_policy_faq",
            "enable_praise_reply",
            "sync_obs_ticker",
        ):
            if bkey in raw:
                cfg[bkey] = bool(raw[bkey])
        for skey in (
            "welcome_message_template",
            "purchase_link_url",
            "purchase_reply_template",
            "shipping_policy_reply",
            "exchange_policy_reply",
            "praise_reply_template",
        ):
            if skey in raw and raw[skey] is not None:
                cfg[skey] = _clean_str_cfg(raw[skey], 400)
        cfg["default_cooldown_sec"] = _clamp_int(raw.get("default_cooldown_sec"), cfg["default_cooldown_sec"], 0, 600)
        cfg["user_cooldown_sec"] = _clamp_int(raw.get("user_cooldown_sec"), cfg["user_cooldown_sec"], 0, 600)
        cfg["context_memory_sec"] = _clamp_int(raw.get("context_memory_sec"), cfg["context_memory_sec"], 0, 600)
        cfg["praise_cooldown_sec"] = _clamp_int(raw.get("praise_cooldown_sec"), cfg["praise_cooldown_sec"], 0, 600)
    return cfg


def save_auto_reply_config(updates: Dict[str, Any]) -> Dict[str, Any]:
    """자동 답변 글로벌 설정을 검증 후 저장합니다."""
    cfg = get_auto_reply_config()
    if isinstance(updates, dict):
        if "mode" in updates:
            mode = str(updates.get("mode") or "").strip().upper()
            if mode in ("OFF", "ASSIST", "AUTO"):
                cfg["mode"] = mode
        if "product_reply_target" in updates:
            target = str(updates.get("product_reply_target") or "").strip().upper()
            if target in ("PROMPTER", "BOTH", "CHAT"):
                cfg["product_reply_target"] = target
        for bkey in (
            "enable_question",
            "enable_order",
            "enable_greeting",
            "enable_new_user_welcome",
            "enable_purchase_reply",
            "enable_policy_faq",
            "enable_praise_reply",
            "sync_obs_ticker",
        ):
            if bkey in updates:
                cfg[bkey] = bool(updates[bkey])
        for skey in (
            "welcome_message_template",
            "purchase_link_url",
            "purchase_reply_template",
            "shipping_policy_reply",
            "exchange_policy_reply",
            "praise_reply_template",
        ):
            if skey in updates and updates[skey] is not None:
                cfg[skey] = _clean_str_cfg(updates[skey], 400)
        if "default_cooldown_sec" in updates:
            cfg["default_cooldown_sec"] = _clamp_int(updates.get("default_cooldown_sec"), cfg["default_cooldown_sec"], 0, 600)
        if "user_cooldown_sec" in updates:
            cfg["user_cooldown_sec"] = _clamp_int(updates.get("user_cooldown_sec"), cfg["user_cooldown_sec"], 0, 600)
        if "context_memory_sec" in updates:
            cfg["context_memory_sec"] = _clamp_int(updates.get("context_memory_sec"), cfg["context_memory_sec"], 0, 600)
        if "praise_cooldown_sec" in updates:
            cfg["praise_cooldown_sec"] = _clamp_int(updates.get("praise_cooldown_sec"), cfg["praise_cooldown_sec"], 0, 600)
    database.set_overlay_state("auto_reply_config", cfg)
    return cfg


def check_and_build_welcome_reply(
    platform: str,
    user: str,
    broadcast_title: str = "",
    purchase_link: str = "",
    dry_run: bool = False,
) -> Dict[str, Any]:
    """방송 세션 내 최초 등장 아이디(신규 입장/첫 채팅)에게 1회 환영 인사를 생성합니다."""
    cfg = get_auto_reply_config()
    eff_mode = str(cfg.get("mode") or "AUTO").strip().upper()
    if eff_mode == "OFF" or not cfg.get("enable_new_user_welcome", True):
        return {"should_welcome": False, "reply": "", "auto_reply_mode": eff_mode}
    if _is_official_or_system_sender(user):
        return {"should_welcome": False, "reply": "", "auto_reply_mode": eff_mode}
    tpl = str(cfg.get("welcome_message_template") or DEFAULT_AUTO_REPLY_CONFIG["welcome_message_template"]).strip()
    if not tpl:
        return {"should_welcome": False, "reply": "", "auto_reply_mode": eff_mode}
    scope = _tenant_scope_key()
    plat_up = str(platform or "YOUTUBE").strip().upper()
    u_key = _norm_compact(str(user or "").lstrip("@"))
    if not u_key:
        return {"should_welcome": False, "reply": "", "auto_reply_mode": eff_mode}
    g_key = (scope, plat_up, u_key)
    with _runtime_lock:
        if g_key in _greeted_users:
            return {"should_welcome": False, "reply": "", "auto_reply_mode": eff_mode}
        if not dry_run:
            _greeted_users.add(g_key)
    eff_link = (cfg.get("purchase_link_url") or "").strip() or str(purchase_link or "").strip() or "하단 쇼핑몰 링크"
    mapping = {
        "user": str(user or "시청자").strip().lstrip("@"),
        "platform": plat_up,
        "broadcast_title": str(broadcast_title or "라이브 방송").strip(),
        "purchase_link": eff_link,
    }
    rendered = _TEMPLATE_VAR_RE.sub(lambda m: mapping.get(m.group(1), m.group(0)), tpl).strip()
    return {"should_welcome": bool(rendered), "reply": rendered, "auto_reply_mode": eff_mode}


def ensure_preset_rules_seeded() -> List[Dict[str, Any]]:
    """최초 실행(또는 신규 테넌트) 시 기본 프리셋 8종을 자동 생성합니다."""
    seeded_flag = database.get_overlay_state("auto_reply_presets_seeded", False)
    if database.count_auto_reply_rules() == 0 and not seeded_flag:
        rules = database.reset_preset_auto_reply_rules(DEFAULT_PRESET_RULES, keep_custom=False)
        database.set_overlay_state("auto_reply_presets_seeded", True)
        return rules
    if not seeded_flag:
        database.set_overlay_state("auto_reply_presets_seeded", True)
    return database.list_auto_reply_rules(include_disabled=True)


def reset_presets(keep_custom: bool = True) -> List[Dict[str, Any]]:
    """기본 프리셋 8종을 복원합니다."""
    rules = database.reset_preset_auto_reply_rules(DEFAULT_PRESET_RULES, keep_custom=keep_custom)
    database.set_overlay_state("auto_reply_presets_seeded", True)
    return rules


def _find_product_by_num(products: List[Dict[str, Any]], prod_num: Any) -> Optional[Dict[str, Any]]:
    if prod_num is None or str(prod_num).strip() == "":
        return None
    try:
        target = int(prod_num)
    except Exception:
        return None
    for p in products:
        try:
            if int(p.get("num")) == target:
                return p
        except Exception:
            continue
    return None


def _extract_option_from_message(message: str, product: Optional[Dict[str, Any]]) -> Tuple[str, str]:
    plain = _clean_plain(message)
    color = "-"
    size = "-"

    if product:
        for opt in (product.get("options") or []):
            opt_c = str(opt.get("color") or "").strip()
            if opt_c and opt_c != "-" and opt_c.lower() in plain.lower():
                color = opt_c
                break
        for opt in (product.get("options") or []):
            opt_s = str(opt.get("size") or "").strip()
            if not opt_s or opt_s == "-":
                continue
            pat = re.compile(rf"(?<![A-Za-z0-9]){re.escape(opt_s)}(?![A-Za-z0-9])", re.IGNORECASE)
            if pat.search(plain):
                size = opt_s
                break

    if color == "-":
        for tok in _COLOR_TOKENS:
            if tok in plain:
                color = tok
                break

    if size == "-":
        m_alpha = _SIZE_ALPHA_RE.search(plain)
        if m_alpha:
            size = m_alpha.group(1).upper()
        else:
            m_num = _SIZE_NUM_RE.search(plain)
            if m_num:
                size = m_num.group(1)

    return color, size


def _compute_stock_summary(product: Optional[Dict[str, Any]], color: str, size: str) -> Dict[str, Any]:
    if not product:
        return {
            "total_stock": 0,
            "option_stock_int": None,
            "option_stock_text": "재고 정보 없음",
            "available_options": "상품 정보 없음",
            "option_matched": False,
        }

    options = product.get("options") or []
    total_stock = 0
    available_parts: List[str] = []
    matched_stock_int: Optional[int] = None
    option_matched = False

    color_norm = "" if color in ("-", "") else color.lower()
    size_norm = "" if size in ("-", "") else size.lower()

    for opt in options:
        try:
            st = max(0, int(opt.get("stock") or 0))
        except Exception:
            st = 0
        total_stock += st
        oc = str(opt.get("color") or "-").strip()
        os_ = str(opt.get("size") or "-").strip()
        if st > 0 and len(available_parts) < 5:
            label_bits = [b for b in (oc, os_) if b and b != "-"]
            opt_lbl = " ".join(label_bits) if label_bits else "기본"
            available_parts.append(f"{opt_lbl}({st})")

        c_ok = (not color_norm) or (oc.lower() == color_norm) or (color_norm in oc.lower())
        s_ok = (not size_norm) or (os_.lower() == size_norm)
        if (color_norm or size_norm) and c_ok and s_ok:
            matched_stock_int = (matched_stock_int or 0) + st
            option_matched = True

    if option_matched and matched_stock_int is not None:
        option_stock_text = f"{matched_stock_int}개 남음" if matched_stock_int > 0 else "품절"
    elif color_norm or size_norm:
        option_stock_text = "해당 옵션 품절/미등록"
    else:
        option_stock_text = f"전체 {total_stock}개 남음" if total_stock > 0 else "전 옵션 품절"

    available_options = ", ".join(available_parts) if available_parts else "전 옵션 품절"
    return {
        "total_stock": total_stock,
        "option_stock_int": matched_stock_int,
        "option_stock_text": option_stock_text,
        "available_options": available_options,
        "option_matched": option_matched,
    }


def resolve_chat_context(
    platform: str,
    user: str,
    message: str,
    products: List[Dict[str, Any]],
    pinned_product_num: Any = None,
    policy_defaults: Optional[Dict[str, Any]] = None,
    context_memory_sec: int = 60,
    override_product_num: Any = None,
    record_memory: bool = True,
) -> Dict[str, Any]:
    """채팅·핀 고정 상품·최근 N초 동일 시청자 대화 문맥을 종합해 상품/옵션/재고/정책을 해석합니다."""
    plain = _clean_plain(message)
    compact = _norm_compact(plain)
    plat_up = str(platform or "YOUTUBE").strip().upper()
    user_norm = _norm_compact(user or "시청자")
    scope = _tenant_scope_key()
    now_ts = time.time()

    resolved_product: Optional[Dict[str, Any]] = None
    context_source = "none"

    # 1) 시뮬레이터 등에서 명시적으로 지정한 상품
    if override_product_num is not None:
        if str(override_product_num).strip() == "NONE":
            resolved_product = None
            context_source = "override_none"
        else:
            p = _find_product_by_num(products, override_product_num)
            if p:
                resolved_product = p
                context_source = "override"

    # 2) 채팅 본문 내 상품번호(#N / N번) 또는 상품명 매칭
    if resolved_product is None and context_source != "override_none":
        num_match = _PROD_NUM_RE.search(plain) or _PROD_HASH_RE.search(plain)
        if num_match:
            p = _find_product_by_num(products, num_match.group(1))
            if p:
                resolved_product = p
                context_source = "message_num"
        if resolved_product is None:
            for p in products:
                name_compact = _norm_compact(p.get("name") or "")
                if len(name_compact) >= 2 and name_compact in compact:
                    resolved_product = p
                    context_source = "message_name"
                    break

    # 3) 현재 핀 고정 상품
    if resolved_product is None and context_source != "override_none" and pinned_product_num is not None:
        p = _find_product_by_num(products, pinned_product_num)
        if p:
            resolved_product = p
            context_source = "pinned"

    # 4) 단기 멀티턴 대화 기억 (최근 N초 동일 시청자 직전 언급 상품)
    if resolved_product is None and context_source != "override_none" and context_memory_sec > 0:
        with _runtime_lock:
            mem = _user_context_memory.get((scope, plat_up, user_norm))
            if mem and (now_ts - float(mem.get("ts") or 0)) <= context_memory_sec:
                p = _find_product_by_num(products, mem.get("product_num"))
                if p:
                    resolved_product = p
                    context_source = "memory"

    # 단기 기억 업데이트 (채팅에서 명시적으로 상품을 언급했거나, 핀 상품이 해석된 경우)
    if record_memory and context_memory_sec > 0 and resolved_product is not None and context_source in ("message_num", "message_name", "pinned"):
        with _runtime_lock:
            _user_context_memory[(scope, plat_up, user_norm)] = {
                "product_num": resolved_product.get("num"),
                "product_id": resolved_product.get("id"),
                "ts": now_ts,
            }

    color, size = _extract_option_from_message(plain, resolved_product)
    stock_info = _compute_stock_summary(resolved_product, color, size)
    defaults = policy_defaults if isinstance(policy_defaults, dict) else {}

    def _pick_policy(key: str, fallback: str) -> str:
        if resolved_product:
            val = str(resolved_product.get(key) or "").strip()
            if val:
                return val
        def_val = str(defaults.get(key) or "").strip()
        return def_val if def_val else fallback

    return {
        "product": resolved_product,
        "context_source": context_source,
        "color": color,
        "size": size,
        "option_matched": stock_info["option_matched"],
        "total_stock": stock_info["total_stock"],
        "option_stock_int": stock_info["option_stock_int"],
        "option_stock_text": stock_info["option_stock_text"],
        "available_options": stock_info["available_options"],
        "shipping_info": _pick_policy("shipping_info", "오후 3시 이전 결제 완료 건은 당일 출고됩니다."),
        "exchange_info": _pick_policy("exchange_return_info", "수령 후 7일 이내 교환/반품 신청이 가능합니다."),
        "non_returnable_info": _pick_policy("non_returnable_info", "착용·세탁·택 제거 시 교환/반품이 어렵습니다."),
        "as_info": _pick_policy("as_info", "구매 후 고객센터로 문의해 주세요."),
    }


def parse_order_intent(message: str, ctx: Dict[str, Any]) -> Dict[str, Any]:
    """외부 AI 없이 오프라인으로 주문/질문/일반 채팅 의도와 수량·옵션을 파싱합니다."""
    plain = _clean_plain(message)
    compact = _norm_compact(plain)
    if not compact:
        return {"intent": "CHAT", "item_name": "-", "color": "-", "size": "-", "quantity": 0}

    has_direct_order = any(k in compact for k in _DIRECT_ORDER_PHRASES)
    has_question = any(k in compact for k in _QUESTION_KEYWORDS)
    has_order_kw = any(k in compact for k in _ORDER_KEYWORDS)

    # 질문 우선 가드 (예: "배송 언제 와요?", "가격 얼마예요?", "블랙 L 재고 있나요?")
    if has_question and not any(k in compact for k in ("주문할", "살게요", "구매할", "개주세요", "벌주세요", "장주세요", "주문합니다", "주문요")):
        return {
            "intent": "QUESTION",
            "item_name": ctx["product"]["name"] if ctx.get("product") else "-",
            "color": ctx.get("color", "-"),
            "size": ctx.get("size", "-"),
            "quantity": 0,
        }

    # 수량 추출
    qty = 1
    m_qty = _QTY_RE.search(plain)
    if m_qty:
        qty = max(1, int(m_qty.group(1)))
    else:
        for num in range(1, 10):
            if f"{num}개" in compact or f"{num}벌" in compact or f"{num}장" in compact:
                qty = num
                break

    msg_has_prod = ctx.get("context_source") in ("message_num", "message_name")
    msg_has_opt = (ctx.get("color", "-") != "-") or (ctx.get("size", "-") != "-")
    has_explicit_qty = m_qty is not None

    is_order = (
        has_order_kw
        or has_direct_order
        or (msg_has_prod and (msg_has_opt or has_explicit_qty))
    )
    if is_order:
        prod = ctx.get("product")
        item_title = f"{prod.get('num')}번 {prod.get('name')}" if prod else "기본상품"
        return {
            "intent": "ORDER",
            "item_name": item_title,
            "color": ctx.get("color", "-"),
            "size": ctx.get("size", "-"),
            "quantity": qty,
        }

    return {
        "intent": "CHAT",
        "item_name": "-",
        "color": ctx.get("color", "-"),
        "size": ctx.get("size", "-"),
        "quantity": 0,
    }


def _match_keywords(plain: str, compact: str, keywords: List[str], match_mode: str) -> Tuple[bool, List[str]]:
    clean_kws = [str(k).strip() for k in (keywords or []) if str(k).strip()]
    if not clean_kws:
        return False, []
    plain_low = plain.lower()

    if match_mode == "EXACT":
        for kw in clean_kws:
            if compact == _norm_compact(kw) or plain_low == kw.lower():
                return True, [kw]
        return False, []

    matched = []
    for kw in clean_kws:
        kw_compact = _norm_compact(kw)
        if kw_compact and (kw_compact in compact or kw.lower() in plain_low):
            matched.append(kw)

    if match_mode == "ALL":
        return (len(matched) == len(clean_kws)), matched
    return (len(matched) > 0), matched


def match_auto_reply_rule(
    message: str,
    intent: str,
    ctx: Dict[str, Any],
    rules: List[Dict[str, Any]],
    config: Dict[str, Any],
) -> Optional[Dict[str, Any]]:
    """활성화된 규칙 중 현재 문맥/의도에 가장 높은 점수로 매칭되는 규칙 1건을 선택합니다."""
    plain = _clean_plain(message)
    compact = _norm_compact(plain)
    if not compact:
        return None

    best_match: Optional[Dict[str, Any]] = None
    best_score = -1

    for rule in (rules or []):
        if not rule.get("is_enabled", True):
            continue
        cat = str(rule.get("category") or "QUESTION").upper()

        # 유형별 글로벌 토글 필터
        if cat == "QUESTION" and not config.get("enable_question", True):
            continue
        if cat == "ORDER" and not config.get("enable_order", True):
            continue
        if cat == "GREETING" and not config.get("enable_greeting", False):
            continue

        # 상품 문맥 필수 조건
        if rule.get("require_product_context") and ctx.get("product") is None:
            continue

        # 제외 키워드 검사
        excludes = rule.get("exclude_keywords") or []
        if excludes:
            has_excl, _ = _match_keywords(plain, compact, excludes, "ANY")
            if has_excl:
                continue

        # ORDER 의도일 때 ORDER 규칙은 키워드가 없더라도 자동 선택 가능하게 허용
        keywords = rule.get("keywords") or []
        matched_kws: List[str] = []
        if cat == "ORDER":
            if intent != "ORDER":
                continue
            if keywords:
                _, matched_kws = _match_keywords(plain, compact, keywords, "ANY")
            else:
                matched_kws = ["[주문의도]"]
            ok = True
        else:
            if intent == "ORDER" and cat in ("QUESTION", "GREETING"):
                continue
            ok, matched_kws = _match_keywords(plain, compact, keywords, str(rule.get("match_mode") or "ANY").upper())

        if not ok:
            continue

        priority = int(rule.get("priority") or 50)
        score = priority * 100 + len(matched_kws) * 10 + (15 if ctx.get("option_matched") else 0)
        if score > best_score:
            best_score = score
            best_match = {
                "rule": rule,
                "score": score,
                "matched_keywords": matched_kws,
            }

    return best_match


def render_reply_template(
    template: str,
    fallback_reply: str,
    user: str,
    platform: str,
    ctx: Dict[str, Any],
    broadcast_title: str = "",
    purchase_link: str = "",
) -> Tuple[str, bool]:
    """
    템플릿 변수를 안전하게 치환합니다.
    상품 미지정 상태에서 상품 의존 변수가 있으면 fallback_reply를 우선 사용합니다.
    반환값: (렌더링된 문자열, fallback 사용 여부)
    """
    tpl = str(template or "").strip()
    prod = ctx.get("product")
    used_fallback = False

    vars_in_tpl = set(_TEMPLATE_VAR_RE.findall(tpl))
    if prod is None and (vars_in_tpl & _PRODUCT_DEPENDENT_VARS):
        if str(fallback_reply or "").strip():
            tpl = str(fallback_reply).strip()
            used_fallback = True

    if prod:
        p_num = str(prod.get("num") or "")
        p_name = str(prod.get("name") or "").strip()
        product_label = f"{p_num}번 {p_name}".strip() if p_num else p_name
        reg_price = int(prod.get("price") or 0)
        live_p = int(prod.get("live_price") or 0) or reg_price
        disc_rate = 0
        if reg_price > 0 and live_p < reg_price:
            disc_rate = int(round((reg_price - live_p) * 100.0 / reg_price))
        specs = str(prod.get("specs") or "").strip() or "방송 화면 및 상품 상세 페이지를 참고해 주세요."
        price_str = f"{reg_price:,}원"
        live_price_str = f"{live_p:,}원"
        discount_str = f"{disc_rate}%" if disc_rate > 0 else "0%"
    else:
        p_num = ""
        product_label = "현재 소개 상품"
        price_str = "-"
        live_price_str = "-"
        discount_str = "-"
        specs = "방송 화면 및 상품 상세 페이지를 참고해 주세요."

    c = ctx.get("color", "-")
    s = ctx.get("size", "-")
    opt_bits = [b for b in (c, s) if b and b != "-"]
    option_name = " / ".join(opt_bits) if opt_bits else "옵션 미지정"

    mapping: Dict[str, str] = {
        "user": str(user or "시청자").strip(),
        "platform": str(platform or "YOUTUBE").strip().upper(),
        "broadcast_title": str(broadcast_title or "라이브 방송").strip(),
        "product": product_label,
        "product_num": p_num,
        "price": price_str,
        "live_price": live_price_str,
        "discount_rate": discount_str,
        "specs": specs,
        "total_stock": f"{int(ctx.get('total_stock') or 0)}개",
        "option_name": option_name,
        "option_stock": str(ctx.get("option_stock_text") or "재고 정보 없음"),
        "available_options": str(ctx.get("available_options") or "옵션 정보 없음"),
        "shipping_info": str(ctx.get("shipping_info") or ""),
        "exchange_info": str(ctx.get("exchange_info") or ""),
        "non_returnable_info": str(ctx.get("non_returnable_info") or ""),
        "as_info": str(ctx.get("as_info") or ""),
        "purchase_link": str(purchase_link or "방송 화면 하단 쇼핑몰 링크").strip(),
    }

    rendered = _TEMPLATE_VAR_RE.sub(lambda m: mapping.get(m.group(1), m.group(0)), tpl)
    return rendered.strip(), used_fallback


def _check_and_mark_cooldown(
    scope: str,
    rule_id: int,
    rule_cooldown_sec: int,
    platform: str,
    user: str,
    user_cooldown_sec: int,
    intent: str,
    dry_run: bool = False,
) -> Tuple[bool, str]:
    """쿨다운 통과 시 (False, ''), 제한 시 (True, 사유) 반환."""
    now_ts = time.time()
    plat_up = str(platform or "YOUTUBE").strip().upper()
    user_norm = _norm_compact(user or "시청자")

    # 주문 접수 안내는 도배 방지로 누락되지 않도록 시청자 쿨다운 예외 적용
    eff_user_cd = 0 if intent == "ORDER" else max(0, int(user_cooldown_sec or 0))
    eff_rule_cd = max(0, int(rule_cooldown_sec or 0))

    with _runtime_lock:
        if eff_rule_cd > 0:
            last_r = _rule_cooldowns.get((scope, rule_id))
            if last_r is not None and (now_ts - last_r) < eff_rule_cd:
                remain = int(max(1, round(eff_rule_cd - (now_ts - last_r))))
                return True, f"동일 규칙 쿨다운 중 ({remain}초 남음)"

        if eff_user_cd > 0:
            last_u = _user_cooldowns.get((scope, plat_up, user_norm))
            if last_u is not None and (now_ts - last_u) < eff_user_cd:
                remain = int(max(1, round(eff_user_cd - (now_ts - last_u))))
                return True, f"동일 시청자 쿨다운 중 ({remain}초 남음)"

        if not dry_run:
            _rule_cooldowns[(scope, rule_id)] = now_ts
            if eff_user_cd > 0:
                _user_cooldowns[(scope, plat_up, user_norm)] = now_ts

    return False, ""


def extract_suggested_keywords(question_text: str) -> List[str]:
    """운영자의 수동 답변을 규칙으로 저장할 때 질문 문장에서 핵심 키워드 2~5개를 자동 제안합니다."""
    plain = _clean_plain(question_text)
    if not plain:
        return []
    tokens = re.findall(r"[가-힣A-Za-z0-9/]{2,12}", plain)
    picked: List[str] = []
    seen = set()
    for tok in tokens:
        norm = tok.lower()
        # 단순 숫자+번("1번")은 범용 키워드에서 제외
        if re.fullmatch(r"\d+번", norm):
            continue
        if norm in _KEYWORD_STOPWORDS:
            continue
        # 한국어 조사 단순 제거 (은/는/이/가/을/를/에/의/도/요)
        cleaned = re.sub(r"(?:은|는|이|가|을|를|의|도|에|서|로|요)$", "", tok)
        if len(cleaned) < 2:
            cleaned = tok
        ck = cleaned.lower()
        if ck in seen or ck in _KEYWORD_STOPWORDS:
            continue
        seen.add(ck)
        picked.append(cleaned)
        if len(picked) >= 5:
            break
    return picked


def evaluate_chat_message(
    platform: str,
    user: str,
    message: str,
    products: Optional[List[Dict[str, Any]]] = None,
    pinned_product_num: Any = None,
    policy_defaults: Optional[Dict[str, Any]] = None,
    broadcast_title: str = "",
    dry_run: bool = False,
    override_product_num: Any = None,
    override_mode: Optional[str] = None,
    default_purchase_link: str = "",
) -> Dict[str, Any]:
    """
    채팅 메시지를 비용 0원 오프라인 문맥·규칙 엔진으로 평가합니다.
    - dry_run=True 시 쿨다운/문맥 메모리/적중 수(hit_count)를 변경하지 않습니다.
    """
    prod_list = products if isinstance(products, list) else []
    config = get_auto_reply_config()
    eff_mode = str(override_mode or config.get("mode") or "AUTO").strip().upper()
    if eff_mode not in ("OFF", "ASSIST", "AUTO"):
        eff_mode = "AUTO"

    rules = ensure_preset_rules_seeded()
    ctx = resolve_chat_context(
        platform=platform,
        user=user,
        message=message,
        products=prod_list,
        pinned_product_num=pinned_product_num,
        policy_defaults=policy_defaults,
        context_memory_sec=int(config.get("context_memory_sec", 60)),
        override_product_num=override_product_num,
        record_memory=(not dry_run),
    )
    order_info = parse_order_intent(message, ctx)
    intent = order_info["intent"]
    category = intent  # "ORDER" | "QUESTION" | "CHAT"

    prod = ctx.get("product")
    product_summary = ""
    if prod:
        p_num = str(prod.get("num") or "").strip()
        p_name = str(prod.get("name") or "").strip()
        p_lbl = f"{p_num}번 {p_name}".strip() if p_num else p_name
        reg_p = int(prod.get("price") or 0)
        live_p = int(prod.get("live_price") or 0) or reg_p
        stock_txt = str(ctx.get("option_stock_text") or f"재고 {int(ctx.get('total_stock') or 0)}개")
        product_summary = f"{p_lbl} · 특가 {live_p:,}원 · {stock_txt}" if live_p > 0 else f"{p_lbl} · {stock_txt}"

    eff_purchase_link = (
        str(config.get("purchase_link_url") or "").strip()
        or str(default_purchase_link or "").strip()
        or "방송 화면 하단 쇼핑몰 링크"
    )

    resolved_summary = {
        "product_num": prod.get("num") if prod else None,
        "product_name": prod.get("name") if prod else None,
        "context_source": ctx.get("context_source"),
        "color": ctx.get("color", "-"),
        "size": ctx.get("size", "-"),
        "option_matched": ctx.get("option_matched", False),
        "total_stock": ctx.get("total_stock", 0),
        "option_stock_text": ctx.get("option_stock_text", ""),
        "available_options": ctx.get("available_options", ""),
    }

    base_result: Dict[str, Any] = {
        "category": category,
        "item_name": order_info["item_name"],
        "color": order_info["color"],
        "size": order_info["size"],
        "quantity": order_info["quantity"],
        "reply": "",
        "suggested_reply": "",
        "reply_status": "",
        "reply_by": "",
        "delivery_target": "CHAT",
        "prompter_reply": "",
        "product_summary": product_summary,
        "matched_rule_id": None,
        "matched_rule_name": "",
        "matched_keywords": [],
        "score": 0,
        "used_fallback": False,
        "cooldown_skipped": False,
        "cooldown_reason": "",
        "resolved_context": resolved_summary,
        "auto_reply_mode": eff_mode,
        "sync_obs_ticker": bool(config.get("sync_obs_ticker", False)),
    }

    if eff_mode == "OFF":
        return base_result

    plain_msg = _clean_plain(message)
    compact_msg = _norm_compact(plain_msg)
    is_purchase_inq = (
        intent != "ORDER"
        and bool(config.get("enable_purchase_reply", True))
        and any(kw in compact_msg for kw in _PURCHASE_INQUIRY_KEYWORDS)
    )
    is_shipping_inq = (
        intent != "ORDER"
        and any(kw in compact_msg for kw in _SHIPPING_KEYWORDS)
    )
    is_exchange_inq = (
        intent != "ORDER"
        and any(kw in compact_msg for kw in _EXCHANGE_KEYWORDS)
    )

    match = match_auto_reply_rule(message, intent, ctx, rules, config)

    # 1) 구매 링크·방법 문의 전용 처리 (별도 등록된 대표 구매 링크 자동 치환 -> 채팅창 발송)
    if is_purchase_inq:
        p_tpl = str(config.get("purchase_reply_template") or DEFAULT_AUTO_REPLY_CONFIG["purchase_reply_template"]).strip()
        rendered, used_fallback = render_reply_template(
            template=p_tpl,
            fallback_reply=p_tpl,
            user=user,
            platform=platform,
            ctx=ctx,
            broadcast_title=broadcast_title,
            purchase_link=eff_purchase_link,
        )
        base_result["category"] = "QUESTION"
        base_result["matched_rule_id"] = int(match["rule"]["id"]) if match else None
        base_result["matched_rule_name"] = "구매 링크·방법 안내"
        base_result["delivery_target"] = "CHAT"
        base_result["used_fallback"] = used_fallback
        if eff_mode == "ASSIST":
            base_result["suggested_reply"] = rendered
            base_result["reply_status"] = "SUGGESTED"
            return base_result
        cd_sec = int(config.get("default_cooldown_sec", 15))
        skipped, reason = _check_and_mark_cooldown(
            scope=_tenant_scope_key(),
            rule_id=base_result["matched_rule_id"] or -101,
            rule_cooldown_sec=cd_sec,
            platform=platform,
            user=user,
            user_cooldown_sec=int(config.get("user_cooldown_sec", 10)),
            intent="QUESTION",
            dry_run=dry_run,
        )
        if skipped:
            base_result["cooldown_skipped"] = True
            base_result["cooldown_reason"] = reason
            base_result["suggested_reply"] = rendered
            base_result["reply_status"] = "SUGGESTED"
            return base_result
        base_result["reply"] = rendered
        base_result["reply_status"] = "AUTO_SENT"
        base_result["reply_by"] = "AUTO"
        if not dry_run and base_result["matched_rule_id"]:
            database.increment_auto_reply_rule_hit(base_result["matched_rule_id"])
        return base_result

    # 2) 미리 정한 배송 / 교환·반품 정책 FAQ 처리 (사용자 입력 문구 우선 -> 채팅창 발송)
    if config.get("enable_policy_faq", True) and (is_shipping_inq or is_exchange_inq):
        custom_policy_tpl = ""
        if is_exchange_inq and str(config.get("exchange_policy_reply") or "").strip():
            custom_policy_tpl = str(config["exchange_policy_reply"]).strip()
            policy_label = "교환·반품 정책 안내"
            synth_rule_id = -103
        elif is_shipping_inq and str(config.get("shipping_policy_reply") or "").strip():
            custom_policy_tpl = str(config["shipping_policy_reply"]).strip()
            policy_label = "배송 정책 안내"
            synth_rule_id = -102
        else:
            policy_label = ""
            synth_rule_id = 0
        if custom_policy_tpl:
            rendered, used_fallback = render_reply_template(
                template=custom_policy_tpl,
                fallback_reply=custom_policy_tpl,
                user=user,
                platform=platform,
                ctx=ctx,
                broadcast_title=broadcast_title,
                purchase_link=eff_purchase_link,
            )
            base_result["category"] = "QUESTION"
            base_result["matched_rule_id"] = int(match["rule"]["id"]) if match else None
            base_result["matched_rule_name"] = policy_label
            base_result["delivery_target"] = "CHAT"
            base_result["used_fallback"] = used_fallback
            if eff_mode == "ASSIST":
                base_result["suggested_reply"] = rendered
                base_result["reply_status"] = "SUGGESTED"
                return base_result
            skipped, reason = _check_and_mark_cooldown(
                scope=_tenant_scope_key(),
                rule_id=base_result["matched_rule_id"] or synth_rule_id,
                rule_cooldown_sec=int(config.get("default_cooldown_sec", 15)),
                platform=platform,
                user=user,
                user_cooldown_sec=int(config.get("user_cooldown_sec", 10)),
                intent="QUESTION",
                dry_run=dry_run,
            )
            if skipped:
                base_result["cooldown_skipped"] = True
                base_result["cooldown_reason"] = reason
                base_result["suggested_reply"] = rendered
                base_result["reply_status"] = "SUGGESTED"
                return base_result
            base_result["reply"] = rendered
            base_result["reply_status"] = "AUTO_SENT"
            base_result["reply_by"] = "AUTO"
            if not dry_run and base_result["matched_rule_id"]:
                database.increment_auto_reply_rule_hit(base_result["matched_rule_id"])
            return base_result

    # 3) 기존 규칙 매칭이 없는 경우 -> 칭찬·응원·재구매 감사 자동 회신
    if not match:
        if (
            category == "CHAT"
            and config.get("enable_praise_reply", True)
            and not _is_official_or_system_sender(user)
            and any(kw in compact_msg for kw in _PRAISE_KEYWORDS)
            and not any(ex in compact_msg for ex in _PRAISE_EXCLUDES)
        ):
            pz_tpl = str(config.get("praise_reply_template") or DEFAULT_AUTO_REPLY_CONFIG["praise_reply_template"]).strip()
            if pz_tpl:
                rendered, _ = render_reply_template(
                    template=pz_tpl,
                    fallback_reply=pz_tpl,
                    user=user,
                    platform=platform,
                    ctx=ctx,
                    broadcast_title=broadcast_title,
                    purchase_link=eff_purchase_link,
                )
                base_result["matched_rule_name"] = "칭찬·응원 감사 회신"
                base_result["delivery_target"] = "CHAT"
                if eff_mode == "ASSIST":
                    base_result["suggested_reply"] = rendered
                    base_result["reply_status"] = "SUGGESTED"
                    return base_result
                now_ts = time.time()
                scope = _tenant_scope_key()
                pz_cd = int(config.get("praise_cooldown_sec", 25))
                with _runtime_lock:
                    last_pz = _praise_cooldowns.get(scope)
                    if pz_cd > 0 and last_pz is not None and (now_ts - last_pz) < pz_cd:
                        base_result["cooldown_skipped"] = True
                        base_result["cooldown_reason"] = f"칭찬 회신 쿨다운 중 ({int(max(1, round(pz_cd - (now_ts - last_pz))))}초 남음)"
                        base_result["suggested_reply"] = rendered
                        base_result["reply_status"] = "SUGGESTED"
                        return base_result
                    if not dry_run:
                        _praise_cooldowns[scope] = now_ts
                base_result["reply"] = rendered
                base_result["reply_status"] = "AUTO_SENT"
                base_result["reply_by"] = "AUTO"
        return base_result

    rule = match["rule"]
    rule_id = int(rule["id"])
    rule_name = str(rule.get("name") or "")
    rule_cat = str(rule.get("category") or "QUESTION").upper()
    if category == "CHAT" and rule_cat == "QUESTION":
        category = "QUESTION"
        base_result["category"] = "QUESTION"

    rendered, used_fallback = render_reply_template(
        template=rule.get("reply_template", ""),
        fallback_reply=rule.get("fallback_reply", ""),
        user=user,
        platform=platform,
        ctx=ctx,
        broadcast_title=broadcast_title,
        purchase_link=eff_purchase_link,
    )
    if not rendered:
        return base_result

    # 정책(배송/교환/주문방법)과 주문(ORDER)은 채팅창으로, 나머지 제품 문의(가격·재고·사이즈·스펙 등)는 호스트 프롬프트 설정을 따름
    is_policy_or_order_rule = (
        rule_cat == "ORDER"
        or rule_cat == "GREETING"
        or is_shipping_inq
        or is_exchange_inq
        or any(k in rule_name for k in ("배송", "교환", "반품", "주문 방법", "주문 접수", "인사"))
    )
    if rule_cat == "QUESTION" and not is_policy_or_order_rule:
        eff_target = str(config.get("product_reply_target") or "PROMPTER").strip().upper()
        if eff_target not in ("PROMPTER", "BOTH", "CHAT"):
            eff_target = "PROMPTER"
        base_result["delivery_target"] = eff_target
        if eff_target in ("PROMPTER", "BOTH"):
            base_result["prompter_reply"] = rendered
    else:
        base_result["delivery_target"] = "CHAT"

    base_result["matched_rule_id"] = rule_id
    base_result["matched_rule_name"] = rule_name
    base_result["matched_keywords"] = match["matched_keywords"]
    base_result["score"] = match["score"]
    base_result["used_fallback"] = used_fallback

    if eff_mode == "ASSIST":
        base_result["suggested_reply"] = rendered
        base_result["reply_status"] = "SUGGESTED"
        return base_result

    # AUTO 모드: 스마트 쿨다운 체크
    cooldown_sec = int(rule.get("cooldown_sec", config.get("default_cooldown_sec", 15)))
    skipped, reason = _check_and_mark_cooldown(
        scope=_tenant_scope_key(),
        rule_id=rule_id,
        rule_cooldown_sec=cooldown_sec,
        platform=platform,
        user=user,
        user_cooldown_sec=int(config.get("user_cooldown_sec", 10)),
        intent=intent,
        dry_run=dry_run,
    )
    if skipped:
        base_result["cooldown_skipped"] = True
        base_result["cooldown_reason"] = reason
        base_result["suggested_reply"] = rendered
        base_result["reply_status"] = "SUGGESTED"
        return base_result

    base_result["reply"] = rendered
    base_result["reply_status"] = "AUTO_SENT"
    base_result["reply_by"] = "AUTO"
    if not dry_run:
        database.increment_auto_reply_rule_hit(rule_id)
    return base_result
