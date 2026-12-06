"""Piccoli strumenti condivisi da viste, PDF, importazioni e notifiche.

Qui va tutto ciò che prima era ricopiato in più moduli: il nome da mostrare di un utente,
i nomi dei mesi, la normalizzazione del testo, l'impronta SHA-256 di un file, il redirect
sicuro verso `next` e i filtri ricorrenti degli elenchi.
"""
import hashlib
import re
import unicodedata
from decimal import Decimal

from django.utils.http import url_has_allowed_host_and_scheme

MESI = ["gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno", "luglio", "agosto",
        "settembre", "ottobre", "novembre", "dicembre"]


# --- Utenti --------------------------------------------------------------------------
def display_name(user, empty="—"):
    """Nome e cognome, altrimenti il nome utente; `empty` se non c'è nessuno."""
    if not user:
        return empty
    return user.get_full_name() or user.username


def name_from_row(row, prefix, empty=""):
    """Nome da una riga di .values(): name_from_row(r, "user") legge user__first_name, user__last_name, user__username."""
    full = f"{row.get(prefix + '__first_name') or ''} {row.get(prefix + '__last_name') or ''}".strip()
    return full or row.get(prefix + "__username") or empty


def fmt_hours(value):
    """2.5 → '2 h 30'; 3 → '3 h'; None → '0 h'."""
    if value is None:
        return "0 h"
    total_min = int(round(Decimal(value) * 60))
    h, m = divmod(total_min, 60)
    return f"{h} h {m:02d}" if m else f"{h} h"


# --- Testo ---------------------------------------------------------------------------
def normalize(s):
    """Minuscole senza accenti né punteggiatura, spazi singoli: per confrontare intestazioni e nomi."""
    s = unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


# --- File ----------------------------------------------------------------------------
def sha256_of(fileobj, chunk_size=1024 * 1024):
    """Impronta SHA-256 di un file aperto (o di un file caricato in Django), senza perderne la posizione."""
    h = hashlib.sha256()
    if hasattr(fileobj, "chunks"):
        fileobj.seek(0)
        for chunk in fileobj.chunks():
            h.update(chunk)
        fileobj.seek(0)
    else:
        for chunk in iter(lambda: fileobj.read(chunk_size), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_path(path):
    with open(path, "rb") as f:
        return sha256_of(f)


# --- Richieste -----------------------------------------------------------------------
def is_fetch(request):
    """Richiesta fatta da JavaScript (fetch con l'intestazione X-Requested-With: fetch)."""
    return request.headers.get("x-requested-with") == "fetch"


def safe_next(request, default):
    """Indirizzo `next` del modulo solo se resta su questo sito, altrimenti `default`.

    Evita i redirect aperti (es. next=https://altro-sito o //altro-sito)."""
    nxt = request.POST.get("next") or request.GET.get("next") or ""
    if nxt.startswith("/") and not nxt.startswith("//") and url_has_allowed_host_and_scheme(
            nxt, {request.get_host()}, require_https=request.is_secure()):
        return nxt
    return default


# --- Elenchi -------------------------------------------------------------------------
def distinct_values(queryset, field):
    """Valori distinti e non vuoti di un campo, in ordine: per i suggerimenti (datalist) e i filtri."""
    return queryset.exclude(**{field: ""}).values_list(field, flat=True).distinct().order_by(field)


def filter_by_entity(queryset, ente):
    """Filtra per ente (Comune) se `ente` è un id. Usa una sottoquery per non duplicare le righe."""
    if not str(ente).isdigit():
        return queryset
    model = queryset.model
    return queryset.filter(pk__in=model._base_manager.filter(entities__pk=int(ente)).values("pk"))
