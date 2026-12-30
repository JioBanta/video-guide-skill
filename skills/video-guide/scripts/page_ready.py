"""Waiting until the application is really ready: no loading indicators, no
pending requests, and the target visible, enabled and holding still."""
import time

from playwright.sync_api import Error as PlaywrightError

DEFAULT_BUSY = ('[aria-busy="true"], [data-slot="skeleton"], [data-slot="spinner"], '
                '[role="progressbar"], .animate-spin')
QUIET_S = 0.3
AMBIGUOUS_S = 5.0

_VISIBLE_BUSY = """sel => [...document.querySelectorAll(sel)].filter(e => {
  const r = e.getBoundingClientRect(), s = getComputedStyle(e);
  return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.opacity !== '0';
}).slice(0, 3).map(e => e.outerHTML.slice(0, 100))"""


class NotReady(RuntimeError):
    pass


class Watcher:
    def __init__(self, page, target_cfg):
        self.page = page
        busy = target_cfg.get("busy_selector")
        self.busy_selector = DEFAULT_BUSY if busy is None else busy
        self.pending = {}
        self.on_poll = None
        if target_cfg.get("wait_for_network", True):
            page.on("request", self._started)
            page.on("requestfinished", self._ended)
            page.on("requestfailed", self._ended)

    def _started(self, request):
        if request.resource_type in ("document", "fetch", "xhr"):
            self.pending[request] = f"{request.method} {request.url[:120]}"

    def _ended(self, request):
        self.pending.pop(request, None)

    def _state(self, selector, enabled, hidden):
        """(reason it is not ready or None, target box)."""
        try:
            busy = self.page.evaluate(_VISIBLE_BUSY, self.busy_selector) \
                if self.busy_selector else []
            if busy:
                return f"loading indicator still visible: {busy[0]}", None
            if self.pending:
                return f"request still pending: {next(iter(self.pending.values()))}", None
            if not selector:
                return None, None
            found = self.page.locator(selector)
            count = found.count()
            if hidden:
                return (f"{selector} is still visible" if count and found.first.is_visible()
                        else None), None
            if count > 1:
                return f"ambiguous: {selector} matches {count} elements", None
            if not count or not found.is_visible():
                return f"{selector} is not visible", None
            if enabled and not found.is_enabled():
                return f"{selector} is disabled", None
            return None, found.bounding_box(timeout=1000)
        except PlaywrightError as e:  # navigating or remounting: look again
            return f"page is changing ({str(e).splitlines()[0][:100]})", None

    def wait(self, selector=None, timeout_s=45.0, enabled=False, hidden=False):
        """Block until ready and stable for QUIET_S, else raise NotReady with the reason."""
        deadline = time.monotonic() + timeout_s
        since = last_box = ambiguous_since = None
        while True:
            if self.on_poll:
                self.on_poll()
            reason, box = self._state(selector, enabled, hidden)
            now = time.monotonic()
            if reason is None and (since is None or box != last_box):
                since, last_box = now, box
            elif reason is not None:
                since = None
            if reason is None and now - since >= QUIET_S:
                return
            if reason and reason.startswith("ambiguous"):
                ambiguous_since = ambiguous_since or now
                if now - ambiguous_since >= AMBIGUOUS_S:
                    raise NotReady(reason)
            else:
                ambiguous_since = None
            if now >= deadline:
                raise NotReady(f"not ready after {timeout_s:.0f}s: "
                               f"{reason or 'target keeps moving'}")
            self.page.wait_for_timeout(100)
