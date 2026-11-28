import asyncio
from io import BytesIO

from django.core.exceptions import RequestDataTooBig
from django.core.handlers.rsgi import RSGIHandler, RSGIRequest
from django.core.signals import request_finished, request_started
from django.db import close_old_connections
from django.test import SimpleTestCase, override_settings
from django.urls import path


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
        authority=None,
    ):
        self.method = method
        self.path = path
        self.query_string = query_string
        self.headers = headers or {}
        self.client = client
        self.server = server
        self.authority = authority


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

    def track_request_finished(self):
        senders = []

        async def receiver(sender, **kwargs):
            senders.append(sender)

        request_finished.connect(receiver)
        self.addCleanup(request_finished.disconnect, receiver)
        return senders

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

    async def test_request_finished_sent_once(self):
        senders = self.track_request_finished()
        scope = FakeScope(method="POST", path="/post/")
        await RSGIHandler().__rsgi__(scope, FakeProtocol())
        self.assertEqual(senders, [RSGIHandler])

    async def test_request_finished_sent_once_when_view_is_cancelled(self):
        senders = self.track_request_finished()
        view_started = asyncio.Event()

        async def view(request):
            view_started.set()
            await asyncio.sleep(10)

        class Request(RSGIRequest):
            urlconf = (path("", view),)

        class Handler(RSGIHandler):
            request_class = Request

        task = asyncio.create_task(Handler().__rsgi__(FakeScope(), FakeProtocol()))
        await view_started.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(senders, [Handler])

    async def test_request_finished_sent_once_when_error_response_fails(self):
        senders = self.track_request_finished()

        class Request(RSGIRequest):
            def __init__(self, scope, body_file):
                raise RequestDataTooBig

        class Handler(RSGIHandler):
            request_class = Request

        class ClosedProtocol(FakeProtocol):
            def response_bytes(self, status, headers, body):
                raise ConnectionResetError

        with self.assertRaises(ConnectionResetError):
            await Handler().__rsgi__(FakeScope(), ClosedProtocol())
        self.assertEqual(len(senders), 1)


class RSGIRequestTests(SimpleTestCase):
    def test_client_and_server_addresses(self):
        cases = [
            ("127.0.0.1:8000", "127.0.0.1", 8000, "8000"),
            ("127.0.0.1", "127.0.0.1", None, "0"),
            ("[::1]:8000", "::1", 8000, "8000"),
            ("::1", "::1", None, "0"),
        ]
        for address, host, remote_port, server_port in cases:
            with self.subTest(address=address):
                scope = FakeScope(client=address, server=address)
                meta = RSGIRequest(scope, BytesIO()).META
                self.assertEqual(meta["REMOTE_ADDR"], host)
                self.assertEqual(meta.get("REMOTE_PORT"), remote_port)
                self.assertEqual(meta["SERVER_NAME"], host)
                self.assertEqual(meta["SERVER_PORT"], server_port)

    def test_host_falls_back_to_the_http2_authority(self):
        cases = [
            ({}, "example.com:8443"),
            ({"host": "other.example"}, "other.example"),
        ]
        for headers, host in cases:
            with self.subTest(headers=headers):
                scope = FakeScope(headers=headers, authority="example.com:8443")
                meta = RSGIRequest(scope, BytesIO()).META
                self.assertEqual(meta.get("HTTP_HOST"), host)
