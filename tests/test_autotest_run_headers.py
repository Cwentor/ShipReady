import unittest
from types import SimpleNamespace
from qa.owner_target.autotest_run_headers import RunHeaderWindow


ORIGIN = "http://127.0.0.1:41321"


class Page:
    def __init__(self):
        self.main_frame = object()
        self.handlers = {}

    def on(self, name, fn):
        self.handlers[name] = fn

    def remove_listener(self, name, fn):
        assert self.handlers.pop(name) == fn


class Request:
    method = "POST"
    url = ORIGIN + "/api/v1/runs"
    resource_type = "xhr"
    redirected_from = redirected_to = None

    def __init__(self, page, key=None):
        self.frame = page.main_frame
        self.key = key
        self.reply = SimpleNamespace(status=201, from_service_worker=False)

    def response(self):
        return self.reply

    def header_value(self, name):
        assert name == "idempotency-key"
        return self.key


class HeaderWindowTests(unittest.TestCase):
    def setUp(self):
        self.p = Page()

    def collect(self, *requests, end="requestfinished"):
        with RunHeaderWindow(self.p, ORIGIN) as window:
            for req in requests:
                self.p.handlers["request"](req)
            if end:
                for req in reversed(requests):
                    self.p.handlers[end](req)
        self.assertFalse(self.p.handlers)
        return window.result()

    def test_no_request_is_distinct_from_no_header(self):
        self.assertEqual(self.collect(), ("NO_MATCH", ()))
        self.assertEqual(self.collect(Request(self.p)), ("OBSERVED", ("ABSENT",)))

    def test_observe_start_order_without_disclosing_values(self):
        rows = [Request(self.p, x) for x in ("private-a", "private-b", "private-a", None)]
        self.assertEqual(self.collect(*rows), ("OBSERVED", ("K1", "K2", "K1", "ABSENT")))

    def test_exact_endpoint(self):
        for url in (ORIGIN + "/api/v1/runs/abc/retry", ORIGIN + "/api/v1/runs?x=1",
                    "http://127.0.0.1:41322/api/v1/runs"):
            req = Request(self.p)
            req.url = url
            self.assertEqual(self.collect(req), ("NO_MATCH", ()))

    def test_incomplete(self):
        for end in (None, "requestfailed"):
            self.assertEqual(self.collect(Request(self.p), end=end), ("UNVERIFIED", ()))

    def test_unreliable_source(self):
        for attr, value in (("redirected_from", object()), ("frame", object()),
                            ("resource_type", "document"), ("redirected_to", object())):
            req = Request(self.p)
            setattr(req, attr, value)
            self.assertEqual(self.collect(req), ("UNVERIFIED", ()))
        req = Request(self.p)
        req.reply.from_service_worker = True
        self.assertEqual(self.collect(req), ("UNVERIFIED", ()))

    def test_ambiguous_or_unreadable(self):
        for key in ("", "a, b", "x"*121, "bad key"):
            self.assertEqual(self.collect(Request(self.p, key)), ("UNVERIFIED", ()))
        req = Request(self.p)
        req.header_value = None
        self.assertEqual(self.collect(req), ("UNVERIFIED", ()))

    def test_one_use_only(self):
        with RunHeaderWindow(self.p, ORIGIN) as window:
            with self.assertRaises(RuntimeError):
                window.result()
        with self.assertRaises(RuntimeError):
            window.__enter__()
        with self.assertRaises(ValueError):
            RunHeaderWindow(self.p, "http://example.invalid:1234")
