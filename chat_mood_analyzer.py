# -*- coding: utf-8 -*-
"""
실시간 라이브 채팅 오프라인 규칙·키워드 분위기 분석 엔진 (chat_mood_analyzer.py)
- 외부 AI/LLM API 호출 0회 (Pure Python 규칙·패턴 매칭)
- 최근 채팅 윈도우에서 시청자 질문/반응 급증 패턴 8종을 감지해 쇼호스트 1줄 팁을 생성합니다.
"""

import re
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple


_EXCLUDED_SENDERS = {"방송관리자", "SYSTEM"}
_EXCLUDED_PREFIXES = ("📢", "🎤")

_SIZE_ALPHA_RE = re.compile(
    r"(?<![A-Za-z0-9])(XS|S|M|L|XL|2XL|3XL|XXL|FREE)(?![A-Za-z0-9])",
    re.IGNORECASE,
)
_SIZE_NUM_RE = re.compile(r"(?<!\d)(44|55|66|77|88)(?!\d)")

_BUCKET_SPECS: List[Dict[str, Any]] = [
    {
        "category": "SIZE_FIT",
        "priority": "URGENT",
        "urgent_rank": 8,
        "keywords": (
            "사이즈", "핏", "기장", "총장", "품", "허리", "어깨", "바스트",
            "가슴단면", "신축성", "스판", "정사이즈", "크게", "작게",
            "프리사이즈", "키", "몸무게", "통통", "마른",
        ),
        "has_size_regex": True,
    },
    {
        "category": "SHIPPING",
        "priority": "URGENT",
        "urgent_rank": 7,
        "keywords": (
            "배송비", "무료배송", "무배", "택배비", "배송", "택배",
            "당일출고", "당일발송", "출고", "발송", "합배송", "합배",
            "제주", "도서산간", "언제 오", "언제와", "언제 도착", "며칠",
        ),
    },
    {
        "category": "ORDER_SURGE",
        "priority": "URGENT",
        "urgent_rank": 6,
        "keywords": (
            "계좌", "입금", "입금했", "주문했", "주문서", "결제", "어디로",
            "주문 방법", "주문방법", "주문 어떻게", "주문링크", "구매링크", "샀어요",
        ),
    },
    {
        "category": "STOCK_URGENCY",
        "priority": "URGENT",
        "urgent_rank": 5,
        "keywords": (
            "재고", "몇개", "몇 개", "남았", "남아", "품절", "매진",
            "솔드아웃", "재입고", "추가수량", "수량",
        ),
    },
    {
        "category": "PRICE_DISCOUNT",
        "priority": "URGENT",
        "urgent_rank": 4,
        "keywords": (
            "가격", "얼마", "할인", "쿠폰", "특가", "세일", "라방가",
            "라이브가", "적립", "추가할인", "무이자", "혜택",
        ),
    },
    {
        "category": "COLOR_OPTION",
        "priority": "NORMAL",
        "urgent_rank": 3,
        "keywords": (
            "색상", "컬러", "색깔", "옵션", "착샷", "실물",
            "블랙", "화이트", "아이보리", "베이지", "네이비", "그레이",
            "차콜", "핑크", "소라", "브라운", "카키", "민트", "오트밀", "크림",
        ),
    },
    {
        "category": "MATERIAL_CARE",
        "priority": "NORMAL",
        "urgent_rank": 2,
        "keywords": (
            "소재", "원단", "재질", "면", "린넨", "폴리", "울", "캐시미어",
            "기모", "두께", "비침", "안감", "세탁", "드라이", "물세탁",
            "건조기", "보풀", "구김", "촉감", "까슬",
        ),
    },
    {
        "category": "HIGH_ENGAGEMENT",
        "priority": "NORMAL",
        "urgent_rank": 1,
        "keywords": (
            "예쁘", "이쁘", "대박", "좋아", "최고", "추천", "완전",
            "미쳤", "잘어울", "짱", "응원", "화이팅", "파이팅", "하트",
        ),
    },
]

_COLOR_SUBTOKENS = (
    "블랙", "화이트", "아이보리", "베이지", "네이비", "그레이",
    "차콜", "핑크", "소라", "브라운", "카키", "민트", "오트밀", "크림",
)


def _parse_chat_dt(raw_time: Any) -> Optional[datetime]:
    s = str(raw_time or "").strip()
    if len(s) < 16:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(s[:19], fmt)
        except ValueError:
            continue
    return None


def _is_excluded_chat(chat: Dict[str, Any]) -> bool:
    sender = str(chat.get("sender") or "").strip()
    category = str(chat.get("category") or "").strip().upper()
    message = str(chat.get("message") or "").strip()
    if not message:
        return True
    if sender in _EXCLUDED_SENDERS:
        return True
    if sender.startswith(_EXCLUDED_PREFIXES):
        return True
    if category == "OFFICIAL":
        return True
    return False


def _slice_recent_window(chats: List[Dict[str, Any]], window_limit: int) -> List[Dict[str, Any]]:
    valid_items = [c for c in chats if isinstance(c, dict)]
    if not valid_items:
        return []
    limit = max(1, int(window_limit or 40))
    if len(valid_items) <= limit:
        return list(valid_items)

    # id 또는 타임스탬프 순서를 판별해 최신 N개만 선택 (DESC / ASC 모두 지원)
    first_id = valid_items[0].get("id")
    last_id = valid_items[-1].get("id")
    if isinstance(first_id, (int, float)) and isinstance(last_id, (int, float)):
        if first_id >= last_id:
            return valid_items[:limit]
        return valid_items[-limit:]

    first_dt = _parse_chat_dt(valid_items[0].get("chat_time"))
    last_dt = _parse_chat_dt(valid_items[-1].get("chat_time"))
    if first_dt and last_dt:
        if first_dt >= last_dt:
            return valid_items[:limit]
        return valid_items[-limit:]

    return valid_items[-limit:]


def _filter_by_time_window(chats: List[Dict[str, Any]], window_sec: int) -> Tuple[List[Dict[str, Any]], datetime]:
    sec = max(1, int(window_sec or 120))
    parsed: List[Tuple[Dict[str, Any], Optional[datetime]]] = [
        (c, _parse_chat_dt(c.get("chat_time"))) for c in chats
    ]
    valid_dts = [dt for _, dt in parsed if dt is not None]
    if not valid_dts:
        return [c for c, _ in parsed], datetime.now()

    ref_dt = max(valid_dts)
    kept: List[Dict[str, Any]] = []
    for c, dt in parsed:
        if dt is None:
            # 짧은/비어있는 chat_time도 안전하게 유지
            kept.append(c)
        elif (ref_dt - dt).total_seconds() <= sec:
            kept.append(c)
    return kept, ref_dt


def _match_bucket(spec: Dict[str, Any], message: str) -> Tuple[bool, List[str]]:
    tokens: List[str] = []
    lower_msg = message.lower()

    if spec.get("has_size_regex"):
        for m in _SIZE_ALPHA_RE.finditer(message):
            tok = m.group(1).upper()
            if tok not in tokens:
                tokens.append(tok)
        for m in _SIZE_NUM_RE.finditer(message):
            tok = m.group(1)
            if tok not in tokens:
                tokens.append(tok)

    matched = len(tokens) > 0
    for kw in spec["keywords"]:
        if kw in lower_msg or kw in message:
            matched = True
            if kw not in tokens:
                tokens.append(kw)

    return matched, tokens


def _extract_display_keywords(category: str, raw_tokens: List[str]) -> List[str]:
    if category == "SIZE_FIT":
        size_first = [
            t for t in raw_tokens
            if t in ("XS", "S", "M", "L", "XL", "2XL", "3XL", "XXL", "FREE", "44", "55", "66", "77", "88")
        ]
        if size_first:
            return size_first[:3]
        return [t for t in raw_tokens if t != "사이즈"][:3] or raw_tokens[:2]

    if category == "SHIPPING":
        out = []
        if any(t in raw_tokens for t in ("배송비", "택배비", "무배", "무료배송")):
            out.append("배송비")
        if any(t in raw_tokens for t in ("출고", "발송", "당일출고", "당일발송", "언제 오", "언제와", "언제 도착", "며칠")):
            out.append("출고일정")
        if any(t in raw_tokens for t in ("합배송", "합배")):
            out.append("합배송")
        return out or raw_tokens[:2]

    if category == "COLOR_OPTION":
        colors = [t for t in raw_tokens if t in _COLOR_SUBTOKENS]
        return colors[:3] if colors else raw_tokens[:2]

    if category == "ORDER_SURGE":
        out = []
        if any(t in raw_tokens for t in ("계좌", "입금", "입금했", "어디로")):
            out.append("입금계좌")
        if any(t in raw_tokens for t in ("주문서", "주문했", "결제", "주문 방법", "주문방법", "주문 어떻게", "주문링크", "구매링크")):
            out.append("주문방법")
        return out or raw_tokens[:2]

    return raw_tokens[:3]


def _format_tip_texts(category: str, keywords: List[str], match_count: int, sample_count: int) -> Tuple[str, str]:
    sub = "/".join(keywords[:2]) if keywords else ""
    if category == "SIZE_FIT":
        if sub and all(k in ("XS", "S", "M", "L", "XL", "2XL", "3XL", "XXL", "FREE", "44", "55", "66", "77", "88") for k in keywords[:2]):
            badge = f"💡 지금 사이즈({sub}) 질문이 많아요"
        elif sub:
            badge = f"💡 지금 사이즈·{sub} 질문이 많아요"
        else:
            badge = "💡 지금 사이즈·핏 질문이 많아요"
        detail = f"최근 채팅 {sample_count}건 중 {match_count}건이 사이즈·핏 문의입니다."
        return badge, detail

    if category == "SHIPPING":
        if "배송비" in keywords:
            badge = "💡 배송비 안내가 필요해 보여요"
        elif sub:
            badge = f"💡 지금 {sub} 안내가 필요해 보여요"
        else:
            badge = "💡 지금 배송·출고 일정 안내가 필요해 보여요"
        detail = f"최근 채팅 {sample_count}건 중 {match_count}건이 배송·배송비 문의입니다."
        return badge, detail

    if category == "COLOR_OPTION":
        if sub and any(k in _COLOR_SUBTOKENS for k in keywords):
            badge = f"💡 지금 {sub} 색상 문의가 많아요"
        else:
            badge = "💡 지금 색상·옵션 질문이 많아요"
        detail = f"최근 채팅 {sample_count}건 중 {match_count}건이 색상·옵션 문의입니다."
        return badge, detail

    if category == "MATERIAL_CARE":
        if any(k in ("세탁", "드라이", "물세탁", "건조기") for k in keywords):
            badge = "💡 지금 세탁·관리 방법 안내가 필요해 보여요"
        else:
            badge = "💡 지금 소재·착용감 질문이 많아요"
        detail = f"최근 채팅 {sample_count}건 중 {match_count}건이 소재·세탁 문의입니다."
        return badge, detail

    if category == "PRICE_DISCOUNT":
        if "쿠폰" in keywords:
            badge = "💡 지금 쿠폰·할인 혜택 질문이 많아요"
        else:
            badge = "💡 지금 가격·할인 안내가 필요해 보여요"
        detail = f"최근 채팅 {sample_count}건 중 {match_count}건이 가격·할인 문의입니다."
        return badge, detail

    if category == "STOCK_URGENCY":
        badge = "💡 지금 재고·품절 문의가 늘고 있어요"
        detail = f"최근 채팅 {sample_count}건 중 {match_count}건이 재고·재입고 문의입니다."
        return badge, detail

    if category == "ORDER_SURGE":
        if "입금계좌" in keywords:
            badge = "💡 지금 입금 계좌·주문 안내가 필요해 보여요"
        else:
            badge = "💡 지금 주문 방법 질문이 이어지고 있어요"
        detail = f"최근 채팅 {sample_count}건 중 {match_count}건이 주문·결제 관련 채팅입니다."
        return badge, detail

    badge = "💡 시청자 호응이 높아요! 핀 상품 혜택을 한 번 더 강조해 보세요"
    detail = f"최근 채팅 {sample_count}건 중 {match_count}건이 긍정 반응·호응 메시지입니다."
    return badge, detail


def analyze_recent_chats(
    chats: List[Dict[str, Any]],
    window_limit: int = 40,
    window_sec: int = 120,
) -> Dict[str, Any]:
    """
    최근 라이브 채팅 목록을 오프라인 규칙·키워드로 분석해 모바일 호스트 1줄 팁을 반환합니다.
    """
    viewer_all = [c for c in (chats or []) if isinstance(c, dict) and not _is_excluded_chat(c)]
    viewer_chats = _slice_recent_window(viewer_all, window_limit=window_limit)
    in_window, ref_dt = _filter_by_time_window(viewer_chats, window_sec=window_sec)
    sample_count = len(in_window)
    updated_at = ref_dt.strftime("%Y-%m-%d %H:%M:%S")

    if sample_count == 0:
        return {
            "has_tip": False,
            "tip_id": "",
            "category": "IDLE",
            "priority": "IDLE",
            "badge_text": "",
            "detail_text": "",
            "match_count": 0,
            "sample_count": 0,
            "keywords": [],
            "updated_at": updated_at,
        }

    bucket_hits: List[Dict[str, Any]] = []
    for spec in _BUCKET_SPECS:
        match_count = 0
        ordered_tokens: List[str] = []
        latest_idx = -1
        for idx, chat in enumerate(in_window):
            msg = str(chat.get("message") or "").strip()
            matched, toks = _match_bucket(spec, msg)
            if matched:
                match_count += 1
                latest_idx = idx
                for t in toks:
                    if t not in ordered_tokens:
                        ordered_tokens.append(t)

        if match_count == 0:
            continue

        is_urgent = spec["priority"] == "URGENT"
        min_needed = 1 if (sample_count < 5 and is_urgent) else 2
        if match_count < min_needed:
            continue

        bucket_hits.append({
            "category": spec["category"],
            "priority": spec["priority"],
            "urgent_rank": spec["urgent_rank"],
            "match_count": match_count,
            "latest_idx": latest_idx,
            "raw_tokens": ordered_tokens,
        })

    if not bucket_hits:
        return {
            "has_tip": False,
            "tip_id": "",
            "category": "IDLE",
            "priority": "IDLE",
            "badge_text": "",
            "detail_text": "",
            "match_count": 0,
            "sample_count": sample_count,
            "keywords": [],
            "updated_at": updated_at,
        }

    # 최다 매칭 버킷 우선, 동률 시 긴급도 순위 -> 최근 매칭 순
    best = max(
        bucket_hits,
        key=lambda item: (item["match_count"], item["urgent_rank"], item["latest_idx"]),
    )
    category = best["category"]
    keywords = _extract_display_keywords(category, best["raw_tokens"])
    badge_text, detail_text = _format_tip_texts(
        category=category,
        keywords=keywords,
        match_count=best["match_count"],
        sample_count=sample_count,
    )
    kw_slug = "/".join(keywords) if keywords else "GEN"
    tip_id = f"{category}:{best['match_count']}:{kw_slug}"

    return {
        "has_tip": True,
        "tip_id": tip_id,
        "category": category,
        "priority": best["priority"],
        "badge_text": badge_text,
        "detail_text": detail_text,
        "match_count": best["match_count"],
        "sample_count": sample_count,
        "keywords": keywords,
        "updated_at": updated_at,
    }
