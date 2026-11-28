# Changelog

## 6.2.0 (November 2026)

The first release of django-asyncio. It is built on Django's 6.2 development
line, up to upstream commit c896b3e536.

### Improvements

- On PostgreSQL with psycopg 3, the async QuerySet, model and related manager
  methods, `aprefetch_related_objects()` and `async with transaction.atomic()`
  run on psycopg's async connections, with no `sync_to_async` call. Other
  databases use Django's `sync_to_async` fallback.
- An async prefetch sends the queries of one level in one batch for each
  database. A backend can override `SQLCompiler.aexecute_sql_batch()` to
  change how a batch runs.
- `ContentType.objects.aget_for_model()` and `aget_for_id()` load and cache
  content types without a sync query.
- The ASGI request cycle and the built-in middleware run natively async.
- `django.core.rsgi.get_rsgi_application()` serves a project under Granian's
  RSGI interface.
- The `ASGI_THREAD_SENSITIVE` setting turns off the per-request
  `ThreadSensitiveContext` for projects that run no sync code in a request.
- `DATABASES[alias]["OPTIONS"]["pool"]` also creates an async psycopg pool for
  the alias. Under ASGI and RSGI, the end of a request closes the async
  connections that the request and its tasks opened, whatever the value of
  `CONN_MAX_AGE`. Use the pool to reuse async connections across requests.

### Documentation

- The README lists the requirements, the RSGI setup, the settings of the fork
  and the known issues.
