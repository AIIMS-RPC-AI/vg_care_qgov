"""Plugin settings.

Resolution order for every key:
    settings.PLUGIN_CONFIGS["vg_care_qgov"][key]  ->  environment variable  ->  DEFAULTS[key]
"""

from django.core.signals import setting_changed
from django.dispatch import receiver
from vg_care_sso.settings import PluginSettings

from vg_care_qgov.apps import PLUGIN_NAME

DEFAULTS = {
    # Let a publisher approve a change request they submitted themselves. Off: a second
    # publisher must approve (four eyes).
    "VG_QGOV_ALLOW_SELF_APPROVE": False,
}

plugin_settings = PluginSettings(PLUGIN_NAME, defaults=DEFAULTS)


@receiver(setting_changed)
def reload_plugin_settings(*args, **kwargs) -> None:
    if kwargs["setting"] == "PLUGIN_CONFIGS":
        plugin_settings.reload()
