from django.apps import AppConfig
from django.utils.translation import gettext_lazy


class CoreConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "core"
    verbose_name = gettext_lazy("Gestione progetti")

    def ready(self):
        from . import signals  # noqa: F401
