from django.core.handlers.rsgi import RSGIHandler
from django.core.signals import request_started
from django.db import close_old_connections
from django.test import SimpleTestCase, override_settings


class FakeScope:
    proto = "http"
    http_version = "1.1"
    scheme = "http"

    def __init__(
        self,
        method="GET",
        path="/",
        query_string="",
        headers=None,
        client="127.0.0.1:50000",
        server="testserver:80",
    ):
        self.method = method
        self.path = path
        self.query_string = query_string
        self.headers = headers or {}
        self.client = client
        self.server = server


class FakeProtocol:
    def __init__(self, *chunks):
        self.chunks = chunks
        self.status = None
        self.headers = None
        self.body = None

    async def __call__(self):
        return b"".join(self.chunks)

    async def __aiter__(self):
        for chunk in self.chunks:
            yield chunk

    def response_bytes(self, status, headers, body):
        self.status = status
        self.headers = headers
        self.body = body


@override_settings(ROOT_URLCONF="rsgi.urls")
class RSGIHandlerTests(SimpleTestCase):
    def setUp(self):
        request_started.disconnect(close_old_connections)
        self.addCleanup(request_started.connect, close_old_connections)

    async def test_post_body_chunks_are_joined(self):
        proto = FakeProtocol(b"Echo", b"!")
        scope = FakeScope(method="POST", path="/post/")
        await RSGIHandler().__rsgi__(scope, proto)
        self.assertEqual(proto.status, 200)
        self.assertEqual(proto.body, b"Echo!")

    async def test_body_over_data_upload_max_memory_size_is_rejected(self):
        proto = FakeProtocol(b"x" * 10)
        scope = FakeScope(method="POST", path="/post/")
        with (
            self.settings(DATA_UPLOAD_MAX_MEMORY_SIZE=5),
            self.assertLogs("django.security.RequestDataTooBig", "WARNING"),
        ):
            await RSGIHandler().__rsgi__(scope, proto)
        self.assertEqual(proto.status, 400)
        self.assertNotEqual(proto.body, b"x" * 10)
