import logging
from pathlib import Path
from unittest import mock

from asgiref.sync import SyncToAsync

from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponse, HttpResponseNotFound
from django.test import SimpleTestCase, override_settings
from django.urls import path


async def missing(request):
    raise Http404


async def forbidden(request):
    raise PermissionDenied


async def not_found_response(request):
    return HttpResponseNotFound()


async def broken(request):
    raise ValueError


def error_view(request, exception):
    return HttpResponse(status=404)


class CustomErrorView:
    handler404 = error_view
    urlpatterns = [path("missing/", missing)]


class ORMHandler(logging.StreamHandler):
    def emit(self, record):
        pass


class ORMFilter(logging.Filter):
    pass


class ORMFormatter(logging.Formatter):
    pass


urlpatterns = [
    path("missing/", missing),
    path("forbidden/", forbidden),
    path("not_found_response/", not_found_response),
    path("broken/", broken),
]

TEMPLATES_WITH_404 = Path(__file__).parent.parent / "i18n/patterns/templates"


def templates(**kwargs):
    return [
        {"BACKEND": "django.template.backends.django.DjangoTemplates", "DIRS": []}
        | kwargs
    ]


@override_settings(ROOT_URLCONF=__name__, TEMPLATES=templates())
class AsyncErrorResponseThreadTests(SimpleTestCase):
    async def get_thread_calls(self, path, status_code):
        """
        Return the names of the handler functions that ran in a worker thread.
        The test client itself closes the response in one.
        """
        calls = []
        original = SyncToAsync.__call__

        async def call(self, *args, **kwargs):
            func = getattr(self.func, "func", self.func)
            calls.append(func.__name__)
            return await original(self, *args, **kwargs)

        self.async_client.raise_request_exception = False
        with mock.patch.object(SyncToAsync, "__call__", call):
            response = await self.async_client.get(path)
        self.assertEqual(response.status_code, status_code)
        return [name for name in calls if name != "close"]

    async def test_built_in_error_pages_use_no_thread(self):
        for path_, status_code in (
            ("/missing/", 404),
            ("/no_such_url/", 404),
            ("/forbidden/", 403),
            ("/not_found_response/", 404),
        ):
            with self.subTest(path=path_):
                self.assertEqual(await self.get_thread_calls(path_, status_code), [])

    async def test_project_code_runs_in_thread(self):
        locmem = [("django.template.loaders.locmem.Loader", {})]
        for name, settings in {
            "debug": {"DEBUG": True},
            "error view": {"ROOT_URLCONF": CustomErrorView},
            "template": {"TEMPLATES": templates(DIRS=[TEMPLATES_WITH_404])},
            "template loader": {
                "TEMPLATES": templates(OPTIONS={"loaders": locmem}),
            },
            "template engine": {
                "TEMPLATES": templates(
                    BACKEND="django.template.backends.dummy.TemplateStrings",
                    APP_DIRS=False,
                    OPTIONS={},
                ),
            },
            "CSRF token in session": {"CSRF_USE_SESSIONS": True},
        }.items():
            with self.subTest(name), override_settings(**settings):
                calls = await self.get_thread_calls("/missing/", 404)
                self.assertEqual(calls, ["response_for_exception"])

    async def test_custom_logging_runs_in_thread(self):
        logger = logging.getLogger("django.request")
        self.addCleanup(logger.setLevel, logger.level)
        logger.setLevel(logging.WARNING)
        error_handler = ORMHandler()
        error_handler.setLevel(logging.ERROR)
        filtered_handler = logging.NullHandler()
        filtered_handler.addFilter(ORMFilter())
        formatted_handler = logging.NullHandler()
        formatted_handler.setFormatter(ORMFormatter())
        for handler, expected in (
            (logging.NullHandler(), []),
            (filtered_handler, ["log_response"]),
            (formatted_handler, ["log_response"]),
            (ORMHandler(), ["log_response"]),
            (error_handler, []),
        ):
            with (
                self.subTest(handler=handler),
                mock.patch.object(logger, "handlers", [handler]),
                mock.patch.object(logger, "propagate", False),
            ):
                calls = await self.get_thread_calls("/not_found_response/", 404)
                self.assertEqual(calls, expected)

    async def test_server_error_runs_in_thread(self):
        calls = await self.get_thread_calls("/broken/", 500)
        self.assertEqual(calls, ["response_for_exception"])
