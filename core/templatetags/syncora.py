import hashlib

from django import template
from django.utils import timezone
from django.utils.html import format_html
from django.utils.formats import date_format
from django.utils.translation import gettext

from core.utils import display_name as _display_name

register = template.Library()

AVATAR_COLORS = ["#2f6f73", "#7a4f9a", "#b3592f", "#3f6fb0", "#8a7a2a", "#a2456b", "#4f7f3a", "#5c5f9e"]


@register.filter
def display_name(user):
    return _display_name(user)


@register.simple_tag
def avatar(user, size="md"):
    if not user:
        return format_html(gettext('<span class="avatar avatar-{} avatar-empty" title="Non assegnato">?</span>'), size)
    name = _display_name(user)
    parts = [p for p in name.replace(".", " ").split() if p]
    initials = "".join(p[0] for p in parts[:2]).upper() or "?"
    color = AVATAR_COLORS[int(hashlib.md5(user.username.encode()).hexdigest(), 16) % len(AVATAR_COLORS)]
    return format_html('<span class="avatar avatar-{}" style="--av:{}" title="{}">{}</span>', size, color, name, initials)


@register.simple_tag
def due(date_value, done=False):
    """Etichetta scadenza: 'oggi', 'tra 3 g', 'in ritardo di 2 g'. `done` accetta anche lo stato ("done")."""
    done = done is True or done == "done"
    if not date_value:
        return format_html(gettext('<span class="due due-none">nessuna scadenza</span>'))
    days = (date_value - timezone.localdate()).days
    full = date_value.strftime("%d/%m/%Y")
    if done:
        return format_html('<span class="due due-done" title="{}">{}</span>', full, date_value.strftime("%d/%m"))
    if days < 0:
        cls, text = "due-late", gettext("in ritardo di {days} g").format(days=-days) if days < -1 else gettext("scaduto ieri")
    elif days == 0:
        cls, text = "due-today", "oggi"
    elif days == 1:
        cls, text = "due-soon", "domani"
    elif days <= 7:
        cls, text = "due-soon", gettext("tra {days} g").format(days=days)
    else:
        cls, text = "due-later", date_value.strftime("%d/%m/%Y") if date_value.year != timezone.localdate().year else _short(date_value)
    return format_html('<span class="due {}" title="{}">{}</span>', cls, full, text)


def _short(d):
    return f"{d.day} {date_format(d, 'M').lower()}"  # 13 dic / 13 dec


@register.filter
def short_date(d):
    return _short(d) if d else ""


@register.filter
def get_item(d, key):
    return d.get(key) if d else None


@register.filter
def pct(done, total):
    try:
        return round(int(done) * 100 / int(total)) if int(total) else 0
    except (TypeError, ValueError):
        return 0


@register.filter
def file_icon(ext):
    return {
        "pdf": "PDF", "doc": "DOC", "docx": "DOC", "odt": "DOC",
        "xls": "XLS", "xlsx": "XLS", "ods": "XLS", "csv": "CSV",
        "png": "IMG", "jpg": "IMG", "jpeg": "IMG", "gif": "IMG", "svg": "IMG",
        "zip": "ZIP", "7z": "ZIP", "rar": "ZIP",
        "txt": "TXT", "md": "TXT", "log": "TXT",
        "ppt": "PPT", "pptx": "PPT", "odp": "PPT",
    }.get(ext, (ext or "file")[:4].upper())


@register.filter
def hours(value):
    from ..utils import fmt_hours
    return fmt_hours(value)


@register.filter
def mentions(text):
    """Evidenzia le @menzioni (il testo viene comunque reso sicuro)."""
    import re
    from django.utils.html import escape
    from django.utils.safestring import mark_safe
    safe = escape(text or "")
    return mark_safe(re.sub(r"(?<![\w@])@([\w.\-]+)", r'<span class="mention">@\1</span>', safe))
