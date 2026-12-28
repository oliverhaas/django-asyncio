from asgiref.sync import SyncToAsync, sync_to_async

from django.core import signals
from django.db.utils import (
    DEFAULT_DB_ALIAS,
    DJANGO_VERSION_PICKLE_KEY,
    ConnectionHandler,
    ConnectionRouter,
    DatabaseError,
    DataError,
    Error,
    IntegrityError,
    InterfaceError,
    InternalError,
    NotSupportedError,
    OperationalError,
    ProgrammingError,
    request_async_connections,
)
from django.utils.connection import ConnectionProxy

__all__ = [
    "aclose_old_connections",
    "close_old_connections",
    "connection",
    "connections",
    "reset_queries",
    "router",
    "DatabaseError",
    "IntegrityError",
    "InternalError",
    "ProgrammingError",
    "DataError",
    "NotSupportedError",
    "Error",
    "InterfaceError",
    "OperationalError",
    "DEFAULT_DB_ALIAS",
    "DJANGO_VERSION_PICKLE_KEY",
]

connections = ConnectionHandler()

router = ConnectionRouter()

# For backwards compatibility. Prefer connections['default'] instead.
connection = ConnectionProxy(connections, DEFAULT_DB_ALIAS)


# Reset saved queries when a Django request is started. The clear is a pure
# in-memory operation, so the async sibling does the same work directly on the
# event loop (no sync_to_async hop). reset_queries is sync-only and
# areset_queries async-only so each dispatch context runs exactly one of them.
def reset_queries(**kwargs):
    for conn in connections.all(initialized_only=True):
        conn.queries_log.clear()


async def areset_queries(**kwargs):
    for conn in connections.all(initialized_only=True):
        conn.queries_log.clear()


signals.request_started.connect(reset_queries, run_async=False)
signals.request_started.connect(areset_queries, run_sync=False)


# aclose_old_connections() goes to the worker thread only when sync code of
# the request ran on it.
def close_old_connections(**kwargs):
    for conn in connections.all(initialized_only=True):
        conn.close_if_unusable_or_obsolete()


async def aclose_old_connections(**kwargs):
    opened = request_async_connections.get() or ()
    for conn in connections.all(initialized_only=True):
        if conn not in opened:
            await conn.aclose_if_unusable_or_obsolete()
    # A task of the request has its own connection wrapper, and no later
    # request reaches a wrapper of this request, so close them all.
    for conn in opened:
        await conn.aclose_after_request()
    context = SyncToAsync.thread_sensitive_context.get(None)
    if context is not None and context in SyncToAsync.context_to_thread_executor:
        await sync_to_async(close_old_connections, thread_sensitive=True)()


signals.request_started.connect(close_old_connections, run_async=False)
signals.request_started.connect(aclose_old_connections, run_sync=False)
signals.request_finished.connect(close_old_connections, run_async=False)
signals.request_finished.connect(aclose_old_connections, run_sync=False)
