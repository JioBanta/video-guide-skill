"""Lightweight peak-RSS sampler for a stage process and its children."""
import threading
import time

import psutil


class PeakSampler:
    def __init__(self, interval_s=0.25):
        self.interval_s = interval_s
        self.peak_mb = 0.0
        self._stop = threading.Event()
        self._thread = None
        self._proc = psutil.Process()

    def _sample(self):
        total = 0.0
        try:
            procs = [self._proc] + self._proc.children(recursive=True)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            return
        for p in procs:
            try:
                total += p.memory_info().rss
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        mb = total / (1024 * 1024)
        if mb > self.peak_mb:
            self.peak_mb = mb

    def _run(self):
        while not self._stop.is_set():
            self._sample()
            time.sleep(self.interval_s)

    def start(self):
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return self

    def stop(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2)
        self._sample()
        return round(self.peak_mb, 1)
