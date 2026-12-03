from django.apps import AppConfig
from django.conf import settings

PLUGIN_NAME = "vg_care_qgov"
MIDDLEWARE = "vg_care_qgov.context.RequestUserMiddleware"


class VgCareQgovConfig(AppConfig):
    name = PLUGIN_NAME
    verbose_name = "VG Care Questionnaire Governance"

    def ready(self):
        # Registering permissions and roles must happen before sync_permissions_roles runs.
        from vg_care_qgov import guard, permissions  # noqa: F401

        # Core's audit middleware only records the request when AUDIT_LOG_ENABLED, so the
        # plug carries its own. The handler is built after apps are ready, so appending works.
        if MIDDLEWARE not in settings.MIDDLEWARE:
            settings.MIDDLEWARE.append(MIDDLEWARE)
