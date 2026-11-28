from django.http import HttpResponse
from django.urls import path
from django.views.decorators.csrf import csrf_exempt


@csrf_exempt
def post_echo(request):
    return HttpResponse(request.body)


urlpatterns = [
    path("post/", post_echo),
]
