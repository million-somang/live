# -*- coding: utf-8 -*-
"""
실시간 채팅 폴러 베이스 클래스 모듈 (stream_pollers.py)
- YouTube / TikTok / Instagram 직접 채팅 폴러의 공통 수명주기, 인터럽트 가능 대기,
  중복 제거, 에러 상태 기록 및 기본 상태 스냅샷을 제공합니다.
"""

from collections import deque
from datetime import datetime
import re
import threading
import time
from typing import Any, Callable, Dict, Iterable, Optional


class BaseDirectChatPoller:
    """3사 직접 채팅 수집 폴러의 공통 기반 클래스."""

    def __init__(self, tenant_slug: str = "", obs_db_path: Optional[str] = None):
        self.tenant_slug = str(tenant_slug or "").strip().lower()
        self.obs_db_path = str(obs_db_path) if obs_db_path else None
        self.lock = threading.Lock()
        self.active = False
        self.channel_input = ""
        self.broadcast_title = ""
        self.status_text = "대기 중"
        self.last_error = ""
        self.collected_count = 0
        self.last_chat_at = None
        self.seen_ids = deque(maxlen=5000)
        self._worker_thread = None
        self._stop_flag = False
        self._worker_gen = 0

    def _sleep_interruptible(self, seconds: float, my_gen: int) -> bool:
        end_t = time.time() + float(seconds)
        while time.time() < end_t:
            if self._stop_flag or not self.active or self._worker_gen != my_gen:
                return False
            time.sleep(min(0.4, max(0.05, end_t - time.time())))
        return not (self._stop_flag or not self.active or self._worker_gen != my_gen)

    def _begin_connect(self, channel_input: str, status_text: str, broadcast_title: str = "") -> int:
        with self.lock:
            self._worker_gen += 1
            my_gen = self._worker_gen
            self._stop_flag = False
            self.active = True
            self.channel_input = channel_input
            self.broadcast_title = broadcast_title
            self.status_text = status_text
            self.last_error = ""
            return my_gen

    def _spawn_worker(self, target: Callable[..., Any], args: tuple = ()) -> threading.Thread:
        th = threading.Thread(target=target, args=args, daemon=True)
        self._worker_thread = th
        th.start()
        return th

    def _disconnect_base(self, status_text: str = "연결 해제됨") -> None:
        with self.lock:
            self._worker_gen += 1
            self._stop_flag = True
            self.active = False
            self.status_text = status_text

    def disconnect(self) -> Dict[str, Any]:
        self._disconnect_base()
        return {"ok": True, "message": "채팅 연결이 해제되었습니다.", "state": self.get_state()}

    def _record_worker_error(self, my_gen: int, err: Any, status_text: str) -> None:
        with self.lock:
            if self._worker_gen == my_gen:
                self.last_error = str(err)
                self.status_text = status_text

    def _base_state_dict(self, channel_input_value: str) -> Dict[str, Any]:
        return {
            "active": self.active,
            "channel_input": channel_input_value,
            "broadcast_title": self.broadcast_title,
            "status_text": self.status_text,
            "last_error": self.last_error,
            "collected_count": self.collected_count,
            "last_chat_at": self.last_chat_at,
        }

    def get_state(self) -> Dict[str, Any]:
        with self.lock:
            return self._base_state_dict(self.channel_input)

    def _mark_chat_seen_and_count(self, dedup_keys: Iterable[str]) -> bool:
        keys = [k for k in dedup_keys if k]
        with self.lock:
            for k in keys:
                if k in self.seen_ids:
                    return False
            for k in keys:
                self.seen_ids.append(k)
            self.collected_count += 1
            self.last_chat_at = datetime.now().strftime("%H:%M:%S")
        return True

    def _ingest_social_chat_item(
        self,
        *,
        platform_upper: str,
        platform_lower: str,
        source_tag: str,
        key_prefix: str,
        default_author: str,
        platform_label_ko: str,
        msg_id: Any,
        author: Any,
        channel_id: Any,
        msg_text: Any,
        avatar_url: str = "",
        badge_str: str = "",
        is_initial_batch: bool = False,
        platform_tracker: Any = None,
        process_chat_fn: Optional[Callable[[Dict[str, Any]], Any]] = None,
    ) -> None:
        clean_text = str(msg_text or "").strip()
        clean_author = str(author or channel_id or default_author).strip()
        if not clean_text:
            return
        dedup_key = str(msg_id or f"{key_prefix}_{clean_author}_{clean_text}")
        author_norm = re.sub(r"\s+", " ", clean_author).strip().lower()
        msg_norm = re.sub(r"\s+", " ", clean_text).strip()
        norm_content_key = f"{key_prefix}_norm_{author_norm}_{msg_norm}"
        if not self._mark_chat_seen_and_count((dedup_key, norm_content_key)):
            return

        if is_initial_batch:
            if platform_tracker is not None:
                platform_tracker.record_user_presence(
                    platform_raw=platform_upper,
                    user=clean_author,
                    message=clean_text,
                    category="CHAT",
                    channel_id=str(channel_id or clean_author),
                    avatar=avatar_url,
                    badge=badge_str,
                    increment_chat=True,
                )
        else:
            try:
                if process_chat_fn is not None:
                    process_chat_fn({
                        "id": dedup_key,
                        "chatname": clean_author,
                        "chatmessage": clean_text,
                        "type": platform_lower,
                        "source": source_tag,
                    })
                if platform_tracker is not None:
                    platform_tracker.record_user_presence(
                        platform_raw=platform_upper,
                        user=clean_author,
                        message=clean_text,
                        channel_id=str(channel_id or clean_author),
                        avatar=avatar_url,
                        badge=badge_str,
                        increment_chat=False,
                    )
            except Exception as proc_err:
                print(f"⚠️ [{platform_label_ko} 직접 채팅 처리 오류] {proc_err}", flush=True)
