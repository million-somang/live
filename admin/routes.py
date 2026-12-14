# -*- coding: utf-8 -*-
"""
독립 관리자 페이지 라우트 블루프린트 (admin/routes.py)
- URL Prefix: /admin
- 일반 OBS 스튜디오(/overlay/studio)와 완전히 분리된 관리자 전용 로그인(/admin/login) 및
  방송자 회원가입 승인/반려/정지, 초대 코드 관리, 비밀번호 변경, 보안 감사 로그를 제공합니다.
"""

from flask import Blueprint, render_template, request, jsonify, session, redirect, url_for, current_app, make_response
import os
import sys
import secrets
from typing import Optional
from urllib.parse import urlencode
from itsdangerous import URLSafeTimedSerializer, BadSignature, SignatureExpired
import database
import security_core
import tenant_provisioning
import tenant_runtime

# Phase 1: admin/routes.py에서 shopping_mall.mall_database 직접 import 및 shopping_mall.db 직접 접근 제거
admin_bp = Blueprint("admin_bp", __name__, url_prefix="/admin")

ADMIN_SESSION_COOKIE_NAME = "platform_admin_sid"
ADMIN_SESSION_COOKIE_PATH = "/admin"
ADMIN_SESSION_MAX_AGE = 86400 * 7


def _get_admin_serializer() -> URLSafeTimedSerializer:
    secret = str(current_app.secret_key or os.getenv("STUDIO_SECRET_KEY") or "dev-admin-secret")
    return URLSafeTimedSerializer(secret_key=secret, salt="platform_admin_sid_v1")


def _read_admin_session_payload() -> Optional[dict]:
    token = request.cookies.get(ADMIN_SESSION_COOKIE_NAME)
    if not token:
        return None
    try:
        data = _get_admin_serializer().loads(token, max_age=ADMIN_SESSION_MAX_AGE)
        return data if isinstance(data, dict) else None
    except (BadSignature, SignatureExpired, Exception):
        return None


def _write_admin_cookie(resp, user_id: int, csrf_token: str = ""):
    payload = {
        "studio_user_id": int(user_id),
        "studio_role": "ADMIN",
        "csrf_token": csrf_token or secrets.token_urlsafe(24),
    }
    token = _get_admin_serializer().dumps(payload)
    resp.set_cookie(
        ADMIN_SESSION_COOKIE_NAME,
        token,
        max_age=ADMIN_SESSION_MAX_AGE,
        path=ADMIN_SESSION_COOKIE_PATH,
        httponly=True,
        samesite="Lax",
        secure=bool(current_app.config.get("SESSION_COOKIE_SECURE", False)),
    )
    return resp


def _clear_admin_cookie(resp):
    resp.delete_cookie(ADMIN_SESSION_COOKIE_NAME, path=ADMIN_SESSION_COOKIE_PATH)
    return resp


def _parse_required_int(raw_val) -> Optional[int]:
    if raw_val is None or isinstance(raw_val, bool):
        return None
    try:
        return int(raw_val)
    except (TypeError, ValueError):
        return None


def _get_current_admin_user():
    payload = _read_admin_session_payload()
    if not payload:
        return None
    uid = payload.get("studio_user_id")
    if not uid:
        return None
    u = database.get_studio_user_by_id(uid)
    if not u or u.get("role") != "ADMIN" or u.get("status") != "APPROVED":
        return None
    return u


def _load_admin_orders_bundle():
    """Phase 1: 본사 쇼핑몰 주문 관리는 본사 6001 몰(/admin)로 이관되었으므로 교차 DB 조회를 수행하지 않습니다."""
    return {
        "mall_orders": [],
        "mall_orders_count": 0,
        "total_orders_count": 0,
        "total_orders_revenue": 0,
        "orders_migrated_to_hq_mall": True,
    }


@admin_bp.route("", methods=["GET"])
@admin_bp.route("/", methods=["GET"])
@admin_bp.route("/traffic", methods=["GET"])
@admin_bp.route("/orders", methods=["GET"])
def admin_dashboard():
    """통합 관리자 대시보드 메인 (/admin, /admin/orders, /admin/traffic)"""
    admin_user = _get_current_admin_user()
    if not admin_user:
        return redirect(url_for("admin_bp.admin_login"))

    users = database.list_studio_users()
    pending_users = [u for u in users if u["status"] == "PENDING"]
    approved_users = [u for u in users if u["status"] == "APPROVED"]
    tenants = database.list_tenants()
    tenant_summary = {
        "total": len(tenants),
        "approved": sum(1 for t in tenants if str(t.get("status") or "").upper() == "APPROVED"),
        "suspended": sum(1 for t in tenants if str(t.get("status") or "").upper() == "SUSPENDED"),
        "terminated": sum(1 for t in tenants if str(t.get("status") or "").upper() == "TERMINATED"),
        "pending": len(pending_users),
    }
    invite_codes = database.list_studio_invite_codes()
    audit_logs = database.list_security_audit_logs(limit=80)
    cloud_cfg = database.get_cloud_mall_config()
    products = database.get_all_products()
    if request.path.endswith("/traffic"):
        initial_tab = "traffic"
    elif request.path.endswith("/orders"):
        initial_tab = "orders"
    else:
        initial_tab = request.args.get("tab") or "orders"
    traffic_snapshot = security_core.traffic_monitor.get_snapshot()
    orders_bundle = _load_admin_orders_bundle()

    return render_template(
        "admin/dashboard.html",
        admin_user=admin_user,
        users=users,
        pending_count=len(pending_users),
        approved_count=len(approved_users),
        tenants=tenants,
        tenant_summary=tenant_summary,
        invite_codes=invite_codes,
        active_invites_count=sum(1 for c in invite_codes if c.get("is_active")),
        audit_logs=audit_logs,
        cloud_cfg=cloud_cfg,
        products=products,
        products_count=len(products),
        initial_tab=initial_tab,
        traffic_snapshot=traffic_snapshot,
        **orders_bundle,
    )


@admin_bp.route("/login", methods=["GET", "POST"])
def admin_login():
    """관리자 전용 로그인 페이지 (/admin/login) — 성공 시 OBS 스튜디오가 아닌 /admin으로 직행"""
    if request.method == "GET":
        if _get_current_admin_user():
            return redirect(url_for("admin_bp.admin_dashboard"))
        return render_template("admin/login.html", error=None)

    ip_addr = str(request.remote_addr or "unknown")
    allowed, retry_sec = security_core.rate_limiter.check("admin_login", ip_addr, max_requests=10, window_sec=60.0)
    if not allowed:
        msg = f"로그인 시도가 너무 많습니다. {retry_sec}초 후 다시 시도해 주세요."
        if request.is_json:
            return jsonify({"status": "error", "message": msg}), 429
        return render_template("admin/login.html", error=msg), 429

    if request.is_json:
        data = request.get_json(silent=True) or {}
        login_id = data.get("login_id") or data.get("username") or data.get("email") or ""
        password = data.get("password") or ""
    else:
        if not security_core.verify_csrf_token(session, request):
            return render_template("admin/login.html", error="CSRF 보안 토큰이 만료되었습니다. 다시 시도해 주세요."), 403
        login_id = request.form.get("login_id") or ""
        password = request.form.get("password") or ""

    res = database.authenticate_studio_user(login_id, password, ip_address=ip_addr)
    if not res.get("ok"):
        status_code = 423 if res.get("code") == "LOCKED" else 401
        if request.is_json:
            return jsonify({"status": "error", "code": res.get("code"), "message": res.get("message")}), status_code
        return render_template("admin/login.html", error=res.get("message")), status_code

    user = res["user"]
    if user.get("role") != "ADMIN" or user.get("status") != "APPROVED":
        database.log_security_audit("ADMIN_LOGIN_DENIED", actor_id=user.get("username", ""), ip_address=ip_addr, detail="non-admin attempted /admin/login")
        err_msg = "관리자(ADMIN) 권한이 없는 계정입니다. 일반 방송자는 /auth/login을 이용해 주세요."
        if request.is_json:
            return jsonify({"status": "error", "code": "ADMIN_REQUIRED", "message": err_msg}), 403
        return render_template("admin/login.html", error=err_msg), 403

    admin_csrf = security_core.get_csrf_token(session)

    if request.is_json:
        resp = make_response(jsonify({
            "status": "ok",
            "user": user,
            "csrf_token": admin_csrf,
            "redirect": "/admin"
        }), 200)
    else:
        resp = make_response(redirect(url_for("admin_bp.admin_dashboard")))
    return _write_admin_cookie(resp, user["id"], csrf_token=admin_csrf)


@admin_bp.route("/logout", methods=["GET", "POST"])
def admin_logout():
    """관리자 로그아웃 (/admin/logout) — platform_admin_sid 쿠키만 제거하여 일반 studio_sid와 분리"""
    if request.is_json:
        resp = make_response(jsonify({"status": "ok"}), 200)
    else:
        resp = make_response(redirect(url_for("admin_bp.admin_login")))
    _clear_admin_cookie(resp)
    return resp


def _get_mall_sso_secret() -> str:
    env_sec = (os.getenv("MALL_SYNC_SECRET") or "").strip()
    if env_sec:
        return env_sec
    try:
        cfg = database.get_cloud_mall_config() or {}
        cfg_sec = str(cfg.get("sync_secret") or "").strip()
        if cfg_sec:
            return cfg_sec
    except Exception:
        pass
    return str(current_app.secret_key or "").strip()


def _resolve_mall_public_url_for_sso() -> str:
    mall_port = int(os.getenv("MALL_PORT", 6001))
    raw_env_pub = (os.getenv("MALL_PUBLIC_URL") or "").strip().rstrip("/")
    if raw_env_pub and not any(h in raw_env_pub for h in ("localhost", "127.0.0.1")):
        return database._normalize_mall_port_url(raw_env_pub, mall_port)
    try:
        cfg = database.get_cloud_mall_config() or {}
        if cfg.get("is_remote") and cfg.get("mall_url"):
            return database._normalize_mall_port_url(str(cfg["mall_url"]), mall_port)
    except Exception:
        pass
    try:
        fwd_host = (request.headers.get("X-Forwarded-Host") or "").split(",")[0].strip()
        raw_host = fwd_host or (request.host or "localhost")
        if raw_host.startswith("[") and "]" in raw_host:
            hostname = raw_host[:raw_host.index("]") + 1]
        else:
            hostname = raw_host.split(":")[0].strip() or "localhost"
        scheme = (request.headers.get("X-Forwarded-Proto") or request.scheme or "http").split(",")[0].strip()
        return f"{scheme}://{hostname}:{mall_port}"
    except Exception:
        return f"http://localhost:{mall_port}"


@admin_bp.route("/mall-sso", methods=["GET"])
def admin_mall_sso():
    """Phase 1: 플랫폼 관리자 ↔ 본사 쇼핑몰 관리자 SSO 브릿지 폐지 (직접 로그인 일원화)."""
    return (
        "본사 쇼핑몰 관리자 SSO 연결은 폐지되었습니다. 본사 쇼핑몰 관리자 페이지(/admin)에서 직접 로그인해 주세요.",
        410,
    )


@admin_bp.route("/api/users/status", methods=["POST"])
def admin_api_user_status():
    """회원 가입 승인(APPROVED) / 반려(REJECTED) / 정지(SUSPENDED) / 해지(TERMINATED) / 대기(PENDING) 및 권한 변경"""
    admin_user = _get_current_admin_user()
    if not admin_user:
        return jsonify({"status": "error", "message": "관리자 권한이 필요합니다."}), 403

    data = request.get_json(silent=True) or {}
    uid = _parse_required_int(data.get("user_id"))
    raw_status = data.get("status")
    new_status = str(raw_status).strip().upper() if raw_status is not None else ""
    if uid is None or not new_status:
        return jsonify({"status": "error", "message": "필수 요청 파라미터(user_id, status)가 올바르지 않습니다."}), 400
    raw_role = data.get("role")
    new_role = str(raw_role).strip() if isinstance(raw_role, str) and raw_role.strip() else None
    actor = admin_user.get("username", "admin")
    ip_addr = str(request.remote_addr or "")

    if new_status == "APPROVED":
        target_user = database.get_studio_user_by_id(uid)
        if target_user and str(target_user.get("tenant_slug") or "").strip():
            prov_res = tenant_provisioning.approve_and_provision_user(uid, actor_id=actor, ip_address=ip_addr)
            return jsonify({"status": "ok" if prov_res.get("ok") else "error", **prov_res}), (200 if prov_res.get("ok") else 400)
    elif new_status == "REJECTED":
        reason = str(data.get("reject_reason") or data.get("reason") or "관리자 심사 반려").strip()
        reapply_blocked = bool(data.get("reapply_blocked", False))
        rej_res = database.reject_studio_user(uid, reject_reason=reason, reapply_blocked=reapply_blocked, actor_id=actor, ip_address=ip_addr)
        return jsonify({"status": "ok" if rej_res.get("ok") else "error", **rej_res}), (200 if rej_res.get("ok") else 400)
    elif new_status == "SUSPENDED":
        reason = str(data.get("suspended_reason") or data.get("reason") or "관리자 직권 일시정지").strip()
        susp_res = database.suspend_studio_user(uid, suspended_reason=reason, actor_id=actor, ip_address=ip_addr)
        if susp_res.get("ok") and susp_res.get("tenant_slug"):
            susp_res["teardown"] = tenant_runtime.teardown_tenant_runtime(susp_res["tenant_slug"], reason=reason)
        return jsonify({"status": "ok" if susp_res.get("ok") else "error", **susp_res}), (200 if susp_res.get("ok") else 400)
    elif new_status == "TERMINATED":
        reason = str(data.get("reason") or "관리자 해지 처리").strip()
        term_res = database.terminate_studio_user(uid, reason=reason, actor_id=actor, ip_address=ip_addr)
        if term_res.get("ok") and term_res.get("tenant_slug"):
            term_res["teardown"] = tenant_runtime.teardown_tenant_runtime(term_res["tenant_slug"], reason=reason)
        return jsonify({"status": "ok" if term_res.get("ok") else "error", **term_res}), (200 if term_res.get("ok") else 400)

    ok = database.update_studio_user_status(
        user_id=uid,
        new_status=new_status,
        new_role=new_role,
        actor_id=actor,
        ip_address=ip_addr,
    )
    return jsonify({
        "status": "ok" if ok else "error",
        "message": f"회원 상태가 [{new_status}]로 변경되었습니다." if ok else "상태 변경에 실패했습니다."
    }), (200 if ok else 400)


@admin_bp.route("/api/users/<int:user_id>/slug", methods=["POST"])
def admin_api_user_update_slug(user_id: int):
    """승인 대기(PENDING) 회원의 희망 회원식별자(tenant_slug) 검토 및 수정"""
    admin_user = _get_current_admin_user()
    if not admin_user:
        return jsonify({"status": "error", "message": "관리자 권한이 필요합니다."}), 403
    data = request.get_json(silent=True) or {}
    new_slug = data.get("tenant_slug") or data.get("slug") or ""
    res = database.update_pending_tenant_slug(
        user_id=user_id,
        new_slug=new_slug,
        actor_id=admin_user.get("username", "admin"),
        ip_address=str(request.remote_addr or ""),
    )
    return jsonify({"status": "ok" if res.get("ok") else "error", **res}), (200 if res.get("ok") else 400)


@admin_bp.route("/api/users/<int:user_id>/approve", methods=["POST"])
def admin_api_user_approve(user_id: int):
    """회원 가입 승인 및 원자적 자동 분양 프로비저닝 실행"""
    admin_user = _get_current_admin_user()
    if not admin_user:
        return jsonify({"status": "error", "message": "관리자 권한이 필요합니다."}), 403
    res = tenant_provisioning.approve_and_provision_user(
        user_id=user_id,
        actor_id=admin_user.get("username", "admin"),
        ip_address=str(request.remote_addr or ""),
    )
    return jsonify({"status": "ok" if res.get("ok") else "error", **res}), (200 if res.get("ok") else 400)


@admin_bp.route("/api/users/<int:user_id>/reject", methods=["POST"])
def admin_api_user_reject(user_id: int):
    """회원 가입 반려 (reject_reason 필수, reapply_blocked 옵션 지원)"""
    admin_user = _get_current_admin_user()
    if not admin_user:
        return jsonify({"status": "error", "message": "관리자 권한이 필요합니다."}), 403
    data = request.get_json(silent=True) or {}
    reason = str(data.get("reject_reason") or data.get("reason") or "").strip()
    if not reason:
        return jsonify({"status": "error", "message": "반려 사유(reject_reason)를 입력해 주세요."}), 400
    reapply_blocked = bool(data.get("reapply_blocked", False))
    res = database.reject_studio_user(
        user_id=user_id,
        reject_reason=reason,
        reapply_blocked=reapply_blocked,
        actor_id=admin_user.get("username", "admin"),
        ip_address=str(request.remote_addr or ""),
    )
    return jsonify({"status": "ok" if res.get("ok") else "error", **res}), (200 if res.get("ok") else 400)


@admin_bp.route("/api/users/<int:user_id>/suspend", methods=["POST"])
def admin_api_user_suspend(user_id: int):
    """승인 회원 일시정지 (SUSPENDED)"""
    admin_user = _get_current_admin_user()
    if not admin_user:
        return jsonify({"status": "error", "message": "관리자 권한이 필요합니다."}), 403
    data = request.get_json(silent=True) or {}
    reason = str(data.get("suspended_reason") or data.get("reason") or "").strip()
    res = database.suspend_studio_user(
        user_id=user_id,
        suspended_reason=reason,
        actor_id=admin_user.get("username", "admin"),
        ip_address=str(request.remote_addr or ""),
    )
    if res.get("ok") and res.get("tenant_slug"):
        res["teardown"] = tenant_runtime.teardown_tenant_runtime(res["tenant_slug"], reason=reason)
    return jsonify({"status": "ok" if res.get("ok") else "error", **res}), (200 if res.get("ok") else 400)


@admin_bp.route("/api/users/<int:user_id>/unsuspend", methods=["POST"])
def admin_api_user_unsuspend(user_id: int):
    """정지 회원 정상 복구 (APPROVED)"""
    admin_user = _get_current_admin_user()
    if not admin_user:
        return jsonify({"status": "error", "message": "관리자 권한이 필요합니다."}), 403
    res = database.unsuspend_studio_user(
        user_id=user_id,
        actor_id=admin_user.get("username", "admin"),
        ip_address=str(request.remote_addr or ""),
    )
    if res.get("ok") and res.get("tenant_slug"):
        tenant_runtime.reset_tenant_stream_stop(res["tenant_slug"])
    return jsonify({"status": "ok" if res.get("ok") else "error", **res}), (200 if res.get("ok") else 400)


@admin_bp.route("/api/users/<int:user_id>/terminate", methods=["POST"])
def admin_api_user_terminate(user_id: int):
    """회원 계약 해지 (TERMINATED) 및 회원식별자 영구 잠금"""
    admin_user = _get_current_admin_user()
    if not admin_user:
        return jsonify({"status": "error", "message": "관리자 권한이 필요합니다."}), 403
    data = request.get_json(silent=True) or {}
    reason = str(data.get("reason") or "").strip()
    res = database.terminate_studio_user(
        user_id=user_id,
        reason=reason,
        actor_id=admin_user.get("username", "admin"),
        ip_address=str(request.remote_addr or ""),
    )
    if res.get("ok") and res.get("tenant_slug"):
        res["teardown"] = tenant_runtime.teardown_tenant_runtime(res["tenant_slug"], reason=reason)
    return jsonify({"status": "ok" if res.get("ok") else "error", **res}), (200 if res.get("ok") else 400)


@admin_bp.route("/api/tenants", methods=["GET"])
def admin_api_tenants_list():
    """전체 분양 테넌트 목록 및 요약 지표 조회"""
    admin_user = _get_current_admin_user()
    if not admin_user:
        return jsonify({"status": "error", "message": "관리자 권한이 필요합니다."}), 403
    tenants = database.list_tenants()
    return jsonify({
        "status": "ok",
        "tenants": tenants,
        "summary": {
            "total": len(tenants),
            "approved": sum(1 for t in tenants if str(t.get("status") or "").upper() == "APPROVED"),
            "suspended": sum(1 for t in tenants if str(t.get("status") or "").upper() == "SUSPENDED"),
            "terminated": sum(1 for t in tenants if str(t.get("status") or "").upper() == "TERMINATED"),
        },
    }), 200


@admin_bp.route("/api/users/create", methods=["POST"])
def admin_api_user_create():
    """관리자가 직접 방송자 또는 관리자 계정을 신규 생성"""
    admin_user = _get_current_admin_user()
    if not admin_user:
        return jsonify({"status": "error", "message": "관리자 권한이 필요합니다."}), 403

    data = request.get_json(silent=True) or {}
    res = database.create_studio_user_by_admin(
        username=data.get("username", ""),
        email=data.get("email", ""),
        password=data.get("password", ""),
        display_name=data.get("display_name", ""),
        phone=data.get("phone", ""),
        role=data.get("role", "BROADCASTER"),
        status=data.get("status", "APPROVED"),
        actor_id=admin_user.get("username", "admin"),
        ip_address=str(request.remote_addr or "")
    )
    return jsonify({"status": "ok" if res.get("ok") else "error", **res}), (200 if res.get("ok") else 400)


@admin_bp.route("/api/users/delete", methods=["POST"])
def admin_api_user_delete():
    """회원 삭제 (마지막 관리자 삭제 방지 포함)"""
    admin_user = _get_current_admin_user()
    if not admin_user:
        return jsonify({"status": "error", "message": "관리자 권한이 필요합니다."}), 403

    data = request.get_json(silent=True) or {}
    uid = _parse_required_int(data.get("user_id"))
    if uid is None:
        return jsonify({"status": "error", "message": "올바른 회원 ID(user_id)가 필요합니다."}), 400
    res = database.delete_studio_user(
        user_id=uid,
        actor_id=admin_user.get("username", "admin"),
        ip_address=str(request.remote_addr or "")
    )
    return jsonify({"status": "ok" if res.get("ok") else "error", **res}), (200 if res.get("ok") else 400)


@admin_bp.route("/api/users/reset-password", methods=["POST"])
def admin_api_user_reset_password():
    """특정 회원의 비밀번호를 관리자가 재설정"""
    admin_user = _get_current_admin_user()
    if not admin_user:
        return jsonify({"status": "error", "message": "관리자 권한이 필요합니다."}), 403

    data = request.get_json(silent=True) or {}
    uid = _parse_required_int(data.get("user_id"))
    if uid is None:
        return jsonify({"status": "error", "message": "올바른 회원 ID(user_id)가 필요합니다."}), 400
    res = database.change_studio_user_password(
        user_id=uid,
        new_password=str(data.get("new_password") or ""),
        actor_id=admin_user.get("username", "admin"),
        ip_address=str(request.remote_addr or "")
    )
    return jsonify({"status": "ok" if res.get("ok") else "error", **res}), (200 if res.get("ok") else 400)


@admin_bp.route("/api/invite-codes", methods=["POST"])
def admin_api_invite_create():
    """즉시 승인용 초대 코드 생성"""
    admin_user = _get_current_admin_user()
    if not admin_user:
        return jsonify({"status": "error", "message": "관리자 권한이 필요합니다."}), 403

    data = request.get_json(silent=True) or {}
    res = database.create_studio_invite_code(
        code=data.get("code", ""),
        memo=data.get("memo", ""),
        max_uses=data.get("max_uses", 10),
        created_by=admin_user.get("username", "ADMIN")
    )
    return jsonify({"status": "ok" if res.get("ok") else "error", **res}), (200 if res.get("ok") else 400)


@admin_bp.route("/api/invite-codes/toggle", methods=["POST"])
def admin_api_invite_toggle():
    """초대 코드 활성/비활성 전환"""
    admin_user = _get_current_admin_user()
    if not admin_user:
        return jsonify({"status": "error", "message": "관리자 권한이 필요합니다."}), 403

    data = request.get_json(silent=True) or {}
    code_id = _parse_required_int(data.get("code_id"))
    if code_id is None:
        return jsonify({"status": "error", "message": "올바른 초대 코드 ID(code_id)가 필요합니다."}), 400
    ok = database.toggle_studio_invite_code(code_id, bool(data.get("is_active")))
    return jsonify({"status": "ok" if ok else "error"}), (200 if ok else 400)


@admin_bp.route("/api/change-password", methods=["POST"])
def admin_api_change_own_password():
    """관리자 본인 비밀번호 변경"""
    admin_user = _get_current_admin_user()
    if not admin_user:
        return jsonify({"status": "error", "message": "관리자 권한이 필요합니다."}), 403

    data = request.get_json(silent=True) or {}
    new_pw = data.get("new_password", "")
    res = database.change_studio_user_password(
        user_id=admin_user["id"],
        new_password=new_pw,
        actor_id=admin_user.get("username", "admin"),
        ip_address=str(request.remote_addr or "")
    )
    return jsonify({"status": "ok" if res.get("ok") else "error", **res}), (200 if res.get("ok") else 400)


@admin_bp.route("/api/traffic", methods=["GET"])
def admin_api_traffic_snapshot():
    """관리자 전용: 실시간 서버 인입/송출 트래픽 관제 스냅샷 조회"""
    admin_user = _get_current_admin_user()
    if not admin_user:
        return jsonify({"status": "error", "message": "관리자 권한이 필요합니다."}), 403
    return jsonify(security_core.traffic_monitor.get_snapshot()), 200


@admin_bp.route("/api/traffic/reset", methods=["POST"])
def admin_api_traffic_reset():
    """관리자 전용: 실시간 서버 트래픽 누적 카운터 초기화"""
    admin_user = _get_current_admin_user()
    if not admin_user:
        return jsonify({"status": "error", "message": "관리자 권한이 필요합니다."}), 403
    security_core.traffic_monitor.reset()
    database.log_security_audit(
        "ADMIN_TRAFFIC_RESET",
        actor_id=admin_user.get("username", "admin"),
        ip_address=str(request.remote_addr or ""),
        detail="관리자가 서버 트래픽 통계 카운터를 초기화함",
    )
    return jsonify(security_core.traffic_monitor.get_snapshot()), 200


@admin_bp.route("/api/mall-orders/status", methods=["POST"])
def admin_api_mall_order_status():
    """Phase 1: 쇼핑몰 주문 관리는 본사 쇼핑몰 관리자(/admin on 6001)로 이관됨."""
    admin_user = _get_current_admin_user()
    if not admin_user:
        return jsonify({"status": "error", "message": "관리자 권한이 필요합니다."}), 403
    return jsonify({
        "status": "error",
        "message": "쇼핑몰 주문 관리는 본사 쇼핑몰 관리자에서 직접 처리합니다.",
    }), 410
