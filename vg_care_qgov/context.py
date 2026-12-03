"""Who is making the current HTTP request, for the model-level guard.

A pre_save signal cannot see the request, and core's AuditLogMiddleware only records it when
AUDIT_LOG_ENABLED. This middleware keeps the request in a contextvar. `request.user` is read
lazily, because DRF authenticates (JWT, token, forced) after middleware has run and then
writes the user back onto the Django request.

Outside an HTTP request (management commands, Celery, shell) there is no user and the guard
does not apply.
"""

from contextvars import ContextVar

_request = ContextVar("vg_care_qgov_request", default=None)


class RequestUserMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        token = _request.set(request)
        try:
            return self.get_response(request)
        finally:
            _request.reset(token)


def current_user():
    """The authenticated user of the current request, else None."""
    user = getattr(_request.get(), "user", None)
    return user if user is not None and user.is_authenticated else None
