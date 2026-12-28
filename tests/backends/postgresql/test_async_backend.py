import asyncio
import copy
import gc
import unittest
from importlib.util import find_spec
from unittest import mock

from django.db import DatabaseError, aclose_old_connections, connection, connections
from django.db.backends.signals import connection_created
from django.db.utils import request_async_connections
from django.test import SimpleTestCase

try:
    from django.db.backends.postgresql.psycopg_any import (
        IsolationLevel,
        errors,
        is_psycopg3,
    )
except ImportError:
    is_psycopg3 = False


def async_connection_copy(**options):
    new_connection = connection.copy()
    new_connection.settings_dict["OPTIONS"] = {
        **new_connection.settings_dict["OPTIONS"],
        "pool": False,
        **options,
    }
    return new_connection


@unittest.skipUnless(connection.vendor == "postgresql", "PostgreSQL tests")
@unittest.skipUnless(is_psycopg3, "Async connections require psycopg >= 3.")
class AsyncConnectionTests(SimpleTestCase):
    databases = {"default"}

    async def test_features_after_async_connect(self):
        new_connection = async_connection_copy()
        try:
            await new_connection.aensure_connection()
            server_version = new_connection.async_connection.info.server_version
            self.assertIs(
                new_connection.features.is_postgresql_17, server_version >= 170000
            )
        finally:
            await new_connection.aclose()

    async def test_assume_role_on_async_connect(self):
        role = "django_nonexistent_role"
        new_connection = async_connection_copy(assume_role=role)
        try:
            with self.assertRaisesMessage(
                errors.InvalidParameterValue, f'role "{role}" does not exist'
            ):
                await new_connection.aconnect()
        finally:
            await new_connection.aclose()

    async def test_server_side_binding_with_debug_cursor(self):
        new_connection = async_connection_copy(server_side_binding=True)
        new_connection.force_debug_cursor = True
        try:
            async with await new_connection.acursor() as cursor:
                await cursor.execute("SELECT %s", [42])
                row = await cursor.fetchone()
        finally:
            await new_connection.aclose()
        self.assertEqual(row, (42,))
        self.assertEqual(new_connection.queries[-1]["sql"], "SELECT 42")

    async def test_failed_init_does_not_publish_connection(self):
        new_connection = async_connection_copy(assume_role="django_nonexistent_role")
        try:
            with self.assertRaises(DatabaseError):
                await new_connection.aensure_connection()
            with self.assertRaises(DatabaseError):
                await new_connection.aensure_connection()
        finally:
            await new_connection.aclose()

    async def test_failed_isolation_level_closes_connection(self):
        opened = []

        async def set_isolation_level(self, value):
            opened.append(self)
            raise errors.OperationalError("isolation level")

        new_connection = async_connection_copy(
            isolation_level=IsolationLevel.SERIALIZABLE
        )
        with (
            mock.patch.object(
                new_connection.Database.AsyncConnection,
                "set_isolation_level",
                set_isolation_level,
            ),
            self.assertRaises(DatabaseError),
        ):
            await new_connection.aensure_connection()
        self.assertIs(opened[0].closed, True)

    async def test_connection_created_async_receiver(self):
        created = []

        async def receiver(sender, connection, **kwargs):
            created.append(connection)

        connection_created.connect(receiver, run_sync=False)
        self.addCleanup(connection_created.disconnect, receiver)
        new_connection = async_connection_copy()
        try:
            await new_connection.aensure_connection()
        finally:
            await new_connection.aclose()
        self.assertEqual(created, [new_connection])

    async def test_copy_with_debug_cursor(self):
        new_connection = async_connection_copy()
        new_connection.force_debug_cursor = True
        copy_sql = "COPY async_copy (x) FROM STDIN"
        try:
            async with await new_connection.acursor() as cursor:
                await cursor.execute("CREATE TEMPORARY TABLE async_copy (x int)")
                async with cursor.copy(copy_sql) as copy:
                    await copy.write_row((1,))
                    await copy.write_row((2,))
                await cursor.execute("SELECT x FROM async_copy ORDER BY x")
                rows = await cursor.fetchall()
        finally:
            await new_connection.aclose()
        self.assertEqual(rows, [(1,), (2,)])
        self.assertIn(copy_sql, [query["sql"] for query in new_connection.queries])


@unittest.skipUnless(connection.vendor == "postgresql", "PostgreSQL tests")
@unittest.skipUnless(is_psycopg3, "Async connections require psycopg >= 3.")
class AsyncConnectionReleaseTests(SimpleTestCase):
    """The connection is closed when the last task that uses it ends."""

    databases = {"default"}

    async def test_closed_when_task_ends(self):
        async def open_connection():
            wrapper = connections["default"]
            await wrapper.aensure_connection()
            return wrapper, wrapper.async_connection

        wrapper, async_connection = await asyncio.create_task(open_connection())
        await asyncio.sleep(0)
        self.assertIsNone(wrapper.async_connection)
        self.assertIs(async_connection.closed, True)

    def test_closed_when_main_task_ends(self):
        async def main():
            await new_connection.aensure_connection()
            return new_connection.async_connection

        new_connection = async_connection_copy()
        self.assertIs(asyncio.run(main()).closed, True)

    @unittest.skipUnless(find_spec("psycopg_pool"), "Requires psycopg_pool.")
    def test_returned_to_pool_when_task_ends(self):
        async def query():
            async with await connections["pooled"].acursor() as cursor:
                await cursor.execute("SELECT 1")
                return await cursor.fetchone()

        async def main():
            try:
                return [await asyncio.create_task(query()) for _ in range(3)]
            finally:
                await connections["pooled"].aclose_pool()

        settings_dict = copy.deepcopy(connection.settings_dict)
        settings_dict["OPTIONS"]["pool"] = {
            "min_size": 0,
            "max_size": 1,
            "timeout": 5,
        }
        with mock.patch.dict(connections.settings, pooled=settings_dict):
            self.assertEqual(asyncio.run(main()), [(1,)] * 3)

    async def test_open_until_last_task_ends(self):
        async def first():
            await new_connection.aensure_connection()
            opened.set()

        async def second():
            await opened.wait()
            await new_connection.aensure_connection()
            await leave.wait()

        new_connection = async_connection_copy()
        opened, leave = asyncio.Event(), asyncio.Event()
        tasks = [asyncio.create_task(first()), asyncio.create_task(second())]
        await tasks[0]
        await opened.wait()
        await asyncio.sleep(0.01)
        self.assertIs(new_connection.async_connection.closed, False)
        leave.set()
        await tasks[1]
        await asyncio.sleep(0)
        self.assertIsNone(new_connection.async_connection)

    async def test_open_until_task_that_created_wrapper_ends(self):
        async def open_connection():
            await connection.aensure_connection()
            return connection.async_connection

        self.assertEqual(connection.vendor, "postgresql")
        try:
            async_connection = await asyncio.create_task(open_connection())
            await asyncio.sleep(0)
            self.assertIs(connection.async_connection, async_connection)
            self.assertIs(async_connection.closed, False)
        finally:
            await connection.aclose()

    async def test_open_transaction_survives_task(self):
        async def begin():
            await new_connection.aset_autocommit(False)
            new_connection.in_atomic_block = True

        new_connection = async_connection_copy()
        await asyncio.create_task(begin())
        await asyncio.sleep(0)
        self.assertIsNotNone(new_connection.async_connection)
        new_connection.in_atomic_block = False
        await new_connection.aclose()

    async def test_server_side_cursor_read_in_separate_tasks(self):
        async def open_cursor():
            cursor = await new_connection.achunked_cursor()
            await cursor.execute("SELECT generate_series(1, 3)")
            return cursor

        new_connection = async_connection_copy()
        cursor = await asyncio.create_task(open_cursor())
        rows = [await asyncio.create_task(cursor.fetchmany(1)) for _ in range(3)]
        self.assertEqual(rows, [[(1,)], [(2,)], [(3,)]])
        await cursor.close()
        self.assertIsNotNone(new_connection.async_connection)
        del cursor
        gc.collect()
        await asyncio.sleep(0)
        self.assertIsNone(new_connection.async_connection)

    async def test_request_end_keeps_connection_of_running_task(self):
        async def query():
            async with await new_connection.acursor() as cursor:
                started.set()
                await cursor.execute("SELECT 1 FROM pg_sleep(0.05)")
                return await cursor.fetchone()

        new_connection = async_connection_copy()
        started = asyncio.Event()
        token = request_async_connections.set([])
        try:
            await new_connection.aensure_connection()
            task = asyncio.create_task(query())
            await started.wait()
            await aclose_old_connections()
        finally:
            request_async_connections.reset(token)
        self.assertEqual(await task, (1,))
        await asyncio.sleep(0)
        self.assertIsNone(new_connection.async_connection)

    async def test_request_end_without_asyncio_task(self):
        """Granian enters a placeholder task, which never ends."""

        class Placeholder(asyncio.Task):
            def __init__(self):
                pass

            def done(self):
                return False

        async def open_connection():
            await new_connection.aensure_connection()
            with mock.patch("asyncio.current_task", return_value=current_task):
                await new_connection.aensure_connection()

        for current_task in (Placeholder(), None):
            with self.subTest(placeholder=current_task is not None):
                new_connection = async_connection_copy()
                await asyncio.create_task(open_connection())
                await asyncio.sleep(0)
                self.assertIsNotNone(new_connection.async_connection)
                with mock.patch("asyncio.current_task", return_value=current_task):
                    await new_connection.aclose_after_request()
                self.assertIsNone(new_connection.async_connection)
