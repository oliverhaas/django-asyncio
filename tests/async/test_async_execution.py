"""Tests for the *native* async ORM execution path (Phase 2).

Django runs every ``async def test_*`` through async_to_sync, which makes
the QuerySet async methods take the thread-sensitive sync fallback (so
they observe the test's transaction). To exercise the genuine async path
instead, these tests run their async body with ``asyncio.run`` from a
plain *sync* test method: no async_to_sync wrapper is on the stack, so
``_use_native_async`` selects the native driver. TransactionTestCase is
required because the native async connection is a separate session that
only sees committed rows.

Gated on connection.vendor since the native path is postgresql-only for
now.
"""

import asyncio
import contextlib
import itertools
import json
import unittest
from unittest import mock

from asgiref import sync as asgiref_sync
from rsgi.tests import FakeProtocol, FakeScope

from django.contrib.contenttypes.models import ContentType
from django.core.handlers.asgi import ASGIHandler, ASGIRequest
from django.core.handlers.rsgi import RSGIHandler, RSGIRequest
from django.db import (
    DEFAULT_DB_ALIAS,
    IntegrityError,
    connection,
    connections,
    transaction,
)
from django.db.models.functions import Abs
from django.db.models.signals import post_save
from django.db.models.sql.compiler import SQLCompiler
from django.db.transaction import TransactionManagementError
from django.http import HttpResponse
from django.test import (
    AsyncRequestFactory,
    TransactionTestCase,
    override_settings,
    skipUnlessDBFeature,
)
from django.test.utils import ignore_warnings
from django.urls import path
from django.utils.deprecation import RemovedInDjango2029Warning

from .models import (
    CascadeBase,
    CascadeChild,
    DBDefaultOneToOnePK,
    DBDefaultPK,
    ManyToManyModel,
    NullableRef,
    OrderedChild,
    RelatedModel,
    RestrictedRef,
    SimpleModel,
    Tag,
)


@contextlib.contextmanager
def record_queries():
    queries = []

    def wrapper(execute, sql, params, many, context):
        queries.append(sql)
        return execute(sql, params, many, context)

    with connection.execute_wrapper(wrapper):
        yield queries


async def check_aon_commit(test):
    calls = []

    async def callback():
        calls.append(await SimpleModel.objects.acount())

    await transaction.aon_commit(callback)
    test.assertEqual(calls, [0])

    async with transaction.atomic():
        await SimpleModel.objects.acreate(field=1)
        await transaction.aon_commit(callback)
        await transaction.aon_commit(lambda: calls.append("sync"))
        test.assertEqual(calls, [0])
    test.assertEqual(calls, [0, 1, "sync"])

    with contextlib.suppress(ValueError):
        async with transaction.atomic():
            await transaction.aon_commit(callback)
            raise ValueError
    test.assertEqual(calls, [0, 1, "sync"])


class NativeAsyncTestMixin:
    def _run_native(self, coro_func):
        """Run an async body with no async_to_sync ancestor, counting any
        sync_to_async calls that fire during it. The native async connection
        is closed inside the same event loop it was opened in."""
        calls = []
        original = asgiref_sync.SyncToAsync.__call__

        async def tracking(self, *args, **kwargs):
            calls.append(True)
            return await original(self, *args, **kwargs)

        async def wrapper():
            try:
                return await coro_func()
            finally:
                await connection.aclose()

        asgiref_sync.SyncToAsync.__call__ = tracking
        try:
            result = asyncio.run(wrapper())
        finally:
            asgiref_sync.SyncToAsync.__call__ = original
        return result, len(calls)


@unittest.skipUnless(
    connection.vendor == "postgresql",
    "Native async execution path is currently postgresql-only.",
)
class NativeAsyncReadTests(NativeAsyncTestMixin, TransactionTestCase):
    available_apps = ["async"]

    def setUp(self):
        # Committed (TransactionTestCase) so the separate async session
        # sees it.
        SimpleModel.objects.create(field=1)
        SimpleModel.objects.create(field=2)
        SimpleModel.objects.create(field=3)

    def test_async_for_is_native(self):
        async def body():
            return [m.field async for m in SimpleModel.objects.order_by("field")]

        fields, s2a = self._run_native(body)
        self.assertEqual(fields, [1, 2, 3])
        self.assertEqual(s2a, 0)

    def test_aget_is_native(self):
        async def body():
            obj = await SimpleModel.objects.aget(field=2)
            return obj.field

        field, s2a = self._run_native(body)
        self.assertEqual(field, 2)
        self.assertEqual(s2a, 0)

    def test_aget_does_not_exist(self):
        async def body():
            try:
                await SimpleModel.objects.aget(field=999)
            except SimpleModel.DoesNotExist:
                return "missing"
            return "found"

        result, s2a = self._run_native(body)
        self.assertEqual(result, "missing")
        self.assertEqual(s2a, 0)

    def test_aget_multiple_returned(self):
        async def body():
            try:
                await SimpleModel.objects.aget(field__in=[1, 2])
            except SimpleModel.MultipleObjectsReturned:
                return "multiple"
            return "single"

        result, _ = self._run_native(body)
        self.assertEqual(result, "multiple")

    def test_afirst_alast_native(self):
        async def body():
            qs = SimpleModel.objects.order_by("field")
            first = await qs.afirst()
            last = await qs.alast()
            return first.field, last.field

        (first, last), s2a = self._run_native(body)
        self.assertEqual((first, last), (1, 3))
        self.assertEqual(s2a, 0)

    def test_aiterator_native(self):
        async def body():
            return [
                m.field async for m in SimpleModel.objects.order_by("field").aiterator()
            ]

        fields, s2a = self._run_native(body)
        self.assertEqual(fields, [1, 2, 3])
        self.assertEqual(s2a, 0)

    def test_acount_native(self):
        async def body():
            return await SimpleModel.objects.acount()

        count, s2a = self._run_native(body)
        self.assertEqual(count, 3)
        self.assertEqual(s2a, 0)

    def test_aexists_native(self):
        async def body():
            present = await SimpleModel.objects.filter(field=1).aexists()
            absent = await SimpleModel.objects.filter(field=999).aexists()
            return present, absent

        (present, absent), s2a = self._run_native(body)
        self.assertIs(present, True)
        self.assertIs(absent, False)
        self.assertEqual(s2a, 0)

    def test_aaggregate_native(self):
        from django.db.models import Sum

        async def body():
            return await SimpleModel.objects.aaggregate(total=Sum("field"))

        result, s2a = self._run_native(body)
        self.assertEqual(result, {"total": 6})
        self.assertEqual(s2a, 0)

    def test_aupdate_native(self):
        async def body():
            n = await SimpleModel.objects.filter(field__in=[1, 2]).aupdate(field=99)
            remaining = [
                f
                async for f in SimpleModel.objects.order_by("field").values_list(
                    "field", flat=True
                )
            ]
            return n, remaining

        (n, remaining), s2a = self._run_native(body)
        self.assertEqual(n, 2)
        self.assertEqual(remaining, [3, 99, 99])
        self.assertEqual(s2a, 0)

    def test_acontains_native(self):
        async def body():
            obj = await SimpleModel.objects.acreate(field=3)
            other = await SimpleModel.objects.acreate(field=4)
            qs = SimpleModel.objects.filter(field=3)
            return await qs.acontains(obj), await qs.acontains(other)

        (found, missing), s2a = self._run_native(body)
        self.assertIs(found, True)
        self.assertIs(missing, False)
        self.assertEqual(s2a, 0)

    def test_acreate_native(self):
        async def body():
            obj = await SimpleModel.objects.acreate(field=42)
            return obj.pk, obj.field

        (pk, field), s2a = self._run_native(body)
        self.assertIsNotNone(pk)
        self.assertEqual(field, 42)
        self.assertEqual(s2a, 0)
        # Visible to a fresh sync read (committed).
        self.assertTrue(SimpleModel.objects.filter(field=42).exists())

    def test_asave_insert_and_update_native(self):
        async def body():
            obj = SimpleModel(field=7)
            await obj.asave()
            inserted_pk = obj.pk
            obj.field = 8
            await obj.asave()
            partial = SimpleModel(field=100)
            await partial.asave()
            partial.field = 101
            await partial.asave(update_fields=["field"])
            return inserted_pk, obj.field, partial.field

        (inserted_pk, updated, partial), s2a = self._run_native(body)
        self.assertIsNotNone(inserted_pk)
        self.assertEqual(updated, 8)
        self.assertEqual(partial, 101)
        self.assertEqual(s2a, 0)
        self.assertEqual(SimpleModel.objects.get(pk=inserted_pk).field, 8)

    def test_asave_order_with_respect_to_native(self):
        async def body():
            parent = await SimpleModel.objects.acreate(field=1)
            first = OrderedChild(parent=parent)
            await first.asave()
            second = await OrderedChild.objects.acreate(parent=parent)
            return parent.pk, first.pk, second.pk

        (parent_pk, first_pk, second_pk), s2a = self._run_native(body)
        self.assertEqual(s2a, 0)
        parent = SimpleModel.objects.get(pk=parent_pk)
        self.assertEqual(list(parent.get_orderedchild_order()), [first_pk, second_pk])
        first = OrderedChild.objects.get(pk=first_pk)
        self.assertEqual(first.get_next_in_order().pk, second_pk)

    def test_abulk_create_order_with_respect_to_native(self):
        parent = SimpleModel.objects.create(field=1)
        existing = OrderedChild.objects.create(parent=parent)

        async def body():
            with contextlib.suppress(ValueError):
                async with transaction.atomic():
                    await OrderedChild.objects.abulk_create(
                        [OrderedChild(parent=parent)]
                    )
                    raise ValueError
            created = await OrderedChild.objects.abulk_create(
                [OrderedChild(parent=parent), OrderedChild(parent=parent)]
            )
            return [obj.pk for obj in created]

        created_pks, s2a = self._run_native(body)
        self.assertEqual(s2a, 0)
        self.assertEqual(
            list(
                OrderedChild.objects.filter(parent=parent)
                .order_by("_order")
                .values_list("pk", "_order")
            ),
            [(existing.pk, 0), (created_pks[0], 1), (created_pks[1], 2)],
        )

    def test_asave_pk_db_default_skips_python_default_native(self):
        DBDefaultPK.objects.create(code="kr")
        DBDefaultPK.objects.create(code="tr")

        async def body():
            related = DBDefaultPK()
            obj = DBDefaultOneToOnePK(code_id=related.pk)
            await related.asave()
            await obj.asave()
            return obj.code_id

        code, s2a = self._run_native(body)
        self.assertNotEqual(code, "tr")
        self.assertEqual(s2a, 0)

    def test_arefresh_from_db_native(self):
        async def body():
            obj = await SimpleModel.objects.acreate(field=5)
            await SimpleModel.objects.filter(pk=obj.pk).aupdate(field=6)
            await obj.arefresh_from_db()
            return obj.field

        field, s2a = self._run_native(body)
        self.assertEqual(field, 6)
        self.assertEqual(s2a, 0)

    def test_arefresh_from_db_fields_native(self):
        async def body():
            obj = await SimpleModel.objects.acreate(field=5)
            await SimpleModel.objects.filter(pk=obj.pk).aupdate(field=6)
            await obj.arefresh_from_db(fields=["field"])
            return obj.field

        field, s2a = self._run_native(body)
        self.assertEqual(field, 6)
        self.assertEqual(s2a, 0)

    def test_model_adelete_native(self):
        async def body():
            obj = await SimpleModel.objects.acreate(field=11)
            pk = obj.pk
            result = await obj.adelete()
            still_there = await SimpleModel.objects.filter(pk=pk).aexists()
            return result, still_there

        (result, still_there), s2a = self._run_native(body)
        self.assertEqual(result, (1, {"async.SimpleModel": 1}))
        self.assertIs(still_there, False)
        self.assertEqual(s2a, 0)

    def test_queryset_adelete_native(self):
        async def body():
            await SimpleModel.objects.acreate(field=20)
            await SimpleModel.objects.acreate(field=21)
            n, per_model = await SimpleModel.objects.filter(
                field__in=[20, 21]
            ).adelete()
            remaining = await SimpleModel.objects.acount()
            return n, per_model, remaining

        (n, per_model, remaining), s2a = self._run_native(body)
        self.assertEqual(n, 2)
        self.assertEqual(per_model, {"async.SimpleModel": 2})
        # setUp created 3 rows; 2 of the new ones removed leaves the
        # original 3.
        self.assertEqual(remaining, 3)
        self.assertEqual(s2a, 0)

    def test_adelete_cascade_native(self):
        async def body():
            s = await SimpleModel.objects.acreate(field=50)
            await RelatedModel.objects.acreate(simple=s)
            await RelatedModel.objects.acreate(simple=s)
            before = await RelatedModel.objects.acount()
            n, per_model = await s.adelete()
            after = await RelatedModel.objects.acount()
            return before, n, per_model, after

        (before, n, per_model, after), s2a = self._run_native(body)
        self.assertEqual(before, 2)
        # 1 SimpleModel + 2 cascaded RelatedModel.
        self.assertEqual(n, 3)
        self.assertEqual(per_model.get("async.RelatedModel"), 2)
        self.assertEqual(after, 0)
        self.assertEqual(s2a, 0)

    def test_abulk_create_native(self):
        async def body():
            created = await SimpleModel.objects.abulk_create(
                [SimpleModel(field=v) for v in (100, 200, 300)]
            )
            pks_set = all(obj.pk is not None for obj in created)
            total = await SimpleModel.objects.filter(field__gte=100).acount()
            return len(created), pks_set, total

        (n, pks_set, total), s2a = self._run_native(body)
        self.assertEqual(n, 3)
        self.assertIs(pks_set, True)
        self.assertEqual(total, 3)
        self.assertEqual(s2a, 0)

    def test_abulk_update_native(self):
        async def body():
            objs = await SimpleModel.objects.abulk_create(
                [SimpleModel(field=v) for v in (100, 200, 300)]
            )
            for obj in objs:
                obj.field += 1
            rows = await SimpleModel.objects.abulk_update(objs, ["field"])
            values = sorted(
                [
                    v
                    async for v in SimpleModel.objects.filter(
                        field__gte=100
                    ).values_list("field", flat=True)
                ]
            )
            return rows, values

        (rows, values), s2a = self._run_native(body)
        self.assertEqual(rows, 3)
        self.assertEqual(values, [101, 201, 301])
        self.assertEqual(s2a, 0)

    def test_aget_or_create_native(self):
        async def body():
            obj1, created1 = await SimpleModel.objects.aget_or_create(
                field=777,
                defaults={"created": __import__("datetime").datetime(2022, 1, 1)},
            )
            obj2, created2 = await SimpleModel.objects.aget_or_create(field=777)
            return created1, created2, obj1.pk == obj2.pk

        (created1, created2, same), s2a = self._run_native(body)
        self.assertIs(created1, True)
        self.assertIs(created2, False)
        self.assertIs(same, True)
        self.assertEqual(s2a, 0)

    def test_aupdate_or_create_native(self):
        async def body():
            obj, created = await SimpleModel.objects.aupdate_or_create(
                field=888, defaults={"field": 888}
            )
            obj2, created2 = await SimpleModel.objects.aupdate_or_create(
                field=888, defaults={"field": 889}
            )
            final = await SimpleModel.objects.filter(pk=obj.pk).aget()
            return created, created2, final.field

        (created, created2, field), s2a = self._run_native(body)
        self.assertIs(created, True)
        self.assertIs(created2, False)
        self.assertEqual(field, 889)
        self.assertEqual(s2a, 0)

    def test_ain_bulk_native(self):
        async def body():
            a = await SimpleModel.objects.acreate(field=1001)
            b = await SimpleModel.objects.acreate(field=1002)
            mapping = await SimpleModel.objects.ain_bulk([a.pk, b.pk])
            return sorted(mapping.keys()) == sorted([a.pk, b.pk])

        ok, s2a = self._run_native(body)
        self.assertIs(ok, True)
        self.assertEqual(s2a, 0)

    def test_aearliest_alatest_native(self):
        async def body():
            earliest = await SimpleModel.objects.aearliest("field")
            latest = await SimpleModel.objects.alatest("field")
            return earliest.field, latest.field

        (earliest, latest), s2a = self._run_native(body)
        self.assertEqual(earliest, 1)
        self.assertEqual(latest, 3)
        self.assertEqual(s2a, 0)

    def test_values_and_values_list_native(self):
        async def body():
            qs = SimpleModel.objects.order_by("field")
            dicts = [d async for d in qs.values("field")]
            tuples = [t async for t in qs.values_list("field")]
            flat = [v async for v in qs.values_list("field", flat=True)]
            return dicts, tuples, flat

        (dicts, tuples, flat), s2a = self._run_native(body)
        self.assertEqual(dicts, [{"field": 1}, {"field": 2}, {"field": 3}])
        self.assertEqual(tuples, [(1,), (2,), (3,)])
        self.assertEqual(flat, [1, 2, 3])
        self.assertEqual(s2a, 0)

    @ignore_warnings(category=RemovedInDjango2029Warning)
    def test_values_with_extra_select_native(self):
        async def body():
            qs = SimpleModel.objects.filter(field=1).extra(select={"more": "field + 1"})
            named = [row async for row in qs.values_list(named=True)]
            return named[0]._asdict(), await qs.values().aget()

        (named, values), s2a = self._run_native(body)
        for row in (named, values):
            with self.subTest(row=row):
                self.assertEqual(list(row), ["more", "id", "field", "created"])
                self.assertEqual((row["more"], row["field"]), (2, 1))
        self.assertEqual(s2a, 0)

    def test_aexplain_native(self):
        async def body():
            qs = SimpleModel.objects.filter(field=1)
            return await qs.aexplain(), await qs.aexplain(format="json")

        (text, json_plan), s2a = self._run_native(body)
        self.assertIn("async_simplemodel", text)
        self.assertIn("Plan", json.loads(json_plan)[0])
        self.assertEqual(s2a, 0)

    def test_raw_iteration_native(self):
        async def body():
            async with transaction.atomic():
                simple = await SimpleModel.objects.acreate(field=4)
                await RelatedModel.objects.acreate(simple=simple)
                raw = SimpleModel.objects.raw(
                    "SELECT id, field FROM async_simplemodel WHERE field > %s "
                    "ORDER BY field",
                    [2],
                ).prefetch_related("relatedmodel_set")
                return [
                    (obj.field, len(obj.relatedmodel_set.all())) async for obj in raw
                ]

        rows, s2a = self._run_native(body)
        self.assertEqual(rows, [(3, 0), (4, 1)])
        self.assertEqual(s2a, 0)


@unittest.skipUnless(
    connection.vendor == "postgresql",
    "Native async related managers are currently postgresql-only.",
)
class NativeAsyncRelatedManagerTests(NativeAsyncTestMixin, TransactionTestCase):
    available_apps = ["async"]

    def test_reverse_fk_aadd_aremove_aclear_native(self):
        async def body():
            s = await SimpleModel.objects.acreate(field=1)
            r1 = await RelatedModel.objects.acreate()
            r2 = await RelatedModel.objects.acreate()
            await s.relatedmodel_set.aadd(r1, r2)
            after_add = await s.relatedmodel_set.acount()
            await s.relatedmodel_set.aremove(r1)
            after_remove = await s.relatedmodel_set.acount()
            await s.relatedmodel_set.aclear()
            after_clear = await s.relatedmodel_set.acount()
            return after_add, after_remove, after_clear

        (after_add, after_remove, after_clear), s2a = self._run_native(body)
        self.assertEqual((after_add, after_remove, after_clear), (2, 1, 0))
        self.assertEqual(s2a, 0)

    def test_reverse_fk_acreate_aset_native(self):
        async def body():
            s = await SimpleModel.objects.acreate(field=1)
            r = await s.relatedmodel_set.acreate()
            linked = await s.relatedmodel_set.acount()
            r2 = await RelatedModel.objects.acreate()
            await s.relatedmodel_set.aset([r2])
            after_set = [
                pk async for pk in s.relatedmodel_set.values_list("pk", flat=True)
            ]
            return r.pk is not None, linked, after_set == [r2.pk]

        (created, linked, set_ok), s2a = self._run_native(body)
        self.assertIs(created, True)
        self.assertEqual(linked, 1)
        self.assertIs(set_ok, True)
        self.assertEqual(s2a, 0)

    def test_m2m_aadd_aset_aremove_aclear_native(self):
        async def body():
            m = await ManyToManyModel.objects.acreate()
            s1 = await SimpleModel.objects.acreate(field=1)
            s2 = await SimpleModel.objects.acreate(field=2)
            s3 = await SimpleModel.objects.acreate(field=3)
            await m.simples.aadd(s1, s2)
            after_add = await m.simples.acount()
            await m.simples.aset([s2, s3])
            after_set = sorted(
                [f async for f in m.simples.values_list("field", flat=True)]
            )
            await m.simples.aremove(s2)
            after_remove = await m.simples.acount()
            await m.simples.aclear()
            after_clear = await m.simples.acount()
            return after_add, after_set, after_remove, after_clear

        (after_add, after_set, after_remove, after_clear), s2a = self._run_native(body)
        self.assertEqual(after_add, 2)
        self.assertEqual(after_set, [2, 3])
        self.assertEqual(after_remove, 1)
        self.assertEqual(after_clear, 0)
        self.assertEqual(s2a, 0)

    def test_reverse_fk_aset_accepts_a_queryset(self):
        async def body():
            s = await SimpleModel.objects.acreate(field=1)
            await RelatedModel.objects.acreate()
            await s.relatedmodel_set.aset(RelatedModel.objects.all())
            return await s.relatedmodel_set.acount()

        count, s2a = self._run_native(body)
        self.assertEqual(count, 1)
        self.assertEqual(s2a, 0)

    def test_m2m_aset_accepts_a_queryset(self):
        async def body():
            m = await ManyToManyModel.objects.acreate()
            await SimpleModel.objects.acreate(field=1)
            await SimpleModel.objects.acreate(field=2)
            await m.simples.aset(SimpleModel.objects.filter(field=2))
            return [f async for f in m.simples.values_list("field", flat=True)]

        fields, s2a = self._run_native(body)
        self.assertEqual(fields, [2])
        self.assertEqual(s2a, 0)

    def test_m2m_acreate_native(self):
        async def body():
            m = await ManyToManyModel.objects.acreate()
            s = await m.simples.acreate(field=42)
            count = await m.simples.acount()
            return s.field, count

        (field, count), s2a = self._run_native(body)
        self.assertEqual(field, 42)
        self.assertEqual(count, 1)
        self.assertEqual(s2a, 0)


@unittest.skipUnless(
    connection.vendor == "postgresql",
    "Native async related managers are currently postgresql-only.",
)
class NativeAsyncGenericRelationTests(NativeAsyncTestMixin, TransactionTestCase):
    available_apps = ["django.contrib.contenttypes", "async"]

    def test_generic_relation_manager_writes_native(self):
        simple = SimpleModel.objects.create(field=1)
        child = CascadeChild.objects.create(simple=simple)
        other = CascadeChild.objects.create(simple=simple)
        ContentType.objects.get_for_model(CascadeChild)

        async def pks(manager):
            return sorted([pk async for pk in manager.values_list("pk", flat=True)])

        async def body():
            steps = []
            tag = await child.tags.acreate()
            steps.append(await child.tags.aget_or_create(pk=tag.pk))
            steps.append(await child.tags.aupdate_or_create(pk=tag.pk))
            moved = await other.tags.acreate()
            saved = await other.tags.acreate()
            await child.tags.aadd(moved)
            await child.tags.aadd(saved, bulk=False)
            steps.append(await pks(child.tags))
            await child.tags.aremove(moved)
            steps.append(await pks(Tag.objects))
            await child.tags.aset([tag])
            steps.append(await pks(child.tags))
            await child.tags.aset([tag], bulk=False, clear=True)
            steps.append(await pks(child.tags))
            await child.tags.aclear(bulk=False)
            steps.append(await pks(Tag.objects))
            return tag, moved, saved, steps

        (tag, moved, saved, steps), s2a = self._run_native(body)
        self.assertEqual(
            steps,
            [
                (tag, False),
                (tag, False),
                sorted([tag.pk, moved.pk, saved.pk]),
                sorted([tag.pk, saved.pk]),
                [tag.pk],
                [tag.pk],
                [],
            ],
        )
        self.assertEqual(s2a, 0)


@unittest.skipUnless(
    connection.vendor == "postgresql",
    "Native async atomic is currently postgresql-only.",
)
class NativeAsyncAtomicTests(NativeAsyncTestMixin, TransactionTestCase):
    available_apps = ["async"]

    def test_atomic_commit_native(self):
        from django.db import transaction

        async def body():
            async with transaction.atomic():
                await SimpleModel.objects.acreate(field=1)
                await SimpleModel.objects.acreate(field=2)
            return await SimpleModel.objects.acount()

        count, s2a = self._run_native(body)
        self.assertEqual(count, 2)
        self.assertEqual(s2a, 0)

    def test_atomic_rollback_native(self):
        from django.db import transaction

        async def body():
            try:
                async with transaction.atomic():
                    await SimpleModel.objects.acreate(field=1)
                    raise ValueError("boom")
            except ValueError:
                pass
            return await SimpleModel.objects.acount()

        count, s2a = self._run_native(body)
        self.assertEqual(count, 0)
        self.assertEqual(s2a, 0)

    def test_atomic_decorates_coroutine_functions(self):
        @transaction.atomic
        async def create_and_fail():
            await SimpleModel.objects.acreate(field=1)
            raise ValueError("boom")

        @transaction.atomic(savepoint=False)
        async def create():
            await SimpleModel.objects.acreate(field=2)

        async def body():
            with contextlib.suppress(ValueError):
                await create_and_fail()
            await create()
            return [
                f async for f in SimpleModel.objects.values_list("field", flat=True)
            ]

        fields, s2a = self._run_native(body)
        self.assertEqual(fields, [2])
        self.assertEqual(s2a, 0)

    def test_atomic_decorator_runs_a_fallback_call_inside_a_native_call(self):
        @transaction.atomic
        async def create(field, during=None):
            await SimpleModel.objects.acreate(field=field)
            if during is not None:
                await during()

        def fallback_create():
            try:
                asgiref_sync.async_to_sync(create)(2)
            finally:
                connection.close()

        async def body():
            await create(
                1, asgiref_sync.sync_to_async(fallback_create, thread_sensitive=False)
            )

        self._run_native(body)
        self.assertEqual(
            sorted(SimpleModel.objects.values_list("field", flat=True)), [1, 2]
        )

    def test_atomic_nested_savepoint_native(self):
        from django.db import transaction

        async def body():
            async with transaction.atomic():
                await SimpleModel.objects.acreate(field=1)
                try:
                    async with transaction.atomic():
                        await SimpleModel.objects.acreate(field=2)
                        raise ValueError("inner")
                except ValueError:
                    pass
            return sorted(
                [f async for f in SimpleModel.objects.values_list("field", flat=True)]
            )

        fields, s2a = self._run_native(body)
        # Outer commits (field=1); inner savepoint rolled back (no field=2).
        self.assertEqual(fields, [1])
        self.assertEqual(s2a, 0)

    def test_failed_get_or_create_keeps_outer_transaction_usable(self):
        DBDefaultPK.objects.create(code="en")
        methods = [
            DBDefaultPK.objects.aget_or_create,
            DBDefaultPK.objects.aupdate_or_create,
        ]

        async def body():
            counts = []
            for method in methods:
                async with transaction.atomic():
                    with self.assertRaises(IntegrityError):
                        await method(code__startswith="z", defaults={"code": "en"})
                    counts.append(await DBDefaultPK.objects.acount())
            return counts

        counts, s2a = self._run_native(body)
        self.assertEqual(counts, [1, 1])
        self.assertEqual(s2a, 0)

    def test_failed_write_marks_outer_transaction_for_rollback(self):
        DBDefaultPK.objects.create(code="en")
        DBDefaultPK.objects.create(code="fr")
        writes = [
            lambda: DBDefaultPK(code="en").asave(force_insert=True),
            lambda: DBDefaultPK.objects.filter(code="fr").aupdate(code="en"),
        ]

        async def body():
            for write in writes:
                async with transaction.atomic():
                    with self.assertRaises(IntegrityError):
                        await write()
                    with self.assertRaises(TransactionManagementError):
                        await DBDefaultPK.objects.acount()
            return await DBDefaultPK.objects.acount()

        count, s2a = self._run_native(body)
        self.assertEqual(count, 2)
        self.assertEqual(s2a, 0)

    def test_on_commit_outside_atomic_runs_immediately(self):
        async def body():
            calls = []
            transaction.on_commit(lambda: calls.append("before connecting"))
            await SimpleModel.objects.acount()
            transaction.on_commit(lambda: calls.append("connected"))
            return calls

        calls, s2a = self._run_native(body)
        self.assertEqual(calls, ["before connecting", "connected"])
        self.assertEqual(s2a, 0)

    def test_on_commit_outside_atomic_rejects_coroutine_functions(self):
        async def callback():
            self.fail("The callback must not run.")

        async def body():
            with self.assertRaisesMessage(TypeError, "aon_commit()"):
                transaction.on_commit(callback)

        self._run_native(body)

    def test_on_commit_in_manual_transaction_management(self):
        async def body():
            await connection.aset_autocommit(False)
            try:
                with self.assertRaises(TransactionManagementError):
                    transaction.on_commit(lambda: None)
            finally:
                await connection.arollback()
                await connection.aset_autocommit(True)

        self._run_native(body)

    def _create_with_sync_receiver(self, body, *, in_atomic=False, robust=False):
        calls = []

        def register(instance):
            def callback():
                rows = SimpleModel.objects.filter(pk=instance.pk).count()
                calls.append((instance.field, rows))
                if robust:
                    raise ValueError("boom")

            transaction.on_commit(callback, robust=robust)

        def receiver(instance, **kwargs):
            with transaction.atomic() if in_atomic else contextlib.nullcontext():
                register(instance)

        async def run():
            try:
                await body(calls)
            finally:
                await asgiref_sync.sync_to_async(lambda: connection.close())()

        post_save.connect(receiver, sender=SimpleModel)
        try:
            self._run_native(run)
        finally:
            post_save.disconnect(receiver, sender=SimpleModel)
        return calls

    def test_on_commit_in_sync_receiver_waits_for_the_async_commit(self):
        async def body(calls):
            async with transaction.atomic():
                await SimpleModel.objects.acreate(field=1)
                with contextlib.suppress(ValueError):
                    async with transaction.atomic():
                        await SimpleModel.objects.acreate(field=2)
                        raise ValueError
                self.assertEqual(calls, [])
            self.assertEqual(calls, [(1, 1)])
            await SimpleModel.objects.acreate(field=3)

        for in_atomic in (False, True):
            with self.subTest(in_atomic=in_atomic):
                calls = self._create_with_sync_receiver(body, in_atomic=in_atomic)
                self.assertEqual(calls, [(1, 1), (3, 1)])

    def test_on_commit_in_sync_receiver_is_dropped_on_rollback(self):
        async def body(calls):
            with contextlib.suppress(ValueError):
                async with transaction.atomic():
                    await SimpleModel.objects.acreate(field=1)
                    raise ValueError

        for in_atomic in (False, True):
            with self.subTest(in_atomic=in_atomic):
                calls = self._create_with_sync_receiver(body, in_atomic=in_atomic)
                self.assertEqual(calls, [])

    def test_robust_on_commit_in_sync_receiver(self):
        async def body(calls):
            async with transaction.atomic():
                await SimpleModel.objects.acreate(field=1)
                await SimpleModel.objects.acreate(field=2)

        with self.assertLogs("django.db.backends.base", "ERROR") as cm:
            calls = self._create_with_sync_receiver(body, robust=True)
        self.assertEqual(calls, [(1, 1), (2, 1)])
        self.assertIn("callback", cm.records[0].getMessage())

    def test_aon_commit_native(self):
        _, s2a = self._run_native(lambda: check_aon_commit(self))
        self.assertEqual(s2a, 0)


class AsyncOnCommitFallbackTests(TransactionTestCase):
    available_apps = ["async"]

    async def test_aon_commit(self):
        await check_aon_commit(self)

    async def test_aon_commit_robust(self):
        async def callback():
            raise ValueError("boom")

        with self.assertLogs("django.db.backends.base", "ERROR") as cm:
            await transaction.aon_commit(callback, robust=True)
        self.assertIn("callback", cm.records[0].getMessage())

    async def test_aon_commit_requires_a_callable(self):
        with self.assertRaisesMessage(TypeError, "must be a callable"):
            await transaction.aon_commit(None)


@unittest.skipUnless(
    connection.vendor == "postgresql",
    "Native async execution path is currently postgresql-only.",
)
class NativeAsyncBatchTests(NativeAsyncTestMixin, TransactionTestCase):
    available_apps = ["async"]

    def setUp(self):
        SimpleModel.objects.create(field=1)
        SimpleModel.objects.create(field=2)
        SimpleModel.objects.create(field=3)

    async def _run_batch(self):
        """Batch three queries; return the results and the execute count."""
        querysets = [
            SimpleModel.objects.filter(field__gte=2)
            .order_by("field")
            .values_list("field"),
            SimpleModel.objects.none(),
            SimpleModel.objects.values_list("field")
            .distinct()
            .order_by(Abs("field").desc()),
        ]
        executes = []

        def count(execute, sql, params, many, context):
            executes.append(sql)
            return execute(sql, params, many, context)

        compilers = [qs.query.get_compiler(DEFAULT_DB_ALIAS) for qs in querysets]
        with connection.execute_wrapper(count):
            results = await SQLCompiler.aexecute_sql_batch(compilers)
        return results, len(executes)

    @skipUnlessDBFeature("can_batch_select_queries")
    def test_batch_returns_each_compilers_rows_in_one_execute(self):
        (results, executes), s2a = self._run_native(self._run_batch)
        self.assertEqual(results, [[[(2,), (3,)]], [], [[(3,), (2,), (1,)]]])
        self.assertEqual(executes, 1)
        self.assertEqual(s2a, 0)

    def test_batch_with_server_side_binding_runs_one_execute_per_query(self):
        options = {**connection.settings_dict["OPTIONS"], "server_side_binding": True}
        bound = connections[DEFAULT_DB_ALIAS].__class__(
            {**connection.settings_dict, "OPTIONS": options}, alias=DEFAULT_DB_ALIAS
        )

        async def body():
            original = connections[DEFAULT_DB_ALIAS]
            setattr(connections._connections, DEFAULT_DB_ALIAS, bound)
            try:
                return await self._run_batch()
            finally:
                await bound.aclose()
                setattr(connections._connections, DEFAULT_DB_ALIAS, original)

        (results, executes), s2a = self._run_native(body)
        self.assertEqual(results, [[[(2,), (3,)]], [], [[(3,), (2,), (1,)]]])
        self.assertEqual(executes, 2)
        self.assertEqual(s2a, 0)


class ReadOtherRouter:
    def db_for_read(self, model, **hints):
        return "other"

    def db_for_write(self, model, **hints):
        return DEFAULT_DB_ALIAS


@unittest.skipUnless(
    connection.vendor == "postgresql",
    "Native async execution path is currently postgresql-only.",
)
@override_settings(DATABASE_ROUTERS=[ReadOtherRouter()])
class NativeAsyncWriteRoutingTests(NativeAsyncTestMixin, TransactionTestCase):
    available_apps = ["async"]
    databases = {"default", "other"}

    def test_aupdate_runs_on_the_write_database(self):
        SimpleModel.objects.using(DEFAULT_DB_ALIAS).create(field=1)

        async def body():
            try:
                return await SimpleModel.objects.filter(field=1).aupdate(field=2)
            finally:
                await connections["other"].aclose()

        rows, s2a = self._run_native(body)
        self.assertEqual(rows, 1)
        self.assertEqual(SimpleModel.objects.using(DEFAULT_DB_ALIAS).get().field, 2)
        self.assertEqual(s2a, 0)

    def test_abulk_update_runs_on_the_write_database(self):
        obj = SimpleModel.objects.using(DEFAULT_DB_ALIAS).create(field=1)
        obj.field = 2

        async def body():
            try:
                return await SimpleModel.objects.abulk_update([obj], ["field"])
            finally:
                await connections["other"].aclose()

        rows, s2a = self._run_native(body)
        self.assertEqual(rows, 1)
        self.assertEqual(SimpleModel.objects.using(DEFAULT_DB_ALIAS).get().field, 2)
        self.assertEqual(s2a, 0)


@unittest.skipUnless(
    connection.vendor == "postgresql",
    "Native async execution path is currently postgresql-only.",
)
class NativeAsyncCollectorTests(NativeAsyncTestMixin, TransactionTestCase):
    available_apps = ["django.contrib.contenttypes", "async"]

    def test_cascade_collects_parents_and_generic_relations(self):
        simple = SimpleModel.objects.create(field=1)
        child = CascadeChild.objects.create(simple=simple)
        Tag.objects.create(content_object=child)

        async def body():
            return await simple.adelete()

        (count, per_model), s2a = self._run_native(body)
        self.assertEqual(
            per_model,
            {
                "async.SimpleModel": 1,
                "async.CascadeChild": 1,
                "async.CascadeBase": 1,
                "async.Tag": 1,
            },
        )
        self.assertIs(CascadeBase.objects.exists(), False)
        self.assertIs(Tag.objects.exists(), False)
        self.assertEqual(s2a, 0)

    def test_cascade_collects_generic_relations_with_a_cold_content_type_cache(self):
        simple = SimpleModel.objects.create(field=1)
        child = CascadeChild.objects.create(simple=simple)
        Tag.objects.create(content_object=child)
        ContentType.objects.clear_cache()

        async def body():
            return await simple.adelete()

        (count, per_model), s2a = self._run_native(body)
        self.assertEqual(per_model["async.Tag"], 1)
        self.assertIs(Tag.objects.exists(), False)
        self.assertEqual(s2a, 0)

    def test_restricted_rows_deleted_through_a_cascade(self):
        simple = SimpleModel.objects.create(field=1)
        related = RelatedModel.objects.create(simple=simple)
        RestrictedRef.objects.create(related=related, simple=simple)

        async def body():
            return await simple.adelete()

        (count, per_model), s2a = self._run_native(body)
        self.assertEqual(
            per_model,
            {
                "async.SimpleModel": 1,
                "async.RelatedModel": 1,
                "async.RestrictedRef": 1,
            },
        )
        self.assertEqual(s2a, 0)

    def test_queryset_adelete_fast_deletes_without_fetching(self):
        simple = SimpleModel.objects.create(field=1)
        OrderedChild.objects.create(parent=simple)
        OrderedChild.objects.create(parent=simple)

        async def body():
            with record_queries() as queries:
                result = await OrderedChild.objects.all().adelete()
            return result, queries

        (result, queries), s2a = self._run_native(body)
        self.assertEqual(result, (2, {"async.OrderedChild": 2}))
        self.assertEqual(len(queries), 1)
        self.assertTrue(queries[0].startswith("DELETE"))
        self.assertEqual(s2a, 0)

    def test_set_null_updates_without_fetching(self):
        simple = SimpleModel.objects.create(field=1)
        ref = NullableRef.objects.create(simple=simple)

        async def body():
            with record_queries() as queries:
                await simple.adelete()
            return queries

        queries, s2a = self._run_native(body)
        ref.refresh_from_db()
        self.assertIsNone(ref.simple_id)
        self.assertEqual(
            [q for q in queries if q.startswith("SELECT") and "nullableref" in q],
            [],
        )
        self.assertEqual(s2a, 0)


@unittest.skipUnless(
    connection.vendor == "postgresql",
    "Native async execution path is currently postgresql-only.",
)
class NativeAsyncRequestConnectionTests(NativeAsyncTestMixin, TransactionTestCase):
    available_apps = ["async"]

    def test_request_closes_the_connections_of_its_tasks(self):
        wrappers = []

        async def count():
            await SimpleModel.objects.acount()
            wrappers.append(connections[DEFAULT_DB_ALIAS])

        async def view(request):
            await asyncio.gather(count(), count())
            await count()
            return HttpResponse()

        class ViewASGIRequest(ASGIRequest):
            urlconf = (path("", view),)

        class ViewASGIHandler(ASGIHandler):
            request_class = ViewASGIRequest

        class ViewRSGIRequest(RSGIRequest):
            urlconf = (path("", view),)

        class ViewRSGIHandler(RSGIHandler):
            request_class = ViewRSGIRequest

        async def asgi_status():
            messages = [{"type": "http.request"}]
            sent = []

            async def receive():
                if messages:
                    return messages.pop()
                await asyncio.Event().wait()

            async def send(message):
                sent.append(message)

            scope = AsyncRequestFactory()._base_scope(path="/")
            await ViewASGIHandler()(scope, receive, send)
            return sent[0]["status"]

        async def rsgi_status():
            proto = FakeProtocol()
            await ViewRSGIHandler().__rsgi__(FakeScope(), proto)
            return proto.status

        for request, max_age in itertools.product((asgi_status, rsgi_status), (0, 60)):
            wrappers.clear()
            with (
                self.subTest(handler=request.__name__, conn_max_age=max_age),
                mock.patch.dict(
                    connections.settings[DEFAULT_DB_ALIAS], CONN_MAX_AGE=max_age
                ),
            ):
                status, s2a = self._run_native(request)
                self.assertEqual(status, 200)
                self.assertEqual(len({id(wrapper) for wrapper in wrappers}), 3)
                self.assertEqual(
                    [wrapper.async_connection for wrapper in wrappers], [None] * 3
                )
                self.assertEqual(s2a, 0)
