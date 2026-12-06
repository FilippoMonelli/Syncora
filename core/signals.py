from django.conf import settings
from django.db.models.signals import post_save
from django.dispatch import receiver

from .models import Profile


@receiver(post_save, sender=settings.AUTH_USER_MODEL)
def create_profile(sender, instance, created, **kwargs):
    if created:
        Profile.objects.get_or_create(user=instance)


def _fill_office(sender, instance, **kwargs):
    from .offices import fill_office
    fill_office(instance)


def _connect_office_signals():
    from django.db.models.signals import pre_save

    from .models import (Article, ArticleImage, Asset, ChangeRecord, Contract, MaintenancePlan, Meeting, Project,
                         ProjectTemplate)
    for model in (Project, ProjectTemplate, Contract, ChangeRecord, Article, ArticleImage, Meeting, MaintenancePlan, Asset):
        pre_save.connect(_fill_office, sender=model, dispatch_uid=f"fill_office_{model.__name__}")


_connect_office_signals()
