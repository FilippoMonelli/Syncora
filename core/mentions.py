"""@menzioni nei commenti e nel diario."""
import re

from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils.translation import gettext

from .notifications import notify_generic
from .utils import display_name

MENTION_RE = re.compile(r"(?<![\w@])@([\w.\-]+)")


def find_mentioned(text):
    """Utenti citati con @username (o @nome.cognome)."""
    User = get_user_model()
    found = {}
    for raw in MENTION_RE.findall(text or ""):
        name = raw.rstrip(".-")
        user = User.objects.filter(username__iexact=name, is_active=True).first()
        if not user and "." in name:
            first, _, last = name.partition(".")
            qs = User.objects.filter(first_name__iexact=first, last_name__iexact=last.replace(".", " "), is_active=True)
            user = qs.first() if qs.count() == 1 else None
        if user:
            found[user.pk] = user
    return list(found.values())


def notify_mentions(text, author, where, url):
    """Manda una mail a chi è stato menzionato (tranne l'autore)."""
    users = [u for u in find_mentioned(text) if u != author]
    name = display_name(author, gettext("Qualcuno"))
    excerpt = text if len(text) <= 600 else text[:600] + "…"
    for u in users:
        transaction.on_commit(lambda u=u: notify_generic(
            u, gettext("{name} ti ha menzionato in {where}").format(name=name, where=where), gettext("{name} ha scritto in {where}:\n\n{excerpt}").format(name=name, where=where, excerpt=excerpt), url, by_user=author))
    return users
