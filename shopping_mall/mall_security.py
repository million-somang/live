# -*- coding: utf-8 -*-
"""
독립 쇼핑몰 전용 보안 코어 모듈 (shopping_mall/mall_security.py)
- shopping_mall 폴더 단독 Git 배포 시에도 외부 의존성 없이 동일 보안 계층을 제공합니다.
"""

import os
import re
import json
import time
import hmac
import html as _html
from html.parser import HTMLParser
import base64
import hashlib
import ipaddress
import secrets
from threading import RLock
from typing import Any, Optional
from urllib.parse import urlparse
from werkzeug.security import generate_password_hash, check_password_hash


def load_or_create_secret_key(env_var_name: str, key_file_path: str) -> str:
    env_val = (os.getenv(env_var_name) or "").strip()
    if len(env_val) >= 24:
        return env_val
    try:
        if os.path.exists(key_file_path):
            with open(key_file_path, "r", encoding="utf-8") as f:
                saved = f.read().strip()
                if len(saved) >= 32:
                    return saved
        new_key = secrets.token_hex(32)
        with open(key_file_path, "w", encoding="utf-8") as f:
            f.write(new_key)
        return new_key
    except OSError as exc:
        print(f"[ShoppingMall] 시크릿 키 파일 로드/생성 경고({key_file_path}): {exc}")
        return secrets.token_hex(32)


def hash_password(password: str) -> str:
    return generate_password_hash(str(password or ""), method="scrypt")


def verify_password(password_hash: str, password: str) -> bool:
    if not password_hash or not password:
        return False
    try:
        return check_password_hash(str(password_hash), str(password))
    except (ValueError, TypeError):
        return False


def validate_password_policy(password: str, min_len: int = 8) -> tuple:
    pw = str(password or "")
    if len(pw) < min_len:
        return False, f"비밀번호는 최소 {min_len}자 이상이어야 합니다."
    if len(pw) > 128:
        return False, "비밀번호가 너무 깁니다 (최대 128자)."
    has_letter = bool(re.search(r"[A-Za-z가-힣]", pw))
    has_digit = bool(re.search(r"[0-9]", pw))
    if not (has_letter and has_digit):
        return False, "비밀번호는 문자와 숫자를 모두 포함해야 합니다."
    return True, "OK"


def validate_guest_password_policy(password: str, min_len: int = 4) -> tuple:
    pw = str(password or "").strip()
    if len(pw) < min_len:
        return False, f"비회원 주문 조회 비밀번호는 최소 {min_len}자 이상 입력해 주세요."
    if len(pw) > 64:
        return False, "비밀번호는 64자 이하로 입력해 주세요."
    return True, "OK"


def constant_time_equals(val_a: str, val_b: str) -> bool:
    if not val_a or not val_b:
        return False
    try:
        return hmac.compare_digest(
            str(val_a).encode("utf-8"),
            str(val_b).encode("utf-8")
        )
    except (ValueError, TypeError):
        return False


def is_safe_redirect_url(target: Any) -> bool:
    if not target or not isinstance(target, str):
        return False
    target = target.strip()
    if not target.startswith("/") or target.startswith("//") or target.startswith("/\\"):
        return False
    parsed = urlparse(target)
    return not parsed.scheme and not parsed.netloc


def get_csrf_token(session_obj) -> str:
    tok = session_obj.get("_csrf_token")
    if not tok or not isinstance(tok, str) or len(tok) < 32:
        tok = secrets.token_hex(32)
        session_obj["_csrf_token"] = tok
    return tok


def rotate_session(session_obj, preserve_keys=None):
    preserved = {}
    if preserve_keys:
        for k in preserve_keys:
            if k in session_obj:
                preserved[k] = session_obj[k]
    session_obj.clear()
    for k, v in preserved.items():
        session_obj[k] = v
    session_obj["_csrf_token"] = secrets.token_hex(32)


def verify_csrf_token(session_obj, req_obj) -> bool:
    expected = session_obj.get("_csrf_token")
    if not expected:
        return False

    candidate = (
        req_obj.headers.get("X-CSRF-Token")
        or req_obj.headers.get("X-CSRFToken")
        or req_obj.form.get("csrf_token")
        or ""
    ).strip()

    if not candidate and req_obj.is_json:
        data = req_obj.get_json(silent=True)
        if isinstance(data, dict):
            candidate = str(data.get("_csrf_token") or data.get("csrf_token") or "").strip()

    return constant_time_equals(expected, candidate)


def build_csrf_auto_inject_snippet(csrf_token: str) -> str:
    safe_tok = str(csrf_token or "").replace('"', "").replace("'", "")
    return f"""<meta name="csrf-token" content="{safe_tok}">
<script id="__ag_csrf_bootstrap__">
(function() {{
    const TOKEN = "{safe_tok}";
    window.__CSRF_TOKEN__ = TOKEN;
    function isSameOrigin(urlStr) {{
        if (!urlStr) return true;
        const s = String(urlStr);
        if (s.startsWith('/') && !s.startsWith('//')) return true;
        try {{
            const u = new URL(s, window.location.origin);
            return u.origin === window.location.origin;
        }} catch (e) {{
            return false;
        }}
    }}
    if (window.fetch && !window.fetch.__csrfWrapped) {{
        const origFetch = window.fetch.bind(window);
        const wrappedFetch = function(input, init) {{
            try {{
                const url = (typeof input === 'string') ? input : (input && input.url ? input.url : '');
                const method = String((init && init.method) || (input && input.method) || 'GET').toUpperCase();
                if (['POST', 'PUT', 'DELETE', 'PATCH'].includes(method) && isSameOrigin(url)) {{
                    init = Object.assign({{}}, init || {{}});
                    if (init.headers instanceof Headers) {{
                        if (!init.headers.has('X-CSRF-Token')) init.headers.set('X-CSRF-Token', TOKEN);
                    }} else if (Array.isArray(init.headers)) {{
                        init.headers = init.headers.concat([['X-CSRF-Token', TOKEN]]);
                    }} else {{
                        init.headers = Object.assign({{'X-CSRF-Token': TOKEN}}, init.headers || {{}});
                    }}
                }}
            }} catch (e) {{}}
            return origFetch(input, init);
        }};
        wrappedFetch.__csrfWrapped = true;
        window.fetch = wrappedFetch;
    }}
    function injectForms() {{
        document.querySelectorAll('form').forEach(function(form) {{
            const m = String(form.getAttribute('method') || 'GET').toUpperCase();
            if (m === 'POST' && !form.querySelector('input[name="csrf_token"]')) {{
                const inp = document.createElement('input');
                inp.type = 'hidden';
                inp.name = 'csrf_token';
                inp.value = TOKEN;
                form.appendChild(inp);
            }}
        }});
    }}
    if (document.readyState === 'loading') {{
        document.addEventListener('DOMContentLoaded', injectForms);
    }} else {{
        injectForms();
    }}
    document.addEventListener('submit', function(e) {{
        const form = e.target;
        if (form && form.tagName === 'FORM' && String(form.getAttribute('method') || 'GET').toUpperCase() === 'POST') {{
            if (!form.querySelector('input[name="csrf_token"]')) {{
                const inp = document.createElement('input');
                inp.type = 'hidden';
                inp.name = 'csrf_token';
                inp.value = TOKEN;
                form.appendChild(inp);
            }}
        }}
    }}, true);
}})();
</script>"""


def inject_csrf_into_html_response(response, csrf_token: str):
    try:
        ctype = response.headers.get("Content-Type", "")
        if "text/html" not in ctype.lower():
            return response
        if getattr(response, "direct_passthrough", False):
            return response
        body = response.get_data(as_text=True)
        if "__ag_csrf_bootstrap__" in body:
            return response
        snippet = build_csrf_auto_inject_snippet(csrf_token)
        if "</head>" in body:
            body = body.replace("</head>", snippet + "\n</head>", 1)
        elif "</body>" in body:
            body = body.replace("</body>", snippet + "\n</body>", 1)
        else:
            body = snippet + "\n" + body
        response.set_data(body)
    except Exception as exc:
        print(f"[ShoppingMall] CSRF HTML 주입 경고: {exc}")
    return response


def create_signed_token(secret_key: str, purpose: str, payload: Optional[dict] = None, ttl_sec: int = 86400) -> str:
    now = int(time.time())
    body = {
        "p": str(purpose),
        "iat": now,
        "exp": now + int(ttl_sec),
        "d": payload or {}
    }
    raw_json = json.dumps(body, separators=(",", ":"), sort_keys=True).encode("utf-8")
    b64_body = base64.urlsafe_b64encode(raw_json).decode("ascii").rstrip("=")
    sig = hmac.new(
        str(secret_key).encode("utf-8"),
        b64_body.encode("ascii"),
        hashlib.sha256
    ).hexdigest()
    return f"{b64_body}.{sig}"


def verify_signed_token(secret_key: Any, purpose: Any, token: Any):
    if not token or not isinstance(token, str) or "." not in token:
        return None
    try:
        b64_body, sig = token.rsplit(".", 1)
        expected_sig = hmac.new(
            str(secret_key).encode("utf-8"),
            b64_body.encode("ascii"),
            hashlib.sha256
        ).hexdigest()
        if not hmac.compare_digest(expected_sig, sig):
            return None
        pad = "=" * ((4 - len(b64_body) % 4) % 4)
        raw_json = base64.urlsafe_b64decode((b64_body + pad).encode("ascii"))
        body = json.loads(raw_json.decode("utf-8"))
        if body.get("p") != str(purpose):
            return None
        if int(body.get("exp", 0)) < int(time.time()):
            return None
        return body.get("d") if isinstance(body.get("d"), dict) else {}
    except (ValueError, TypeError):
        return None


class SlidingWindowRateLimiter:
    def __init__(self):
        self._lock = RLock()
        self._hits = {}
        self._last_cleanup = time.time()

    def check(self, bucket: str, key: str, max_requests: int, window_sec: float) -> tuple:
        now = time.time()
        bkey = (str(bucket), str(key or "anon"))
        with self._lock:
            if now - self._last_cleanup > 120.0:
                self._cleanup(now)
                self._last_cleanup = now
            arr = self._hits.get(bkey, [])
            cutoff = now - float(window_sec)
            arr = [ts for ts in arr if ts > cutoff]
            if len(arr) >= int(max_requests):
                retry_after = max(1, int(round(window_sec - (now - arr[0]))))
                self._hits[bkey] = arr
                return False, retry_after
            arr.append(now)
            self._hits[bkey] = arr
            return True, 0

    def reset(self, bucket: str, key: str):
        with self._lock:
            self._hits.pop((str(bucket), str(key or "anon")), None)

    def _cleanup(self, now: float):
        expired_keys = [k for k, arr in self._hits.items() if not arr or (now - arr[-1]) > 600.0]
        for k in expired_keys:
            self._hits.pop(k, None)


rate_limiter = SlidingWindowRateLimiter()


def _is_loopback_or_private_ip(ip_str: str) -> bool:
    s = str(ip_str or "").strip().strip("[]").lower()
    if not s:
        return False
    if s == "localhost":
        return True
    try:
        addr = ipaddress.ip_address(s)
        return bool(addr.is_loopback or addr.is_private)
    except ValueError:
        return False


def _origin_from_url(url_str: str) -> str:
    s = str(url_str or "").strip()
    if not s:
        return ""
    try:
        parsed = urlparse(s)
    except Exception:
        return ""
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https") or not parsed.netloc:
        return ""
    return f"{scheme}://{parsed.netloc.lower()}"


def is_trusted_cors_origin(origin: str, request_host_url: str = "", extra_origins=None) -> bool:
    norm_origin = _origin_from_url(origin)
    if not norm_origin:
        return False
    parsed = urlparse(norm_origin)
    scheme = (parsed.scheme or "").lower()
    hostname = (parsed.hostname or "").lower()
    if not hostname:
        return False

    req_origin = _origin_from_url(request_host_url)
    if req_origin and norm_origin == req_origin:
        return True

    if _is_loopback_or_private_ip(hostname):
        return True

    if scheme == "https" and (hostname.endswith(".lhr.life") or hostname.endswith(".localhost.run")):
        return True

    allowed_set = set()
    for env_key in ("STUDIO_PUBLIC_URL", "MALL_PUBLIC_URL", "PLATFORM_PUBLIC_URL"):
        env_orig = _origin_from_url(os.getenv(env_key, ""))
        if env_orig:
            allowed_set.add(env_orig)
    raw_extra = (os.getenv("CORS_ALLOWED_ORIGINS") or "").split(",")
    for item in raw_extra:
        env_orig = _origin_from_url(item)
        if env_orig:
            allowed_set.add(env_orig)
    if extra_origins:
        for item in extra_origins:
            ex_orig = _origin_from_url(item)
            if ex_orig:
                allowed_set.add(ex_orig)

    return norm_origin in allowed_set


def get_trusted_client_ip(req_obj) -> str:
    remote = str(getattr(req_obj, "remote_addr", "") or "").strip()
    trust_proxy = str(os.getenv("TRUST_PROXY_HEADERS") or "").strip().lower() in ("1", "true", "yes", "on")
    if trust_proxy and _is_loopback_or_private_ip(remote):
        headers = getattr(req_obj, "headers", None)
        if headers is not None:
            xff = str(headers.get("X-Forwarded-For") or "").strip()
            if xff:
                first = xff.split(",")[0].strip()
                if first:
                    return first
            real_ip = str(headers.get("X-Real-IP") or "").strip()
            if real_ip:
                return real_ip
    return remote or "unknown"


def apply_security_headers(
    response,
    allow_framing: bool = False,
    is_sensitive: bool = False,
    allow_media_devices: bool = False,
):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("X-XSS-Protection", "1; mode=block")
    if allow_media_devices:
        response.headers.setdefault(
            "Permissions-Policy",
            "camera=(self), microphone=(self), geolocation=(), payment=(), usb=()",
        )
    else:
        response.headers.setdefault(
            "Permissions-Policy",
            "camera=(), microphone=(), geolocation=(), payment=(), usb=()",
        )
    if not allow_framing:
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        response.headers.setdefault(
            "Content-Security-Policy",
            "base-uri 'self'; object-src 'none'; frame-ancestors 'self'",
        )
    else:
        response.headers.setdefault(
            "Content-Security-Policy",
            "base-uri 'self'; object-src 'none'",
        )
    if is_sensitive:
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, private"
        response.headers["Pragma"] = "no-cache"
    return response


# ---------------------------------------------------------------------------
# Product Detail HTML Sanitizer & Plain-Text Stripper (Allowlist-based)
# ---------------------------------------------------------------------------

_DETAIL_BLOCKED_SUBTREE_TAGS = frozenset({
    "script", "style", "iframe", "object", "embed", "applet", "svg", "math",
    "template", "noscript", "form", "textarea", "select", "option", "button",
})

_DETAIL_BLOCKED_VOID_TAGS = frozenset({"input", "meta", "link", "base"})

_DETAIL_VOID_TAGS = frozenset({"br", "hr", "img", "col"})

_DETAIL_ALLOWED_TAGS = frozenset({
    "p", "br", "div", "span", "hr", "blockquote", "section", "article",
    "h1", "h2", "h3", "h4", "h5", "h6",
    "strong", "b", "em", "i", "u", "s", "del", "ins", "sub", "sup", "small", "mark", "code",
    "ul", "ol", "li", "figure", "figcaption",
    "a", "img",
    "table", "thead", "tbody", "tfoot", "tr", "th", "td", "colgroup", "col", "caption",
})

_DETAIL_ALLOWED_STYLE_PROPS = frozenset({
    "color", "background", "background-color", "font-size", "font-weight", "font-style",
    "text-decoration", "text-align", "text-transform", "line-height", "letter-spacing", "word-break",
    "box-sizing", "opacity", "list-style",
    "margin", "margin-top", "margin-right", "margin-bottom", "margin-left",
    "padding", "padding-top", "padding-right", "padding-bottom", "padding-left",
    "border", "border-top", "border-right", "border-bottom", "border-left",
    "border-color", "border-width", "border-style", "border-radius", "border-collapse",
    "width", "max-width", "min-width", "height", "max-height", "vertical-align", "display",
    "gap", "flex", "flex-direction", "flex-wrap", "justify-content", "align-items", "grid-template-columns",
})

_DETAIL_ALLOWED_DISPLAY_VALUES = frozenset({
    "block", "inline", "inline-block", "flex", "grid", "table", "table-cell", "table-row",
})

_DANGEROUS_CSS_RE = re.compile(
    r"(url\s*\(|expression\s*\(|@import|behavior\s*:|-moz-binding|javascript:|vbscript:|data:|/\*|<|>)",
    re.IGNORECASE,
)

_DIM_ATTR_RE = re.compile(r"^\d{1,4}(?:px|%)?$", re.IGNORECASE)
_PLAIN_BLOCK_BREAK_TAGS = frozenset({
    "p", "br", "div", "li", "tr", "th", "td", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "hr",
})


def _is_safe_detail_url(raw_url: Any, *, allow_mailto: bool = False, allow_hash: bool = False) -> str:
    val = re.sub(r"[\x00-\x1f\x7f]", "", str(raw_url or "")).strip()
    if not val:
        return ""
    if allow_hash and val.startswith("#"):
        return val
    if val.startswith("/"):
        if val.startswith("//") or val.startswith("/\\"):
            return ""
        return val
    lower = val.lower()
    if lower.startswith("http://") or lower.startswith("https://"):
        return val
    if allow_mailto and lower.startswith("mailto:"):
        return val
    return ""


def _sanitize_inline_style(raw_style: Any) -> str:
    text = str(raw_style or "").strip()
    if not text:
        return ""
    cleaned_parts: list[str] = []
    for decl in text.split(";"):
        decl = decl.strip()
        if not decl or ":" not in decl:
            continue
        prop, val = decl.split(":", 1)
        prop_clean = prop.strip().lower()
        val_clean = re.sub(r"[\x00-\x1f\x7f]", "", val).strip()
        if not prop_clean or not val_clean:
            continue
        if prop_clean not in _DETAIL_ALLOWED_STYLE_PROPS:
            continue
        if _DANGEROUS_CSS_RE.search(val_clean):
            continue
        if prop_clean == "display" and val_clean.lower() not in _DETAIL_ALLOWED_DISPLAY_VALUES:
            continue
        cleaned_parts.append(f"{prop_clean}: {val_clean}")
    return "; ".join(cleaned_parts)


class _DetailHTMLSanitizer(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.open_stack: list[str] = []
        self.blocked_stack: list[str] = []

    def _sanitize_attrs(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        has_target_blank = False
        has_img_loading = False
        for raw_name, raw_val in attrs:
            if not raw_name:
                continue
            name = raw_name.strip().lower()
            if name.startswith("on"):
                continue
            val = "" if raw_val is None else str(raw_val)
            if name == "style":
                clean_style = _sanitize_inline_style(val)
                if clean_style:
                    out.append(("style", clean_style))
                continue
            if tag == "a":
                if name == "href":
                    safe_href = _is_safe_detail_url(val, allow_mailto=True, allow_hash=True)
                    if safe_href:
                        out.append(("href", safe_href))
                elif name == "title":
                    out.append(("title", val[:200]))
                elif name == "target" and val.strip().lower() == "_blank":
                    has_target_blank = True
                    out.append(("target", "_blank"))
            elif tag == "img":
                if name == "src":
                    safe_src = _is_safe_detail_url(val, allow_mailto=False, allow_hash=False)
                    if safe_src:
                        out.append(("src", safe_src))
                elif name in ("alt", "title"):
                    out.append((name, val[:200]))
                elif name in ("width", "height"):
                    v_dim = val.strip()
                    if _DIM_ATTR_RE.match(v_dim):
                        out.append((name, v_dim))
                elif name == "loading" and val.strip().lower() in ("lazy", "eager"):
                    has_img_loading = True
                    out.append(("loading", val.strip().lower()))
            elif tag in ("th", "td"):
                if name in ("colspan", "rowspan"):
                    try:
                        n = int(val.strip())
                        if 1 <= n <= 20:
                            out.append((name, str(n)))
                    except (ValueError, TypeError):
                        pass
                elif name == "align" and val.strip().lower() in ("left", "center", "right"):
                    out.append(("align", val.strip().lower()))
            elif tag == "col" and name == "span":
                try:
                    n = int(val.strip())
                    if 1 <= n <= 20:
                        out.append(("span", str(n)))
                except (ValueError, TypeError):
                    pass
        if tag == "a" and has_target_blank:
            out.append(("rel", "noopener noreferrer"))
        if tag == "img" and not has_img_loading:
            out.append(("loading", "lazy"))
        return out

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]):
        t = str(tag or "").strip().lower()
        if not t:
            return
        if t in _DETAIL_BLOCKED_VOID_TAGS:
            return
        if t in _DETAIL_BLOCKED_SUBTREE_TAGS:
            self.blocked_stack.append(t)
            return
        if self.blocked_stack or t not in _DETAIL_ALLOWED_TAGS:
            return
        clean_attrs = self._sanitize_attrs(t, attrs)
        if t == "img" and not any(k == "src" for k, _ in clean_attrs):
            return
        attr_str = "".join(f' {k}="{_html.escape(v, quote=True)}"' for k, v in clean_attrs)
        self.parts.append(f"<{t}{attr_str}>")
        if t not in _DETAIL_VOID_TAGS:
            self.open_stack.append(t)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, Optional[str]]]):
        t = str(tag or "").strip().lower()
        if not t or t in _DETAIL_BLOCKED_VOID_TAGS or t in _DETAIL_BLOCKED_SUBTREE_TAGS:
            return
        if self.blocked_stack or t not in _DETAIL_ALLOWED_TAGS:
            return
        clean_attrs = self._sanitize_attrs(t, attrs)
        if t == "img" and not any(k == "src" for k, _ in clean_attrs):
            return
        attr_str = "".join(f' {k}="{_html.escape(v, quote=True)}"' for k, v in clean_attrs)
        if t in _DETAIL_VOID_TAGS:
            self.parts.append(f"<{t}{attr_str}>")
        else:
            self.parts.append(f"<{t}{attr_str}></{t}>")

    def handle_endtag(self, tag: str):
        t = str(tag or "").strip().lower()
        if not t:
            return
        if self.blocked_stack:
            if t in _DETAIL_BLOCKED_SUBTREE_TAGS and t in self.blocked_stack:
                while self.blocked_stack:
                    popped = self.blocked_stack.pop()
                    if popped == t:
                        break
            return
        if t in _DETAIL_VOID_TAGS or t not in _DETAIL_ALLOWED_TAGS:
            return
        if t in self.open_stack:
            while self.open_stack:
                popped = self.open_stack.pop()
                self.parts.append(f"</{popped}>")
                if popped == t:
                    break

    def handle_data(self, data: str):
        if self.blocked_stack or not data:
            return
        self.parts.append(_html.escape(data, quote=False))

    def handle_comment(self, data: str):
        return

    def get_sanitized_html(self) -> str:
        while self.open_stack:
            popped = self.open_stack.pop()
            self.parts.append(f"</{popped}>")
        return "".join(self.parts).strip()


_ESCAPED_HTML_HINT_RE = re.compile(
    r"&lt;(?:div|p|h[1-6]|table|img|section|article|ul|ol|blockquote|span|strong)\b[^&]*&gt;|&lt;!--",
    re.IGNORECASE,
)
_REAL_RICH_HTML_RE = re.compile(
    r"<(?:h[1-6]|table|img|strong|em|ul|ol|blockquote|span|a|section|article)\b|<p\s+style=|<div\s+style=",
    re.IGNORECASE,
)
_RECOVERED_HTML_TAG_RE = re.compile(
    r"<(?:div|p|h[1-6]|table|img|section|article|ul|ol|blockquote|span|strong)\b[^>]*>",
    re.IGNORECASE,
)


def _maybe_unescape_pasted_html(text: str) -> str:
    """contenteditable 에디터에 HTML 소스가 일반 텍스트로 붙여넣어져 이스케이프 저장된 경우 실제 HTML로 복원합니다."""
    if not text or not _ESCAPED_HTML_HINT_RE.search(text) or _REAL_RICH_HTML_RE.search(text):
        return text
    unwrapped = re.sub(r"</?(?:div|p)\b[^>]*>|<br\s*/?>", "\n", text, flags=re.IGNORECASE)
    unescaped = _html.unescape(unwrapped)
    if _RECOVERED_HTML_TAG_RE.search(unescaped):
        return unescaped
    return text


def sanitize_detail_html(raw_html: Any, max_len: int = 100000) -> str:
    """상품 상세 본문 HTML을 허용 목록 기반으로 정제하고 기존 평문 줄바꿈을 보존합니다."""
    text = str(raw_html or "")[:max_len].strip()
    if not text:
        return ""
    text = _maybe_unescape_pasted_html(text).strip()
    if not re.search(r"<[a-zA-Z!/]", text):
        escaped = _html.escape(text, quote=False)
        return escaped.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "<br>")
    parser = _DetailHTMLSanitizer()
    parser.feed(text)
    parser.close()
    return parser.get_sanitized_html()


class _PlainTextHTMLStripper(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.chunks: list[str] = []
        self.blocked_stack: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]):
        t = str(tag or "").strip().lower()
        if t in _DETAIL_BLOCKED_VOID_TAGS:
            return
        if t in _DETAIL_BLOCKED_SUBTREE_TAGS:
            self.blocked_stack.append(t)
            return
        if not self.blocked_stack and t in _PLAIN_BLOCK_BREAK_TAGS:
            self.chunks.append(" ")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, Optional[str]]]):
        t = str(tag or "").strip().lower()
        if not self.blocked_stack and t in _PLAIN_BLOCK_BREAK_TAGS:
            self.chunks.append(" ")

    def handle_endtag(self, tag: str):
        t = str(tag or "").strip().lower()
        if self.blocked_stack:
            if t in _DETAIL_BLOCKED_SUBTREE_TAGS and t in self.blocked_stack:
                while self.blocked_stack:
                    if self.blocked_stack.pop() == t:
                        break
            return
        if t in _PLAIN_BLOCK_BREAK_TAGS:
            self.chunks.append(" ")

    def handle_data(self, data: str):
        if not self.blocked_stack and data:
            self.chunks.append(data)


def strip_html_to_plain_text(raw_html: Any, max_len: int = 300) -> str:
    """OG 메타 태그 등 평문 전용 컨텍스트를 위해 HTML 태그와 스크립트를 제거합니다."""
    text = str(raw_html or "").strip()
    if not text:
        return ""
    parser = _PlainTextHTMLStripper()
    parser.feed(text)
    parser.close()
    plain = re.sub(r"\s+", " ", "".join(parser.chunks)).strip()
    return plain[:max_len]
