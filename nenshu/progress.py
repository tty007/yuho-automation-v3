"""共有プログレスステート (webui のリアルタイム表示用).

CLI/launchd から呼ばれるパイプライン関数は `progress(current, total, label)` という
コールバックを受け取り、webui からはこの ProgressState.update を渡してもらう。
"""

from __future__ import annotations

import threading
import time
from typing import Callable

ProgressCallback = Callable[[int, int, str], None]


class StopRequested(Exception):
    """ユーザーが処理の停止を要求したときに raise される."""


class ProgressState:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self.action: str | None = None
        self.label: str = ""
        self.current: int = 0
        self.total: int = 0
        self.started_ts: float | None = None
        self.finished_ts: float | None = None
        self.error: str | None = None
        self.running: bool = False
        self.stopped: bool = False

    def start(self, action: str) -> None:
        with self._lock:
            self._stop.clear()
            self.action = action
            self.label = "準備中..."
            self.current = 0
            self.total = 0
            self.started_ts = time.time()
            self.finished_ts = None
            self.error = None
            self.running = True
            self.stopped = False

    def request_stop(self) -> None:
        self._stop.set()

    def stop_requested(self) -> bool:
        return self._stop.is_set()

    def check_stop(self) -> None:
        """セット済みなら StopRequested を raise する (ループの先頭で呼ぶ用)."""
        if self._stop.is_set():
            raise StopRequested()

    def update(self, current: int, total: int, label: str = "") -> None:
        with self._lock:
            self.current = current
            self.total = total
            if label:
                self.label = label

    def finish(self, error: str | None = None, stopped: bool = False) -> None:
        with self._lock:
            self.running = False
            self.finished_ts = time.time()
            self.error = error
            self.stopped = stopped
            if stopped:
                self.label = "ユーザーにより停止"
            elif error is None and self.total > 0:
                self.current = self.total
                self.label = "完了"

    def snapshot(self) -> dict:
        with self._lock:
            percent = int(100 * self.current / self.total) if self.total else 0
            return {
                "action": self.action,
                "label": self.label,
                "current": self.current,
                "total": self.total,
                "percent": percent,
                "started_ts": self.started_ts,
                "finished_ts": self.finished_ts,
                "elapsed": (
                    (self.finished_ts or time.time()) - self.started_ts
                    if self.started_ts
                    else 0
                ),
                "error": self.error,
                "running": self.running,
                "stopped": self.stopped,
                "stop_requested": self._stop.is_set(),
            }


PROGRESS = ProgressState()
