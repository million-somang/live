# -*- coding: utf-8 -*-
"""
테넌트 런타임 리소스 관리 및 강제 종료 모듈 (tenant_runtime.py)
- SUSPENDED / TERMINATED 전환 시 해당 테넌트의 FFmpeg/RTMP, Playwright 시뮬캐스트/사이트미러,
  3사 채팅 폴러, 활성 SSE/MJPEG 스트림, 로컬 에이전트 브릿지, 활성 토큰/세션을 즉시 종료·무효화합니다.
"""

import logging
import threading
import time
from typing import Any, Callable, Dict, List, Optional

import database
import tenant_core

_logger = logging.getLogger(__name__)

_runtime_lock = threading.RLock()

# tenant_slug -> token_epoch (상태 전환 시 +1 하여 기존 cam_token / ov_token / 세션 무효화)
_tenant_token_epochs: Dict[str, int] = {}

# tenant_slug -> bool (True면 활성 스트림/SSE/MJPEG 루프 즉시 종료)
_tenant_stream_stopped: Dict[str, bool] = {}

# tenant_slug -> dict[kind, list[resource]]
_tenant_resources: Dict[str, Dict[str, List[Any]]] = {}

# tenant_slug ('__hq__' 또는 normalized slug) -> 런타임 싱글턴 상태 맵
_tenant_runtime_states: Dict[str, Dict[str, Any]] = {}

# 외부 모듈(예: live_commerce_server.py)에서 등록하는 전역 teardown 훅
_teardown_hooks: List[Callable[[str, str], Optional[Dict[str, Any]]]] = []


def _new_camera_channels() -> Dict[int, Dict[str, Any]]:
    return {
        1: {
            "frame": None,
            "timestamp": 0.0,
            "seq": 0,
            "source": "none",
            "intervals_ms": [],
            "webrtc_heartbeat": 0.0,
            "client_state": "idle",
            "client_message": "",
            "client_ip": "",
            "client_updated_at": 0.0,
        },
        2: {
            "frame": None,
            "timestamp": 0.0,
            "seq": 0,
            "source": "none",
            "intervals_ms": [],
            "webrtc_heartbeat": 0.0,
            "client_state": "idle",
            "client_message": "",
            "client_ip": "",
            "client_updated_at": 0.0,
        },
    }


def _new_camera_switcher_state() -> Dict[str, Any]:
    return {
        "active_main_cam": 1,
        "layout_mode": "single",
        "pip_position": "bottom-right",
        "pip_scale": 0.32,
        "cam1_label": "CAM 1 (메인/정면)",
        "cam2_label": "CAM 2 (서브/디테일)",
        "cam1_mirrored": False,
        "cam2_mirrored": False,
        "updated_at": 0.0,
    }


def _new_remote_bridged_local_host_info() -> Dict[str, Any]:
    return {
        "local_ip": "",
        "pc_ip": "",
        "https_port": 5443,
        "http_port": 5000,
        "updated_at": 0.0,
        "cameras": {},
    }


def _runtime_key(tenant_slug: Optional[str]) -> str:
    norm = tenant_core.normalize_tenant_slug(tenant_slug)
    return norm or "__hq__"


def get_tenant_runtime_state(tenant_slug: Optional[str] = None) -> Dict[str, Any]:
    """테넌트별 격리된 인메모리 런타임 상태(카메라/WebRTC/오버레이/중복캐시/시퀀스/서비스)를 반환합니다."""
    key = _runtime_key(tenant_slug)
    with _runtime_lock:
        state = _tenant_runtime_states.get(key)
        if state is None:
            state = {
                "tenant_key": key,
                "camera_channels": _new_camera_channels(),
                "camera_switcher_state": _new_camera_switcher_state(),
                "camera_switcher_loaded": False,
                "webrtc_sessions": {},
                "remote_cam_signals": {},
                "host_preview_frame": {"frame": None, "ts": 0.0},
                "broadcast_reset_seq": int(time.time()),
                "pending_orders": [],
                "recent_chat_fingerprints": {},
                "recent_outbound_fingerprints": {},
                "cached_cam_token": {"tok": "", "ts": 0.0, "epoch": 1},
                "cached_ov_token": {"tok": "", "ts": 0.0, "epoch": 1},
                "remote_bridged_local_host_info": _new_remote_bridged_local_host_info(),
                "services": {},
            }
            _tenant_runtime_states[key] = state
        return state


def get_or_create_tenant_service(
    tenant_slug: Optional[str],
    service_key: str,
    factory: Callable[[], Any],
) -> Any:
    """테넌트별 격리된 서비스/매니저/스트리머/폴러 인스턴스를 지연 생성·반환합니다."""
    state = get_tenant_runtime_state(tenant_slug)
    services = state["services"]
    svc = services.get(service_key)
    if svc is not None:
        return svc
    with _runtime_lock:
        svc = services.get(service_key)
        if svc is None:
            svc = factory()
            services[service_key] = svc
        return svc


def list_tenant_runtime_keys() -> List[str]:
    with _runtime_lock:
        return list(_tenant_runtime_states.keys())


def snapshot_tenant_services(tenant_slug: Optional[str] = None) -> Dict[str, Any]:
    """테넌트별 서비스 맵 스냅샷을 _runtime_lock 하에서 안전하게 반환합니다."""
    key = _runtime_key(tenant_slug)
    with _runtime_lock:
        state = _tenant_runtime_states.get(key)
        if not state:
            return {}
        return dict(state.get("services") or {})


def register_tenant_teardown_hook(hook_fn: Callable[[str, str], Optional[Dict[str, Any]]]) -> None:
    """서버 런타임(예: live_commerce_server)의 테넌트 강제 종료 콜백을 등록합니다."""
    if not callable(hook_fn):
        return
    with _runtime_lock:
        if hook_fn not in _teardown_hooks:
            _teardown_hooks.append(hook_fn)


def register_tenant_resource(tenant_slug: str, kind: str, resource: Any) -> None:
    """테넌트별 실행 리소스(프로세스/폴러/브라우저/스트림 등)를 등록합니다."""
    slug = tenant_core.normalize_tenant_slug(tenant_slug)
    if not slug or resource is None:
        return
    with _runtime_lock:
        bucket = _tenant_resources.setdefault(slug, {})
        items = bucket.setdefault(str(kind or "other"), [])
        if resource not in items:
            items.append(resource)


def unregister_tenant_resource(tenant_slug: str, kind: str, resource: Any) -> None:
    """테넌트별 실행 리소스 등록을 해제합니다."""
    slug = tenant_core.normalize_tenant_slug(tenant_slug)
    if not slug:
        return
    with _runtime_lock:
        bucket = _tenant_resources.get(slug)
        if not bucket:
            return
        items = bucket.get(str(kind or "other"))
        if items and resource in items:
            items.remove(resource)


def get_tenant_token_epoch(tenant_slug: str) -> int:
    """현재 테넌트의 토큰 에포크(세대 번호)를 반환합니다."""
    slug = tenant_core.normalize_tenant_slug(tenant_slug)
    if not slug:
        return 1
    with _runtime_lock:
        return int(_tenant_token_epochs.get(slug, 1))


def bump_tenant_token_epoch(tenant_slug: str) -> int:
    """테넌트 토큰 에포크를 증가시켜 기존 발급된 토큰/페어링을 무효화합니다."""
    slug = tenant_core.normalize_tenant_slug(tenant_slug)
    if not slug:
        return 1
    with _runtime_lock:
        nxt = int(_tenant_token_epochs.get(slug, 1)) + 1
        _tenant_token_epochs[slug] = nxt
        return nxt


def mark_tenant_stream_stopped(tenant_slug: str) -> None:
    """해당 테넌트의 SSE/MJPEG 스트림 중단 플래그를 설정합니다."""
    slug = tenant_core.normalize_tenant_slug(tenant_slug)
    if not slug:
        return
    with _runtime_lock:
        _tenant_stream_stopped[slug] = True


def reset_tenant_stream_stop(tenant_slug: str) -> None:
    """정지 해제(APPROVED 복구) 시 스트림 중단 플래그를 해제합니다."""
    slug = tenant_core.normalize_tenant_slug(tenant_slug)
    if not slug:
        return
    with _runtime_lock:
        _tenant_stream_stopped.pop(slug, None)


def should_continue_stream(tenant_slug: Optional[str]) -> bool:
    """SSE/MJPEG 제너레이터 루프에서 해당 테넌트가 계속 스트리밍 가능한지 확인합니다."""
    if not tenant_slug:
        return True
    slug = tenant_core.normalize_tenant_slug(tenant_slug)
    if not slug:
        return True
    with _runtime_lock:
        if _tenant_stream_stopped.get(slug):
            return False
    try:
        tenant = database.get_tenant_by_slug(slug)
        if not tenant or str(tenant.get("status") or "").upper() != "APPROVED":
            return False
    except Exception:
        return False
    return True


def _stop_resource_obj(obj: Any) -> bool:
    """등록된 리소스 객체에 대해 stop/disconnect/terminate/close를 안전하게 호출합니다."""
    for method_name in ("stop_all", "stop", "disconnect", "terminate", "kill", "close"):
        fn = getattr(obj, method_name, None)
        if callable(fn):
            try:
                if method_name == "stop_all":
                    try:
                        fn(close_browsers=True)
                    except TypeError:
                        fn()
                else:
                    fn()
                return True
            except Exception as exc:
                _logger.warning("Failed to stop resource %r via %s: %s", obj, method_name, exc)
    return False


def teardown_tenant_runtime(tenant_slug: str, reason: str = "") -> Dict[str, Any]:
    """
    테넌트가 SUSPENDED 또는 TERMINATED 상태로 전환될 때 호출되어
    활성 방송/송출/Playwright/채팅폴러/스트림/에이전트/토큰을 즉시 종료·무효화합니다.
    """
    slug = tenant_core.normalize_tenant_slug(tenant_slug)
    if not slug:
        return {"ok": False, "tenant_slug": "", "stopped": [], "message": "tenant_slug가 비어 있습니다."}

    stopped_items: List[str] = []
    obs_db_path: Optional[str] = None
    try:
        t_rec = database.get_tenant_by_slug(slug)
        if isinstance(t_rec, dict) and t_rec.get("obs_db_path"):
            obs_db_path = str(t_rec["obs_db_path"])
    except Exception as exc:
        _logger.warning("Failed to lookup tenant obs_db_path for %s: %s", slug, exc)

    resource_items: List[tuple] = []
    service_items: List[tuple] = []

    with _runtime_lock:
        _tenant_stream_stopped[slug] = True
        new_epoch = int(_tenant_token_epochs.get(slug, 1)) + 1
        _tenant_token_epochs[slug] = new_epoch
        stopped_items.append(f"token_epoch:{new_epoch}")

        bucket = _tenant_resources.pop(slug, {})
        for kind, objs in bucket.items():
            for idx, obj in enumerate(objs):
                resource_items.append((kind, idx, obj))

        rt_state = _tenant_runtime_states.get(slug)
        if rt_state:
            rt_state["cached_cam_token"] = {"tok": "", "ts": 0.0, "epoch": new_epoch}
            rt_state["cached_ov_token"] = {"tok": "", "ts": 0.0, "epoch": new_epoch}
            rt_state["webrtc_sessions"].clear()
            rt_state["remote_cam_signals"].clear()
            rt_state["camera_channels"] = _new_camera_channels()
            bridge_info = rt_state.get("remote_bridged_local_host_info")
            if isinstance(bridge_info, dict):
                bridge_info.update(_new_remote_bridged_local_host_info())
            else:
                rt_state["remote_bridged_local_host_info"] = _new_remote_bridged_local_host_info()
            service_items = list(rt_state.get("services", {}).items())

        hooks = list(_teardown_hooks)

    with database.tenant_obs_db_context(obs_db_path, tenant_slug=slug):
        for kind, idx, obj in resource_items:
            if _stop_resource_obj(obj):
                stopped_items.append(f"{kind}[{idx}]")
        for svc_name, svc_obj in service_items:
            if _stop_resource_obj(svc_obj):
                stopped_items.append(f"service:{svc_name}")

        for hook_fn in hooks:
            try:
                res = hook_fn(slug, reason)
                if isinstance(res, dict) and res.get("stopped"):
                    stopped_items.extend([str(x) for x in res["stopped"]])
            except Exception as exc:
                _logger.warning("Tenant teardown hook error for %s: %s", slug, exc)
                stopped_items.append(f"hook_error:{exc}")

    try:
        database.log_security_audit(
            action="TENANT_RUNTIME_TEARDOWN",
            actor_id="SYSTEM",
            detail=f"slug={slug}, reason={reason or 'status_change'}, stopped={','.join(stopped_items)}",
        )
    except Exception as exc:
        _logger.warning("Failed to log TENANT_RUNTIME_TEARDOWN audit for %s: %s", slug, exc)

    return {
        "ok": True,
        "tenant_slug": slug,
        "token_epoch": new_epoch,
        "stopped": stopped_items,
        "timestamp": time.time(),
    }
