from django.urls import include, path, register_converter

from . import views


class IdentifierConverter:
    """A poll identifier: letters and digits only, as mk_identifier generates them."""

    regex = "[A-Za-z0-9]+"

    def to_python(self, value):
        return value

    def to_url(self, value):
        return value


register_converter(IdentifierConverter, "identifier")

app_name = "vote"

pollpatterns = (
    [
        path("", views.poll, name="poll"),
        path("vote", views.vote, name="vote"),
        path("success", views.success, name="success"),
        path("manage", views.manage, name="manage"),
        path("results", views.results, name="result"),
    ],
    "polls",
)

urlpatterns = [
    path("", views.index, name="index"),
    path("create", views.create, name="create"),
    path("<identifier:poll_identifier>/", include(pollpatterns)),
]
