"""
Più uffici nella stessa installazione.

Ogni richiesta lavora su un "ufficio corrente" (scelto dall'utente nel menu). I modelli legati a un ufficio
usano OfficeManager, che filtra in automatico i dati dell'ufficio corrente: così una pagina non può
mostrare per sbaglio progetti di un altro ufficio. Fuori dalle richieste (worker, comandi) non c'è
ufficio corrente e si vedono tutti i dati, salvo dove si sceglie esplicitamente un ufficio.
"""
from contextlib import contextmanager
from contextvars import ContextVar

from django.db import models
from django.utils.translation import gettext

_current = ContextVar("current_office", default=None)


def get_current_office():
    return _current.get()


@contextmanager
def use_office(office):
    token = _current.set(office)
    try:
        yield office
    finally:
        _current.reset(token)


def default_office():
    from .models import Office
    office = Office.objects.filter(active=True).order_by("order", "id").first()
    if office is None:
        office = Office.objects.create(name=gettext("Ufficio IT"))
    return office


class OfficeManager(models.Manager):
    """Filtra per ufficio corrente. `lookup` è il percorso verso l'ufficio (es. "project__office")."""

    lookup = "office"

    def deconstruct(self):
        # i manager non servono alle migrazioni
        return (False, "django.db.models.Manager", None, [], {})

    def get_queryset(self):
        qs = super().get_queryset()
        office = get_current_office()
        if office is not None:
            qs = qs.filter(**{self.lookup: office})
        return qs


class ProjectOfficeManager(OfficeManager):
    lookup = "project__office"


class TaskOfficeManager(OfficeManager):
    lookup = "task__project__office"


def fill_office(instance):
    """Assegna l'ufficio a un oggetto nuovo che non ce l'ha."""
    if getattr(instance, "office_id", None) is None:
        instance.office = get_current_office() or default_office()


# --- Utenti e uffici ----------------------------------------------------------------
def user_offices(user):
    from .models import Membership, Office
    if not user or not user.is_authenticated:
        return []
    if user.is_superuser:
        return list(Office.objects.filter(active=True).order_by("order", "name"))
    ids = list(Membership.objects.filter(user=user, office__active=True).values_list("office_id", flat=True))
    if not ids:
        return [default_office()]  # utente senza assegnazioni: ufficio principale
    return list(Office.objects.filter(pk__in=ids).order_by("order", "name"))


def user_role_in(user, office):
    """Ruolo dell'utente in un ufficio (None = nessun accesso)."""
    from .models import Membership
    if user.is_superuser:
        return "manager"
    m = Membership.objects.filter(user=user, office=office).only("role").first()
    if m:
        return m.role
    if not Membership.objects.filter(user=user).exists():
        prof = getattr(user, "profile", None)
        return prof.role if prof else "technician"
    return None


class OfficeMiddleware:
    """Sceglie l'ufficio corrente per la richiesta (sessione, altrimenti il primo dell'utente)."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        office = None
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated:
            offices = user_offices(user)
            wanted = request.session.get("office_id")
            office = next((o for o in offices if o.pk == wanted), None) or (offices[0] if offices else None)
            if office and request.session.get("office_id") != office.pk:
                request.session["office_id"] = office.pk
            request.office = office
            request.user_offices = offices
            user._office = office
        token = _current.set(office)
        try:
            return self.get_response(request)
        finally:
            _current.reset(token)
