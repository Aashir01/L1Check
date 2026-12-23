"""Reads queued files in the background."""

from __future__ import annotations

import logging
import threading
import time

from . import security
from .config import Settings
from .db import Database
from .extraction import Extractor
from .services import claim_job, process_file
from .storage import Storage

log = logging.getLogger(__name__)


class Worker:
    def __init__(self, settings: Settings, db: Database, storage: Storage, extractor: Extractor):
        self.settings, self.db, self.storage, self.extractor = settings, db, storage, extractor
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._threads: list[threading.Thread] = []
        self._cleaned = 0.0

    def run_once(self) -> bool:
        with self.db.factory() as s:
            job = claim_job(s, self.settings)
            if job is None:
                return False
            process_file(s, self.storage, self.settings, self.extractor, job)
            return True

    def run_until_idle(self) -> None:
        while self.run_once():
            pass

    def _housekeeping(self) -> None:
        if time.monotonic() - self._cleaned < 3600 and self._cleaned:
            return
        self._cleaned = time.monotonic()
        with self.db.session() as s:
            security.purge_expired(s, self.settings)

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self._housekeeping()
                busy = self.run_once()
            except Exception:
                log.exception("The worker hit an error and carries on")
                busy = False
            if not busy:
                self._wake.wait(self.settings.worker_poll_seconds)
                self._wake.clear()

    def wake(self) -> None:
        self._wake.set()

    def start(self) -> None:
        for i in range(max(1, self.settings.worker_threads)):
            t = threading.Thread(target=self._loop, name=f"reader-{i}", daemon=True)
            t.start()
            self._threads.append(t)

    def stop(self, timeout: float = 10) -> None:
        self._stop.set()
        self._wake.set()
        for t in self._threads:
            t.join(timeout)

    def run_forever(self) -> None:
        self.start()
        try:
            while not self._stop.wait(1):
                pass
        except KeyboardInterrupt:
            pass
        self.stop()
