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

Versions
========

A version starts with the Django minor version that the code comes from.
6.2.N is built on Django's 6.2 development line, and N counts the releases of
the fork on that line.

Installation
============

The package installs the ``django`` module in place of Django. In a project
where another dependency requires Django, keep Django out of the resolution
with uv::

    [tool.uv]
    override-dependencies = ["django; sys_platform == 'never'"]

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
