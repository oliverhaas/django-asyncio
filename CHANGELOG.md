# Changelog

## 6.2.3 (December 2026)

### Improvements

- `import_string()` is faster for a class or function in a loaded module. It
  tried to import the path as a module on each call, as Django's development
  version does. A request with the default middleware saves about
  35 microseconds.
- Under ASGI and RSGI, 404 and 403 responses are faster. With the default
  middleware, a 404 takes about a quarter of the CPU time. They no longer
  switch to a worker thread to log the response and to build Django's built-in
  error page. A thread still runs an error view, a `404.html` or a logging
  handler, filter or formatter of the project, because these can use the sync
  ORM.
- Under ASGI, each request takes about 30 microseconds less CPU time. The
  handler no longer creates an `asyncio.TaskGroup` to wait for a disconnect.

### Fixes

- On PostgreSQL, a task that ran an async query outside a request, or after its
  request ended, never closed its connection. With the `pool` option, queries
  failed with `couldn't get a connection` after `max_size` such tasks. Without
  it, the sessions stayed open until Python's garbage collector ran. This
  affected workers, scripts, tests and tasks that a view starts with
  `asyncio.create_task()`. The connection is now closed, or goes back to the
  pool, when the last task that uses it ends. If child tasks must share one
  session, for example for a temporary table, use the connection in their
  parent task before it starts them.
- The end of a request closed the connection of a task that still ran a query,
  and the task failed with an `OperationalError`. The task now keeps it.

## 6.2.2 (December 2026)

### Fixes

- On PostgreSQL, `transaction.on_commit()` in a sync signal receiver ran its
  callback at once when the signal came from inside
  `async with transaction.atomic()`, even if the transaction rolled back later.
  An email could go out for a row that was never saved. The callback now runs
  after the async transaction commits, and not at all after a rollback. The same
  applies to other sync code that the block calls through `sync_to_async`. No
  action is needed after the upgrade.

## 6.2.1 (December 2026)

A security release. It is built on Django's 6.2 development line, up to
upstream commit bb4be85f88. If you run 6.2.0, upgrade now.

### Improvements

- `await transaction.aon_commit()` registers a function or a coroutine function
  to run after the commit. It works on every database.
- Async signal receivers run one after another, in the order in which they were
  connected, as in Django. In 6.2.0 they ran at the same time. If a request
  relies on slow receivers that overlap, start them in one receiver with
  `asyncio.gather()`. If an async receiver raises an exception, `send()` and
  `asend()` no longer call the async receivers after it. Use `send_robust()` or
  `asend_robust()` to call them all.
- `QuerySet.extra()` with `select`, `where` or `order_by` is deprecated, as in
  Django.
- asgiref 3.14 or later is required. pip installs it with the upgrade.

### Fixes

- The security fixes that Django published on 2026-12-02 are included:
  CVE-2026-115868, CVE-2026-119642, CVE-2026-124827, CVE-2026-125673,
  CVE-2026-127929, CVE-2026-132092 and CVE-2026-132809. 6.2.0 has none of them.
- `transaction.on_commit()` raised `SynchronousOnlyOperation` in async code on
  PostgreSQL when no transaction was open. It now runs the callback at once, as
  in sync code. A coroutine function raises a `TypeError` there: use
  `await transaction.aon_commit()` for it.
- The other fixes of Django's development line since 6.2.0 are included.

### Documentation

- The README says that `django.get_version()` returns `6.2`, explains the commit
  hooks, and warns about sync signal receivers in an async transaction.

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
