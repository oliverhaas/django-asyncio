import unittest
from unittest import mock

from django.db import DatabaseError, connection
from django.db.backends.signals import connection_created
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
