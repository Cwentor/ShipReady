"""Optional diagnostics for an already qualified, synchronous Playwright page.

Use one instance around the controlled observation window on one page.
Never dispatch an action, route traffic, read a body, or decide a verdict.
Call result() after leaving the context. Key groups are window-local only.
"""
from hashlib import sha256
from hmac import digest
import re
from secrets import token_bytes


class RunHeaderWindow:
    def __init__(self, page, approved_origin):
        # Narrow AutoTest default only. The caller still qualifies the full target.
        match = re.fullmatch(r"http://127[.]0[.]0[.]1:([1-9][0-9]{0,4})", approved_origin)
        if not match or int(match[1]) > 65535:
            raise ValueError("expected the approved IPv4 loopback origin and explicit port")
        self._page = page
        self._target = approved_origin + "/api/v1/runs"
        self._rows = []
        self._pending = {}
        self._listeners = []
        self._state = "new"
        self._invalid = False

    def __enter__(self):
        if self._state != "new":
            raise RuntimeError("use a fresh window")
        self._state = "active"
        try:
            for event, fn in (("request", self._start), ("requestfinished", self._finish),
                              ("requestfailed", self._failed)):
                self._page.on(event, fn)
                self._listeners.append((event, fn))
        except Exception:
            self._invalid = True
            self.__exit__(None, None, None)
            raise
        return self

    def _start(self, req):
        if self._state != "active":
            return
        try:
            if req.method != "POST" or req.url != self._target:
                return
            if (req.resource_type not in ("fetch", "xhr") or req.redirected_from is not None
                    or req.frame is not self._page.main_frame or req in self._pending
                    or len(self._rows) >= 32):
                self._invalid = True
                return
            self._pending[req] = len(self._rows)
            self._rows.append(None)
        except Exception:
            self._invalid = True

    def _finish(self, req):
        index = self._pending.pop(req, None)
        if index is not None:
            self._rows[index] = req

    def _failed(self, req):
        if req in self._pending:
            self._invalid = True
            self._pending.pop(req)

    def __exit__(self, exc_type, exc, tb):
        self._state = "closing"
        for event, fn in self._listeners:
            try:
                self._page.remove_listener(event, fn)
            except Exception:
                self._invalid = True
        self._invalid |= bool(self._pending) or exc_type is not None
        self._pending.clear()
        self._listeners.clear()
        groups = {}
        labels = []
        try:
            if not self._invalid:
                salt = token_bytes(32)
                for req in self._rows:
                    response = req.response()
                    if (response is None or response.from_service_worker or req.redirected_to is not None
                            or 300 <= response.status < 400):
                        self._invalid = True
                        break
                    key = req.header_value("idempotency-key")
                    if key is None:
                        labels.append("ABSENT")
                    elif not re.fullmatch(r"[!-+\x2d-\x7e]{1,120}", key):
                        # Empty, whitespace, joined duplicate or non-ASCII headers.
                        self._invalid = True
                        break
                    else:
                        tag = digest(salt, key.encode("ascii"), sha256)
                        labels.append(groups.setdefault(tag, "K" + str(len(groups) + 1)))
        except Exception:
            self._invalid = True
        finally:
            self._rows.clear()
            self._page = None
        self._result = (("UNVERIFIED", ()) if self._invalid else
                        ("OBSERVED", tuple(labels)) if labels else ("NO_MATCH", ()))
        self._state = "closed"

    def result(self):
        if self._state != "closed":
            raise RuntimeError("wait for the observation window to close")
        return self._result


class AsyncRunHeaderWindow(RunHeaderWindow):
    """Async Playwright counterpart for the platform's actual runner.

    One closed observation window, start-order groups, no arbitrary request
    body/URL/credential collection. Failure or ambiguous request invalidates
    the entire group; no native form or API replay is promoted to UI evidence.
    """
    async def __aenter__(self):
        # Base registration is synchronous even in Async Playwright.
        return self.__enter__()

    async def __aexit__(self, exc_type, exc, tb):
        self._state = "closing"
        for event, fn in self._listeners:
            try:
                self._page.remove_listener(event, fn)
            except Exception:
                self._invalid = True
        self._invalid |= bool(self._pending) or exc_type is not None
        self._pending.clear()
        self._listeners.clear()
        groups, labels = {}, []
        try:
            if not self._invalid:
                salt = token_bytes(32)
                for req in self._rows:
                    response = await req.response()
                    if (response is None or response.from_service_worker or req.redirected_to is not None
                            or 300 <= response.status < 400):
                        self._invalid = True
                        break
                    key = await req.header_value("idempotency-key")
                    if key is None:
                        labels.append("ABSENT")
                    elif not re.fullmatch(r"[!-+\x2d-\x7e]{1,120}", key):
                        self._invalid = True
                        break
                    else:
                        tag = digest(salt, key.encode("ascii"), sha256)
                        labels.append(groups.setdefault(tag, "K"+str(len(groups)+1)))
        except Exception:
            self._invalid = True
        finally:
            self._rows.clear()
            self._page = None
        self._result = (("UNVERIFIED", ()) if self._invalid else
                        ("OBSERVED", tuple(labels)) if labels else ("NO_MATCH", ()))
        self._state = "closed"
