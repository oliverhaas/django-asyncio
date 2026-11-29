"""RSGI handler for Django.

RSGI is Granian's native HTTP protocol, a simpler alternative to ASGI that
collapses several per-request awaits into single calls:

- One ``proto.response_bytes(...)`` sends the response (no chunked send loop).
- No separate ``receive`` / ``send`` callables; just a single protocol object.

The request body is streamed (``async for chunk in proto``) into a spooled
temporary file, as under ASGI, so DATA_UPLOAD_MAX_MEMORY_SIZE applies and
large uploads roll over to disk instead of filling memory.

The trade-off: this handler only works under Granian (or any server that
implements the RSGI protocol). It cannot replace the ASGI handler for
deployments that need ASGI-server agility.

The view layer is unchanged. Middleware, the ORM, and signals behave exactly
as under ASGI; the only difference is the protocol adapter between the
network and ``BaseHandler.get_response_async``.
"""

import logging
import sys
import tempfile
import traceback
from collections import defaultdict
from contextlib import aclosing, closing
from functools import cached_property

from asgiref.sync import ThreadSensitiveContext

from django.conf import settings
from django.core import signals
from django.core.exceptions import RequestDataTooBig
from django.core.handlers import base
from django.db.utils import request_async_connections
from django.http import (
    FileResponse,
    HttpRequest,
    HttpResponse,
    HttpResponseBadRequest,
    HttpResponseServerError,
    QueryDict,
    parse_cookie,
)
from django.urls import set_script_prefix

logger = logging.getLogger("django.request")


def _script_prefix(scope):
    if settings.FORCE_SCRIPT_NAME:
        return settings.FORCE_SCRIPT_NAME
    # RSGI scopes don't carry a root_path; mirror ASGI's empty default.
    return ""


def _split_address(address):
    """
    Split an RSGI address ("host:port", "[v6]:port", "host" or a bare IPv6
    address) into an unbracketed host and the port, or None if it has none.
    """
    host, sep, port = address.rpartition(":")
    if not sep or not port.isdecimal() or (":" in host and not host.startswith("[")):
        host, port = address, None
    return host.removeprefix("[").removesuffix("]"), port


class RSGIRequest(HttpRequest):
    """HttpRequest built from a granian RSGI scope and a body file."""

    def __init__(self, scope, body_file):
        self.scope = scope
        self._post_parse_error = False
        self._read_started = False
        self.resolver_match = None
        self.path = scope.path
        self.script_name = _script_prefix(scope)
        if self.script_name:
            script_name = self.script_name.rstrip("/")
            if self.path.startswith(script_name + "/") or self.path == script_name:
                self.path_info = self.path[len(script_name) :]
            else:
                self.path_info = self.path
        else:
            self.path_info = self.path
        self.method = scope.method.upper()
        query_string = scope.query_string or ""
        self.META = {
            "REQUEST_METHOD": self.method,
            "QUERY_STRING": query_string,
            "SCRIPT_NAME": self.script_name,
            "PATH_INFO": self.path_info,
            "wsgi.multithread": True,
            "wsgi.multiprocess": True,
        }
        # RSGI exposes client/server as "host:port" strings (or None).
        client = getattr(scope, "client", None)
        if client:
            host, port = _split_address(client)
            self.META["REMOTE_ADDR"] = host
            self.META["REMOTE_HOST"] = host
            if port is not None:
                self.META["REMOTE_PORT"] = int(port)
        server = getattr(scope, "server", None)
        if server:
            host, port = _split_address(server)
            self.META["SERVER_NAME"] = host
            self.META["SERVER_PORT"] = port or "0"
        else:
            self.META["SERVER_NAME"] = "unknown"
            self.META["SERVER_PORT"] = "0"
        # Headers. RSGIHeaders.items() yields (str, str). Mirror ASGI's
        # underscore-spoof guard and Cookie joining.
        _headers = defaultdict(list)
        for name, value in scope.headers.items():
            name = name.lower()
            if "_" in name:
                continue
            if name == "content-length":
                corrected_name = "CONTENT_LENGTH"
            elif name == "content-type":
                corrected_name = "CONTENT_TYPE"
            else:
                corrected_name = "HTTP_%s" % name.upper().replace("-", "_")
            if corrected_name == "HTTP_COOKIE":
                value = value.rstrip("; ")
            _headers[corrected_name].append(value)
        if cookie_header := _headers.pop("HTTP_COOKIE", None):
            self.META["HTTP_COOKIE"] = "; ".join(cookie_header)
        self.META.update({name: ",".join(value) for name, value in _headers.items()})
        # HTTP/2 sends the host as the :authority pseudo-header, not as Host.
        if "HTTP_HOST" not in self.META and (
            authority := getattr(scope, "authority", None)
        ):
            self.META["HTTP_HOST"] = authority
        self._set_content_type_params(self.META)
        # Leave _body unset so HttpRequest.body enforces
        # DATA_UPLOAD_MAX_MEMORY_SIZE and read()/body stay mutually exclusive.
        self._stream = body_file
        self.resolver_match = None

    @cached_property
    def GET(self):
        return QueryDict(self.META["QUERY_STRING"])

    def _get_scheme(self):
        return getattr(self.scope, "scheme", None) or super()._get_scheme()

    def _get_post(self):
        if not hasattr(self, "_post"):
            self._load_post_and_files()
        return self._post

    def _set_post(self, post):
        self._post = post

    def _get_files(self):
        if not hasattr(self, "_files"):
            self._load_post_and_files()
        return self._files

    POST = property(_get_post, _set_post)
    FILES = property(_get_files)

    @cached_property
    def COOKIES(self):
        return parse_cookie(self.META.get("HTTP_COOKIE", ""))

    def close(self):
        super().close()
        self._stream.close()


class RSGIHandler(base.BaseHandler):
    """Handler for RSGI (Granian-native) requests."""

    request_class = RSGIRequest
    # Stream-response chunk size (bytes per send_bytes call).
    chunk_size = 2**16

    def __init__(self):
        super().__init__()
        self.load_middleware(is_async=True)

    async def __rsgi__(self, scope, proto):
        if scope.proto != "http":
            raise ValueError(
                f"Django's RSGI handler only handles HTTP, not {scope.proto!r}."
            )
        token = request_async_connections.set([])
        try:
            if settings.ASGI_THREAD_SENSITIVE:
                async with ThreadSensitiveContext():
                    await self._handle(scope, proto)
            else:
                # Skipping the ThreadSensitiveContext is safe for stacks that
                # never call sync_to_async(thread_sensitive=True). Avoids one
                # context manager (with two awaits) per request.
                await self._handle(scope, proto)
        finally:
            request_async_connections.reset(token)

    async def _handle(self, scope, proto):
        body_file = await self._read_body(proto)
        with closing(body_file):
            set_script_prefix(_script_prefix(scope))
            await signals.request_started.asend(sender=self.__class__, scope=scope)
            response = None
            try:
                request, response = self._create_request(scope, body_file)
                if request is not None:
                    response = await self.get_response_async(request)
                    response._handler_class = self.__class__
                    if isinstance(response, FileResponse):
                        response.block_size = self.chunk_size
                await self._send(response, proto)
            finally:
                # Send request_finished exactly once: via response.aclose(),
                # or directly when no response exists (e.g. view cancelled).
                if response is None:
                    await signals.request_finished.asend(sender=self.__class__)
                else:
                    await response.aclose()

    async def _read_body(self, proto):
        """Stream the request body into a file that rolls over to disk."""
        body_file = tempfile.SpooledTemporaryFile(
            max_size=settings.FILE_UPLOAD_MAX_MEMORY_SIZE, mode="w+b"
        )
        try:
            # Unlike ASGI, write inline even after rollover to disk: no
            # sync_to_async hop on the request path.
            async for chunk in proto:
                body_file.write(chunk)
        except BaseException:
            body_file.close()
            raise
        body_file.seek(0)
        return body_file

    def _create_request(self, scope, body_file):
        try:
            return self.request_class(scope, body_file), None
        except UnicodeDecodeError:
            logger.warning(
                "Bad Request (UnicodeDecodeError)",
                exc_info=sys.exc_info(),
                extra={"status_code": 400},
            )
            return None, HttpResponseBadRequest()
        except RequestDataTooBig:
            return None, HttpResponse("413 Payload too large", status=413)

    def handle_uncaught_exception(self, request, resolver, exc_info):
        try:
            return super().handle_uncaught_exception(request, resolver, exc_info)
        except Exception:
            return HttpResponseServerError(
                traceback.format_exc() if settings.DEBUG else "Internal Server Error",
                content_type="text/plain",
            )

    async def _send(self, response, proto):
        """Encode and dispatch the response via RSGI."""
        headers = []
        for header, value in response.items():
            if isinstance(header, bytes):
                header = header.decode("ascii")
            if isinstance(value, bytes):
                value = value.decode("latin1")
            headers.append((header, value))
        for c in response.cookies.values():
            headers.append(("Set-Cookie", c.OutputString()))
        status = response.status_code
        if response.streaming:
            transport = proto.response_stream(status, headers)
            async with aclosing(aiter(response)) as parts:
                async for part in parts:
                    if isinstance(part, str):
                        await transport.send_str(part)
                    elif part:
                        # Chunk only if larger than chunk_size; small chunks
                        # pass through unchanged to keep boundary count low.
                        if len(part) <= self.chunk_size:
                            await transport.send_bytes(bytes(part))
                        else:
                            for offset in range(0, len(part), self.chunk_size):
                                await transport.send_bytes(
                                    bytes(part[offset : offset + self.chunk_size])
                                )
        else:
            content = response.content
            if isinstance(content, str):
                proto.response_str(status, headers, content)
            else:
                proto.response_bytes(status, headers, bytes(content))
