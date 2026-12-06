"""Registrazione degli eventi della timeline (catena di hash per progetto)."""
from django.db import transaction
from django.utils import timezone
from django.utils.functional import Promise
from django.utils.translation import gettext

from .models import AuditEvent, Project
from .utils import display_name


def chain_key_for(project):
    return f"p{project.pk}" if project else "global"


def _plain(value):
    """Testi tradotti «pigri» → stringhe normali, perché finiscono nel JSON e nell'impronta."""
    if isinstance(value, Promise):
        return str(value)
    if isinstance(value, dict):
        return {_plain(k): _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    return value


def record(project, user, action, message, task=None, data=None, chain=None, label=None):
    """Registra un evento. 'chain'/'label' servono per oggetti che non sono progetti (es. contratti: chain="c12")."""
    with transaction.atomic():
        if project is not None and project.pk:
            # serializza le scritture sullo stesso progetto (PostgreSQL)
            Project.objects.select_for_update().filter(pk=project.pk).first()
        key = chain or chain_key_for(project)
        last = AuditEvent.objects.filter(chain_key=key).order_by("-id").only("hash").first()
        ev = AuditEvent(
            project=project if project is not None and project.pk else None,
            project_label=(label or (str(project) if project else ""))[:250],
            task=task if task is not None and task.pk else None,
            task_label=task.title[:250] if task else "",
            user=user if user and user.pk else None,
            user_label=display_name(user, "sistema"),
            action=action,
            message=str(message),
            data=_plain(data or {}),
            created_at=timezone.now(),
            chain_key=key,
            prev_hash=last.hash if last else "",
        )
        ev.hash = ev.compute_hash()
        ev.save()
        return ev


# --- descrizione delle modifiche ------------------------------------------------
def _fmt(value):
    if value is None or value == "":
        return "—"
    if hasattr(value, "strftime"):
        return value.strftime("%d/%m/%Y")
    if hasattr(value, "get_full_name"):
        return display_name(value, "sistema")
    return str(value)


def snapshot(obj, fields):
    out = {}
    for f in fields:
        field = obj._meta.get_field(f)
        if field.many_to_many:
            out[f] = sorted(_fmt(x) for x in getattr(obj, f).all()) if obj.pk else []
        elif field.choices:
            out[f] = dict(field.flatchoices).get(getattr(obj, f), getattr(obj, f))
        elif field.is_relation:
            out[f] = _fmt(getattr(obj, f))
        else:
            out[f] = _fmt(getattr(obj, f))
    return out


def diff(obj, before, fields):
    after = snapshot(obj, fields)
    changes = []
    for f in fields:
        if before.get(f) != after.get(f):
            label = str(obj._meta.get_field(f).verbose_name)
            b, a = before.get(f), after.get(f)
            if isinstance(a, list):
                b, a = ", ".join(b) or "—", ", ".join(a) or "—"
            changes.append({"campo": label, "prima": str(b), "dopo": str(a)})
    return changes


def changes_text(changes):
    return "; ".join(f"{c['campo']}: {c['prima']} → {c['dopo']}" for c in changes)


# --- oggetti con una propria timeline (contratti, fornitori, modifiche, conoscenza, manutenzioni) ---
def log(obj, user, action, message, data=None):
    """Registra un evento nella timeline di un oggetto che usa AuditTrailMixin."""
    return record(obj.audit_project, user, action, message, data=data, chain=obj.audit_chain, label=obj.audit_label)


class ChangeTracker:
    """Fotografa i campi di un oggetto prima della modifica e, dopo il salvataggio, dice cosa è cambiato.

        tracker = ChangeTracker(obj, FIELDS)
        ... form.save() ...
        changes = tracker.changes(obj)

    Per un oggetto nuovo (senza pk) non c'è nulla da confrontare: `is_new` è vero e `changes()` è vuoto.
    """

    def __init__(self, obj, fields):
        self.fields = fields
        self.is_new = obj.pk is None
        self.before = None if self.is_new else snapshot(obj, fields)

    def changes(self, obj):
        return [] if self.is_new else diff(obj, self.before, self.fields)

    def log_update(self, obj, user, extra=()):
        """Per gli oggetti con AuditTrailMixin: registra «Modificato: …» se è cambiato qualcosa."""
        changes = self.changes(obj) + list(extra)
        if changes:
            log(obj, user, "updated", gettext("Modificato: ") + changes_text(changes), {"modifiche": changes})
        return changes


PROJECT_FIELDS = ["title", "code", "area", "entities", "description", "owner", "members", "status", "priority",
                  "start_date", "due_date", "recurrence"]
TASK_FIELDS = ["title", "assignee", "status", "priority", "due_date", "description", "recurrence"]
