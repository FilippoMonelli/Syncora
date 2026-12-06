"""Logica comune: completamenti, ricorrenze, dipendenze."""
from django.db import transaction
from django.utils.translation import gettext

from . import audit
from .models import Project, Recurrence, Task, shift_date
from .notifications import notify_generic


def _kind(obj):
    return "progetto" if isinstance(obj, Project) else gettext("attività")


def _project_of(obj):
    return obj if isinstance(obj, Project) else obj.project


def _responsible(obj):
    return obj.owner if isinstance(obj, Project) else obj.assignee


# --- Dipendenze -----------------------------------------------------------------
def dependency_choices(exclude=None):
    """Opzioni per il campo 'Inizia dopo': progetti e attività non completati (più quelli già scelti)."""
    projects = Project.objects.exclude(status=Project.Status.CANCELLED).order_by("title")
    tasks = Task.objects.select_related("project").exclude(project__status=Project.Status.CANCELLED).order_by("project__title", "title")
    # un progetto non dipende da sé né dalle proprie attività; un'attività non dipende da sé né dal suo progetto
    own_project = exclude.pk if isinstance(exclude, Project) else (exclude.project_id if isinstance(exclude, Task) else None)
    p_opts = [(f"p:{p.pk}", str(p)) for p in projects if p.pk != own_project]
    t_opts = [(f"t:{t.pk}", f"{t.title} — {t.project.title}") for t in tasks
              if not (isinstance(exclude, Task) and t.pk == exclude.pk)
              and not (isinstance(exclude, Project) and t.project_id == exclude.pk)]
    return [(gettext("Progetti"), p_opts), (gettext("Attività"), t_opts)]


def current_dependency_values(obj):
    if not obj.pk:
        return []
    return [f"p:{p.pk}" for p in obj.depends_on_projects.all()] + [f"t:{t.pk}" for t in obj.depends_on_tasks.all()]


def _parse(values):
    pids, tids = [], []
    for v in values or []:
        kind, _, pk = v.partition(":")
        if pk.isdigit():
            (pids if kind == "p" else tids).append(int(pk))
    return pids, tids


def _node(obj):
    return ("p" if isinstance(obj, Project) else "t", obj.pk)


def creates_cycle(obj, pids, tids):
    """True se 'obj' finirebbe per dipendere (anche indirettamente) da se stesso."""
    if not obj.pk:
        return False
    target = _node(obj)
    stack = [("p", i) for i in pids] + [("t", i) for i in tids]
    seen = set()
    while stack:
        node = stack.pop()
        if node == target:
            return True
        if node in seen:
            continue
        seen.add(node)
        model = Project if node[0] == "p" else Task
        item = model.objects.filter(pk=node[1]).first()
        if not item:
            continue
        stack += [("p", p) for p in item.depends_on_projects.values_list("pk", flat=True)]
        stack += [("t", t) for t in item.depends_on_tasks.values_list("pk", flat=True)]
    return False


def set_dependencies(obj, values, user):
    pids, tids = _parse(values)
    before = sorted(str(x) for x in obj.dependencies())
    obj.depends_on_projects.set(Project.objects.filter(pk__in=pids))
    obj.depends_on_tasks.set(Task.objects.filter(pk__in=tids))
    after_objs = obj.dependencies()
    after = sorted(str(x) for x in after_objs)
    if before != after:
        audit.record(_project_of(obj), user, "dependencies",
                     gettext("Dipendenze di «{obj}»: ").format(obj=obj) + (", ".join(after) if after else "nessuna"),
                     task=obj if isinstance(obj, Task) else None,
                     data={"prima": before, "dopo": after})
    apply_waiting(obj, user)


def apply_waiting(obj, user):
    """Un progetto 'da avviare' con dipendenze aperte va 'in attesa' in automatico."""
    if not isinstance(obj, Project):
        return
    blockers = obj.blockers()
    if blockers and obj.status == Project.Status.PLANNED:
        obj.status = Project.Status.ON_HOLD
        obj.waiting_dependencies = True
        obj.save(update_fields=["status", "waiting_dependencies", "completed_at", "updated_at"])
        audit.record(obj, user, "status", gettext("In attesa: dipende da {join}").format(join=', '.join(str(b) for b in blockers)),
                     data={"stato": gettext("In attesa"), "automatico": True})
    elif not blockers and obj.waiting_dependencies:
        obj.waiting_dependencies = False
        if obj.status == Project.Status.ON_HOLD:
            obj.status = Project.Status.PLANNED
        obj.save(update_fields=["status", "waiting_dependencies", "completed_at", "updated_at"])


def _unblock_dependents(done_obj, user):
    dependents = list(done_obj.dependent_projects.all()) + list(done_obj.dependent_tasks.select_related("project"))
    for dep in dependents:
        if dep.is_done or dep.blockers():
            continue
        was_waiting = isinstance(dep, Project) and dep.waiting_dependencies
        apply_waiting(dep, user)
        audit.record(_project_of(dep), user, "unblocked",
                     gettext("«{dep}» può partire: completato «{done_obj}»").format(dep=dep, done_obj=done_obj) + (gettext(" (stato → Da avviare)") if was_waiting else ""),
                     task=dep if isinstance(dep, Task) else None)
        person = _responsible(dep)
        if person:
            transaction.on_commit(lambda d=dep, p=person: notify_generic(
                p, gettext("Può partire: {d}").format(d=d),
                gettext("È stato completato «{done_obj}», da cui dipendeva {kind} «{d}». Ora si può iniziare.").format(done_obj=done_obj, kind=_kind(d), d=d),
                d.get_absolute_url(), by_user=user))


# --- Ricorrenze -----------------------------------------------------------------
def _spawn_next(obj, user):
    if not obj.recurrence or obj.next_created:
        return None
    rec = obj.recurrence
    if isinstance(obj, Task):
        new = Task.objects.create(
            project=obj.project, title=obj.title, description=obj.description, assignee=obj.assignee,
            priority=obj.priority, due_date=shift_date(obj.due_date, rec), recurrence=rec,
            previous_occurrence=obj, created_by=user,
        )
    else:
        new = Project.objects.create(
            title=obj.title, code="", area=obj.area, description=obj.description, owner=obj.owner,
            priority=obj.priority, start_date=shift_date(obj.start_date, rec), due_date=shift_date(obj.due_date, rec),
            recurrence=rec, previous_occurrence=obj, created_by=user, status=Project.Status.PLANNED,
        )
        new.members.set(obj.members.all())
        for t in obj.tasks.all():
            Task.objects.create(project=new, title=t.title, description=t.description, assignee=t.assignee,
                                priority=t.priority, due_date=shift_date(t.due_date, rec), created_by=user)
        audit.record(new, user, "created",
                     gettext("Progetto creato come nuova occorrenza di «{obj}» ({Recurrence})").format(obj=obj, Recurrence=Recurrence(rec).label.lower()),
                     data={"occorrenza_precedente": obj.pk})
    obj.next_created = True
    obj.save(update_fields=["next_created"])
    when = new.due_date.strftime("%d/%m/%Y") if new.due_date else gettext("senza scadenza")
    audit.record(_project_of(obj), user, "recurrence",
                 gettext("Creata la prossima occorrenza di «{obj}» (scadenza {when})").format(obj=obj, when=when),
                 task=obj if isinstance(obj, Task) else None, data={"nuovo_id": new.pk})
    person = _responsible(new)
    if person:
        transaction.on_commit(lambda: notify_generic(
            person, gettext("Nuova scadenza: {new}").format(new=new),
            gettext("È stata creata la nuova occorrenza di {kind} «{new}», con scadenza {when}.").format(kind=_kind(new), new=new, when=when),
            new.get_absolute_url(), by_user=user))
    return new


def status_changed(obj, old_status, user):
    """Da chiamare dopo ogni cambio di stato di un progetto o di un'attività."""
    if obj.status == old_status:
        return
    if obj.is_done:
        _spawn_next(obj, user)
        _unblock_dependents(obj, user)
