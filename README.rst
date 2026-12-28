==============
django-asyncio
==============

django-asyncio is a fork of Django with native async support. On PostgreSQL,
async queries, saves, deletes, related managers, prefetching and
``transaction.atomic()`` use psycopg's async connections, with no
``sync_to_async`` call. The request cycle and the built-in middleware run
natively async too. Other databases use Django's ``sync_to_async`` fallback.

The fork is experimental. The `benchmark results
<https://github.com/oliverhaas/django-asyncio/blob/main/benchmarks/RESULTS.md>`_
compare it with upstream Django.

Requirements
============

* Python 3.12 or later.
* For the native async path: PostgreSQL 16 or later and psycopg 3.1.12 or
  later, for example ``pip install "psycopg[binary,pool]"``. The ``pool``
  extra is needed only for connection pooling.

With psycopg2 or another database, the async API runs the sync code in
``sync_to_async``, as in Django.

Versions
========

A version starts with the Django minor version that the code comes from.
6.2.N is built on Django's 6.2 development line, and N counts the releases of
the fork on that line.

``django.VERSION`` reports that Django development version, for example
``(6, 2, 0, "alpha", 0)``, and ``django.get_version()`` returns ``6.2``, so
that version checks in third-party apps see the Django code they run on. Read
the version of the fork with ``importlib.metadata.version("django-asyncio")``.

Installation
============

Install the package and psycopg 3::

    pip install django-asyncio "psycopg[binary,pool]"

The package installs the ``django`` module in place of Django. In a project
where another dependency requires Django, keep Django out of the resolution
with uv::

    [tool.uv]
    override-dependencies = ["django; sys_platform == 'never'"]

Serving the project
===================

Under an ASGI server, use the ``asgi.py`` file of the project, as in Django.

Under `Granian <https://github.com/emmett-framework/granian>`_, the RSGI
handler talks to the server without the ASGI layer. Add a ``rsgi.py`` file
next to ``asgi.py``::

    import os

    from django.core.rsgi import get_rsgi_application

    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "myproject.settings")

    application = get_rsgi_application()

Then start Granian with the RSGI interface::

    granian --interface rsgi myproject.rsgi:application

Under RSGI, as under ASGI, ``RemoteUserMiddleware`` reads the ``Remote-User``
header that the client sends. Use it only behind a reverse proxy that sets or
strips that header.

Settings
========

``ASGI_THREAD_SENSITIVE``
    Default: ``True``. The ASGI and RSGI handlers run each request in an
    asgiref ``ThreadSensitiveContext``, so the sync code of a request runs on
    one thread. Set it to ``False`` only if no sync view, sync middleware or
    ``sync_to_async(thread_sensitive=True)`` call runs during a request. With
    ``False``, Django does not close the database connections of sync code at
    the end of a request.

``DATABASES[alias]["OPTIONS"]["pool"]``
    On PostgreSQL with psycopg 3, the pool options create a sync pool and an
    async pool for the alias. ``CONN_MAX_AGE`` must be ``0``.

``DATABASES[alias]["CONN_MAX_AGE"]``
    An async connection is closed when the last task that uses it ends,
    whatever the value. Under ASGI and RSGI, the end of a request also closes
    the async connections that the request opened, except those that a running
    task still uses. A task from ``asyncio.create_task()`` or
    ``asyncio.gather()`` that opens the first connection of an alias gets a
    connection of its own. Use the pool option to reuse connections across
    requests and tasks.

Commit hooks
============

``transaction.on_commit()`` also works in async code on the native path. Inside
``async with transaction.atomic()``, the callback can be a function or a
coroutine function. Outside a transaction, the callback runs at once and must
be a plain function.

Sync code called from the block, such as a sync signal receiver, can also call
``transaction.on_commit()``. The callback runs in the sync thread after the
async transaction commits.

``await transaction.aon_commit(func, using=None, robust=False)`` takes a
function or a coroutine function in both cases, and works on every database::

    async with transaction.atomic():
        order = await Order.objects.acreate()
        await transaction.aon_commit(partial(send_confirmation, order.pk))

Known issues
============

* On the native path, a sync signal receiver runs in a worker thread with a
  database connection of its own. During ``async with transaction.atomic()``,
  it does not see the uncommitted rows, and its writes are not part of the
  transaction: they stay if the transaction rolls back later. The same applies
  to other code called through ``sync_to_async``. Use an ``async def``
  receiver, which runs on the connection of the transaction.
* The async pool of an alias is shared by the process and belongs to the
  event loop that opened it. Use it with one event loop per process, as in an
  ASGI or RSGI server. Code that calls ``asyncio.run()`` must call
  ``await connection.aclose_pool()`` before the loop ends, or
  ``asyncio.run()`` can hang.
* Under RSGI, a client that disconnects does not cancel the view. After the
  request body grows past ``FILE_UPLOAD_MAX_MEMORY_SIZE``, the writes to the
  temporary file block the event loop. ``FileResponse`` is sent in chunks, not
  with Granian's file response.
* In async code, the manager of a ``GenericRelation`` raises
  ``SynchronousOnlyOperation`` when the content type of the model is not
  cached, as in Django. Call
  ``await ContentType.objects.aget_for_model(Model)`` first.

The rest of this file is the README of Django.

======
Django
======

Django is a high-level Python web framework that encourages rapid development
and clean, pragmatic design. Thanks for checking it out.

All documentation is in the "``docs``" directory and online at
https://docs.djangoproject.com/en/stable/. If you're just getting started,
here's how we recommend you read the docs:

* First, read ``docs/intro/install.txt`` for instructions on installing Django.

* Next, work through the tutorials in order (``docs/intro/tutorial01.txt``,
  ``docs/intro/tutorial02.txt``, etc.).

* If you want to set up an actual deployment server, read
  ``docs/howto/deployment/index.txt`` for instructions.

* You'll probably want to read through the topical guides (in ``docs/topics``)
  next; from there you can jump to the HOWTOs (in ``docs/howto``) for specific
  problems, and check out the reference (``docs/ref``) for gory details.

* See ``docs/README`` for instructions on building an HTML version of the docs.

Docs are updated rigorously. If you find any problems in the docs, or think
they should be clarified in any way, please take 30 seconds to
`fill out a ticket <https://code.djangoproject.com/newticket>`_. You can log in
with your GitHub account, or with a DjangoProject account if you have one. Once
you log in, a New Ticket button is available next to View Tickets.

To get more help:

* Join the `Django Discord community <https://chat.djangoproject.com>`_.

* Join the community on the `Django Forum <https://forum.djangoproject.com/>`_.

To contribute to Django:

* Check out https://docs.djangoproject.com/en/dev/internals/contributing/ for
  information about getting involved.

To run Django's test suite:

* Follow the instructions in the "Unit tests" section of
  ``docs/internals/contributing/writing-code/unit-tests.txt``, published online at
  https://docs.djangoproject.com/en/dev/internals/contributing/writing-code/unit-tests/#running-the-unit-tests

Supporting the Development of Django
====================================

Django's development depends on your contributions.

If you depend on Django, remember to support the Django Software Foundation: https://www.djangoproject.com/fundraising/
