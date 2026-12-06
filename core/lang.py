"""Lingua dell'interfaccia: quella scelta dall'utente nel profilo, altrimenti quella dell'installazione."""
from contextlib import contextmanager

from django.conf import settings
from django.utils import translation


def language_for(user):
    lang = getattr(getattr(user, "profile", None), "language", "") if user is not None else ""
    return lang if lang in dict(settings.LANGUAGES) else settings.LANGUAGE_CODE


@contextmanager
def language_of(user):
    """Per i testi destinati a un utente preciso, come le mail: usa la sua lingua (letta dal database)."""
    from .models import Profile

    lang = ""
    if user is not None and user.pk:
        lang = Profile.objects.filter(user_id=user.pk).values_list("language", flat=True).first() or ""
    with translation.override(lang if lang in dict(settings.LANGUAGES) else settings.LANGUAGE_CODE):
        yield


class LanguageMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        lang = language_for(user if user is not None and user.is_authenticated else None)
        translation.activate(lang)
        request.LANGUAGE_CODE = lang
        response = self.get_response(request)
        response.headers.setdefault("Content-Language", lang)
        return response
