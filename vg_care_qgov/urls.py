"""URL routes.

Core mounts this module at /api/vg_care_qgov/ via the PLUGIN_APPS loop in
config/urls.py. Do not repeat that prefix here.
"""

from rest_framework.routers import SimpleRouter

from vg_care_qgov import views

router = SimpleRouter()
router.register(
    "change-requests",
    views.ChangeRequestViewSet,
    basename="vg_care_qgov-change-request",
)
router.register(
    "questionnaires", views.PublishViewSet, basename="vg_care_qgov-questionnaire"
)
urlpatterns = router.urls
