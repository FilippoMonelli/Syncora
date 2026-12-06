import base64
from datetime import timedelta
from itertools import groupby

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.db import connection, transaction
from django.db.models import Count, F, Q, Sum
from django.http import HttpResponseBadRequest, HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.translation import gettext
from django.views.decorators.http import require_POST

from . import audit, importer, services
from .forms import (
    AttachmentForm, GeneralSettingsForm, ImportUploadForm, LdapSettingsForm, LogEntryForm,
    MailSettingsForm, ProfileForm, ProjectForm, QuickTaskForm, TaskForm, VerifyForm,
)
from .models import (
    Attachment, AuditEvent, Entity, ExportRecord, LogEntry, Profile, Project, SiteConfig, Task,
)
from .models import Comment, TimeEntry
from .notifications import notify_project_owner, notify_task_assigned
from .roles import can, can_edit_project, can_edit_task, forbid, superuser_required
from .views_work import mention_users
from .pdf import pdf_response
from .utils import display_name, filter_by_entity, fmt_hours, is_fetch, name_from_row, safe_next, sha256_of

User = get_user_model()



def _can_manage(user, obj_owner):
    """Il responsabile (o chi ha scritto/caricato l'oggetto) oppure chi può modificare tutto."""
    return can(user, "projects.edit_all") or obj_owner == user


# --- Health check (per Docker / Kubernetes) -----------------------------------
def healthz(request):
    try:
        with connection.cursor() as c:
            c.execute("SELECT 1")
        return JsonResponse({"status": "ok"})
    except Exception as e:
        return JsonResponse({"status": "error", "detail": str(e)}, status=503)


# --- Dashboard ------------------------------------------------------------------
@login_required
def dashboard(request):
    today = timezone.localdate()
    week = today + timedelta(days=7)
    open_projects = Project.objects.filter(status__in=Project.OPEN_STATUSES)
    my_tasks = (
        Task.objects.filter(assignee=request.user, project__status__in=Project.OPEN_STATUSES)
        .exclude(status=Task.Status.DONE)
        .select_related("project")
        .order_by("due_date", "-priority")
    )
    overdue_projects = open_projects.filter(due_date__lt=today).select_related("owner").order_by("due_date")
    upcoming = (
        open_projects.filter(due_date__gte=today, due_date__lte=today + timedelta(days=21))
        .select_related("owner")
        .order_by("due_date")
    )
    recent = (
        LogEntry.objects.exclude(kind=LogEntry.Kind.SYSTEM)
        .select_related("project", "author")
        .order_by("-created_at")[:8]
    )
    stats = {
        "open": open_projects.count(),
        "active": open_projects.filter(status=Project.Status.ACTIVE).count(),
        "overdue": overdue_projects.count(),
        "this_week": open_projects.filter(due_date__gte=today, due_date__lte=week).count(),
        "my_tasks": my_tasks.count(),
        "my_overdue": my_tasks.filter(due_date__lt=today).count(),
    }
    return render(request, "core/dashboard.html", {
        "stats": stats,
        "my_tasks": my_tasks[:10],
        "overdue_projects": overdue_projects[:8],
        "upcoming": upcoming[:10],
        "recent": recent,
        "today": today,
    })


# --- Progetti -------------------------------------------------------------------
def _annotated_projects():
    return Project.objects.select_related("owner").annotate(
        n_tasks=Count("tasks", distinct=True),
        n_done=Count("tasks", filter=Q(tasks__status=Task.Status.DONE), distinct=True),
    )


@login_required
def project_list(request):
    view = request.GET.get("view") or request.session.get("project_view", "list")
    if view not in ("list", "board"):
        view = "list"
    request.session["project_view"] = view

    q = request.GET.get("q", "").strip()
    status = request.GET.get("status", "open")
    owner = request.GET.get("owner", "")
    area = request.GET.get("area", "")
    ente = request.GET.get("ente", "")
    sort = request.GET.get("sort", "due")

    qs = _annotated_projects().prefetch_related("entities")
    qs = filter_by_entity(qs, ente)
    if q:
        qs = qs.filter(Q(title__icontains=q) | Q(code__icontains=q) | Q(description__icontains=q) | Q(area__icontains=q))
    if owner == "me":
        mine = Project.objects.filter(
            Q(owner=request.user) | Q(members=request.user) | Q(tasks__assignee=request.user)
        ).values("pk")
        qs = qs.filter(pk__in=mine)
    elif owner == "none":
        qs = qs.filter(owner__isnull=True)
    elif owner.isdigit():
        qs = qs.filter(owner_id=int(owner))
    if area:
        qs = qs.filter(area=area)

    today = timezone.localdate()
    if status == "open":
        if view == "board":
            # nella bacheca teniamo visibili anche i completati dell'ultimo mese
            qs = qs.filter(Q(status__in=Project.OPEN_STATUSES) | Q(
                status=Project.Status.DONE, completed_at__gte=timezone.now() - timedelta(days=30)))
        else:
            qs = qs.filter(status__in=Project.OPEN_STATUSES)
    elif status == "overdue":
        qs = qs.filter(status__in=Project.OPEN_STATUSES, due_date__lt=today)
    elif status in Project.Status.values:
        qs = qs.filter(status=status)

    if sort == "title":
        qs = qs.order_by("title")
    elif sort == "priority":
        qs = qs.order_by("-priority", F("due_date").asc(nulls_last=True))
    elif sort == "updated":
        qs = qs.order_by("-updated_at")
    else:
        sort = "due"
        qs = qs.order_by(F("due_date").asc(nulls_last=True), "-priority")

    columns = []
    if view == "board":
        items = list(qs)
        for s in [Project.Status.PLANNED, Project.Status.ACTIVE, Project.Status.ON_HOLD, Project.Status.DONE]:
            columns.append({"status": s.value, "label": s.label, "items": [p for p in items if p.status == s]})

    owners = User.objects.filter(owned_projects__in=Project.objects.all()).distinct().order_by("first_name", "last_name")
    return render(request, "core/project_list.html", {
        "projects": qs if view == "list" else None,
        "columns": columns,
        "view": view,
        "q": q, "status": status, "owner": owner, "area": area, "sort": sort,
        "areas": Project.known_areas(), "owners": owners, "ente": ente,
        "entities": Entity.objects.filter(active=True),
        "statuses": Project.Status.choices,
    })


@login_required
def project_create(request):
    form = ProjectForm(request.POST or None, initial={"owner": request.user, "start_date": timezone.localdate()})
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            project = form.save(commit=False)
            project.created_by = request.user
            project.save()
            form.save_m2m()
            snap = audit.snapshot(project, audit.PROJECT_FIELDS)
            audit.record(project, request.user, "created", gettext("Progetto creato: «{title}»").format(title=project.title),
                         data={k: v for k, v in snap.items() if v not in ("—", [], "")})
            services.set_dependencies(project, form.cleaned_data.get("depends_on"), request.user)
        if project.owner:
            transaction.on_commit(lambda: notify_project_owner(project, request.user))
        messages.success(request, gettext("Progetto creato."))
        return redirect(project)
    from .models import ProjectTemplate
    return render(request, "core/project_form.html", {"form": form, "areas": Project.known_areas(),
                                                      "templates": ProjectTemplate.objects.order_by("name")})


@login_required
def project_edit(request, pk):
    project = get_object_or_404(Project, pk=pk)
    if not can_edit_project(request.user, project):
        return forbid(request, gettext("Puoi modificare solo i progetti in cui sei coinvolto."))
    before = audit.snapshot(project, audit.PROJECT_FIELDS)
    old_owner, old_status = project.owner_id, project.status
    form = ProjectForm(request.POST or None, instance=project)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            project = form.save()
            changes = audit.diff(project, before, audit.PROJECT_FIELDS)
            if changes:
                audit.record(project, request.user, "updated", gettext("Modificato: ") + audit.changes_text(changes),
                             data={"modifiche": changes})
            services.set_dependencies(project, form.cleaned_data.get("depends_on"), request.user)
            services.status_changed(project, old_status, request.user)
        if project.owner_id and project.owner_id != old_owner:
            transaction.on_commit(lambda: notify_project_owner(project, request.user))
        messages.success(request, gettext("Progetto aggiornato."))
        return redirect(project)
    return render(request, "core/project_form.html", {"form": form, "project": project, "areas": Project.known_areas()})


@login_required
@require_POST
def project_delete(request, pk):
    project = get_object_or_404(Project, pk=pk)
    if not _can_manage(request.user, project.owner):
        return HttpResponseForbidden(gettext("Solo il responsabile o un amministratore può eliminare il progetto."))
    audit.record(project, request.user, "deleted", gettext("Progetto eliminato: «{title}»").format(title=project.title),
                 data=audit.snapshot(project, audit.PROJECT_FIELDS))
    title = project.title
    project.delete()
    messages.success(request, gettext("Progetto «{title}» eliminato. La sua timeline resta registrata.").format(title=title))
    return redirect("project_list")


@login_required
@require_POST
def project_bulk_delete(request):
    ids = [int(x) for x in request.POST.getlist("ids") if x.isdigit()]
    deleted, denied = [], []
    with transaction.atomic():
        for project in Project.objects.filter(pk__in=ids).select_related("owner"):
            if not _can_manage(request.user, project.owner):
                denied.append(project.title)
                continue
            audit.record(project, request.user, "deleted", gettext("Progetto eliminato: «{title}» (eliminazione multipla)").format(title=project.title),
                         data=audit.snapshot(project, audit.PROJECT_FIELDS))
            deleted.append(project.title)
            project.delete()
    if deleted:
        messages.success(request, gettext("Eliminati {deleted} progetti. La loro timeline resta registrata.").format(deleted=len(deleted))
                         if len(deleted) > 1 else gettext("Progetto «{deleted}» eliminato. La sua timeline resta registrata.").format(deleted=deleted[0]))
    if denied:
        messages.warning(request, gettext("{n} progetti non eliminati: solo il responsabile o un amministratore può farlo ({names}).").format(
                         n=len(denied), names=", ".join(denied[:5]) + ("…" if len(denied) > 5 else "")))
    if not ids:
        messages.info(request, gettext("Nessun progetto selezionato."))
    return redirect(safe_next(request, "project_list"))


@login_required
@require_POST
def project_set_status(request, pk):
    project = get_object_or_404(Project, pk=pk)
    if not can_edit_project(request.user, project):
        if is_fetch(request):
            return JsonResponse({"ok": False}, status=403)
        return forbid(request, gettext("Puoi cambiare lo stato solo dei progetti in cui sei coinvolto."))
    status = request.POST.get("status")
    if status not in Project.Status.values:
        return JsonResponse({"ok": False}, status=400)
    if status != project.status:
        old = project.status
        old_label = project.get_status_display()
        with transaction.atomic():
            project.status = status
            project.waiting_dependencies = False
            project.save()
            audit.record(project, request.user, "status", gettext("Stato: {old_label} → {get_status_display}").format(old_label=old_label, get_status_display=project.get_status_display()),
                         data={"prima": old_label, "dopo": project.get_status_display()})
            services.status_changed(project, old, request.user)
    if is_fetch(request):
        return JsonResponse({"ok": True, "label": project.get_status_display()})
    return redirect(safe_next(request, project.get_absolute_url()))


@login_required
def project_detail(request, pk):
    project = get_object_or_404(Project.objects.select_related("owner"), pk=pk)
    tasks = list(project.tasks.select_related("assignee").prefetch_related("depends_on_tasks", "depends_on_projects"))
    for t in tasks:
        t.open_blockers = t.blockers() if t.status != Task.Status.DONE else []
    log = project.log_entries.exclude(kind=LogEntry.Kind.SYSTEM).select_related("author")
    entries = TimeEntry.objects.filter(task__project=project)
    hours_total = entries.aggregate(s=Sum("hours"))["s"]
    hours_by_person = [{"name": name_from_row(r, "user"),
                        "h": fmt_hours(r["h"])}
                       for r in entries.values("user__first_name", "user__last_name", "user__username")
                       .annotate(h=Sum("hours")).order_by("-h")]
    hours_per_task = dict(entries.values_list("task").annotate(h=Sum("hours")))
    comments_per_task = dict(Comment.objects.filter(task__project=project).values_list("task").annotate(n=Count("id")))
    task_stats = {t.pk: {"h": fmt_hours(hours_per_task[t.pk]) if t.pk in hours_per_task else "",
                         "c": comments_per_task.get(t.pk, 0)} for t in tasks}
    for t in tasks:
        t.stats = task_stats[t.pk]
    dependents = list(project.dependent_projects.all()) + list(project.dependent_tasks.select_related("project"))
    return render(request, "core/project_detail.html", {
        "project": project,
        "tasks_open": [t for t in tasks if t.status != Task.Status.DONE],
        "tasks_done": [t for t in tasks if t.status == Task.Status.DONE],
        "log": log,
        "dependencies": project.dependencies(),
        "blockers": project.blockers() if project.is_open else [],
        "dependents": dependents,
        "attachments": project.attachments.select_related("uploaded_by"),
        "task_form": QuickTaskForm(),
        "log_form": LogEntryForm(),
        "attachment_form": AttachmentForm(),
        "can_manage": _can_manage(request.user, project.owner),
        "can_edit": can_edit_project(request.user, project),
        "statuses": Project.Status.choices,
        "n_events": AuditEvent.objects.filter(chain_key=audit.chain_key_for(project)).count(),
        "hours_total": hours_total,
        "hours_by_person": hours_by_person,
        "mention_users": mention_users(),
        "task_stats": task_stats,
    })


# --- Attività -------------------------------------------------------------------
@login_required
@require_POST
def task_add(request, pk):
    project = get_object_or_404(Project, pk=pk)
    if not can_edit_project(request.user, project):
        return forbid(request, gettext("Puoi aggiungere attività solo ai progetti in cui sei coinvolto."))
    form = QuickTaskForm(request.POST)
    if form.is_valid():
        task = form.save(commit=False)
        task.project = project
        task.created_by = request.user
        task.save()
        audit.record(project, request.user, "task_created",
                     gettext("Nuova attività «{title}»").format(title=task.title)
                     + (gettext(", assegnata a {display_name}").format(display_name=display_name(task.assignee)) if task.assignee else "")
                     + (gettext(", scadenza {due_date:%d/%m/%Y}").format(due_date=task.due_date) if task.due_date else ""), task=task)
        if task.assignee:
            project.members.add(task.assignee)
            transaction.on_commit(lambda: notify_task_assigned(task, request.user))
        messages.success(request, gettext("Attività aggiunta."))
    else:
        messages.error(request, gettext("Controlla i dati dell'attività."))
    return redirect(project.get_absolute_url() + "#attivita")


@login_required
def task_edit(request, pk):
    task = get_object_or_404(Task.objects.select_related("project"), pk=pk)
    if not can_edit_task(request.user, task):
        return forbid(request)
    before = audit.snapshot(task, audit.TASK_FIELDS)
    old_assignee, old_status = task.assignee_id, task.status
    form = TaskForm(request.POST or None, instance=task)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            task = form.save()
            changes = audit.diff(task, before, audit.TASK_FIELDS)
            if changes:
                audit.record(task.project, request.user, "task_updated",
                             gettext("Attività «{title}» modificata: ").format(title=task.title) + audit.changes_text(changes),
                             task=task, data={"modifiche": changes})
            services.set_dependencies(task, form.cleaned_data.get("depends_on"), request.user)
            services.status_changed(task, old_status, request.user)
        if task.assignee_id and task.assignee_id != old_assignee:
            task.project.members.add(task.assignee)
            transaction.on_commit(lambda: notify_task_assigned(task, request.user))
        messages.success(request, gettext("Attività aggiornata."))
        return redirect(task.get_absolute_url())
    return render(request, "core/task_form.html", {
        "form": form, "task": task, "project": task.project,
        "blockers": task.blockers() if task.status != Task.Status.DONE else [],
    })


@login_required
@require_POST
def task_toggle(request, pk):
    task = get_object_or_404(Task.objects.select_related("project"), pk=pk)
    if not can_edit_task(request.user, task):
        return forbid(request)
    old = task.status
    with transaction.atomic():
        task.status = Task.Status.TODO if task.status == Task.Status.DONE else Task.Status.DONE
        task.save()
        audit.record(task.project, request.user, "task_done" if task.status == Task.Status.DONE else "task_reopened",
                     (gettext("Completata l'attività «{title}»").format(title=task.title) if task.status == Task.Status.DONE
                      else gettext("Riaperta l'attività «{title}»").format(title=task.title)), task=task)
        services.status_changed(task, old, request.user)
    if is_fetch(request):
        return JsonResponse({"ok": True, "done": task.status == Task.Status.DONE, "progress": task.project.progress})
    return redirect(safe_next(request, task.project.get_absolute_url() + "#attivita"))


@login_required
@require_POST
def task_delete(request, pk):
    task = get_object_or_404(Task, pk=pk)
    project = task.project
    if not can_edit_project(request.user, project):
        return forbid(request)
    audit.record(project, request.user, "task_deleted", gettext("Eliminata l'attività «{title}»").format(title=task.title), task=task,
                 data=audit.snapshot(task, audit.TASK_FIELDS))
    task.delete()
    messages.success(request, gettext("Attività eliminata."))
    return redirect(project.get_absolute_url() + "#attivita")


@login_required
def my_tasks(request):
    today = timezone.localdate()
    show_done = request.GET.get("fatte") == "1"
    qs = Task.objects.filter(assignee=request.user).select_related("project")
    if not show_done:
        qs = qs.exclude(status=Task.Status.DONE)
    groups = [
        (gettext("In ritardo"), "late", [t for t in qs if t.is_overdue]),
        (gettext("Entro 7 giorni"), "soon", [t for t in qs if not t.is_overdue and t.due_date and t.due_date <= today + timedelta(days=7) and t.status != Task.Status.DONE]),
        (gettext("Più avanti"), "later", [t for t in qs if t.due_date and t.due_date > today + timedelta(days=7) and t.status != Task.Status.DONE]),
        (gettext("Senza scadenza"), "none", [t for t in qs if not t.due_date and t.status != Task.Status.DONE]),
    ]
    if show_done:
        groups.append((gettext("Completate"), "done", [t for t in qs if t.status == Task.Status.DONE][:50]))
    return render(request, "core/my_tasks.html", {"groups": groups, "show_done": show_done})


# --- Diario di bordo ------------------------------------------------------------
@login_required
@require_POST
def log_add(request, pk):
    project = get_object_or_404(Project, pk=pk)
    form = LogEntryForm(request.POST)
    if form.is_valid():
        entry = form.save(commit=False)
        entry.project = project
        entry.author = request.user
        entry.save()
        project.save(update_fields=["updated_at"])
        from .mentions import notify_mentions
        mentioned = notify_mentions(entry.text, request.user, gettext("diario di «{title}»").format(title=project.title), project.get_absolute_url() + "#diario")
        audit.record(project, request.user, "log_added", gettext("Diario ({get_kind_display}): {text}").format(get_kind_display=entry.get_kind_display().lower(), text=entry.text),
                     data={"voce": entry.pk, "tipo": entry.get_kind_display(),
                           **({"menzionati": [display_name(u) for u in mentioned]} if mentioned else {})})
        messages.success(request, gettext("Aggiunto al diario."))
    return redirect(project.get_absolute_url() + "#diario")


@login_required
@require_POST
def log_delete(request, pk):
    entry = get_object_or_404(LogEntry, pk=pk)
    if not _can_manage(request.user, entry.author):
        return HttpResponseForbidden(gettext("Puoi eliminare solo le tue voci."))
    project = entry.project
    audit.record(project, request.user, "log_deleted", gettext("Eliminata dal diario la voce del {created_at:%d/%m/%Y}: {text}").format(created_at=entry.created_at, text=entry.text),
                 data={"voce": entry.pk, "autore": display_name(entry.author, "nessuno")})
    entry.delete()
    return redirect(project.get_absolute_url() + "#diario")


# --- Documenti ------------------------------------------------------------------
@login_required
@require_POST
def attachment_add(request, pk):
    project = get_object_or_404(Project, pk=pk)
    if not can_edit_project(request.user, project):
        return forbid(request)
    form = AttachmentForm(request.POST, request.FILES)
    if form.is_valid():
        att = form.save(commit=False)
        att.project = project
        att.uploaded_by = request.user
        digest = sha256_of(form.cleaned_data["file"])
        att.save()
        audit.record(project, request.user, "file_added", gettext("Caricato il documento «{filename}»").format(filename=att.filename),
                     data={"file": att.filename, "byte": att.file.size, "sha256": digest})
        messages.success(request, gettext("Documento caricato."))
    else:
        messages.error(request, gettext("Caricamento non riuscito."))
    return redirect(project.get_absolute_url() + "#documenti")


@login_required
def attachment_download(request, pk):
    from django.http import FileResponse
    att = get_object_or_404(Attachment, pk=pk)
    return FileResponse(att.file.open("rb"), as_attachment=request.GET.get("inline") != "1", filename=att.filename)


@login_required
@require_POST
def attachment_delete(request, pk):
    att = get_object_or_404(Attachment, pk=pk)
    if not (_can_manage(request.user, att.uploaded_by) or _can_manage(request.user, att.project.owner)):
        return HttpResponseForbidden()
    project = att.project
    name = att.filename
    audit.record(project, request.user, "file_deleted", gettext("Eliminato il documento «{name}»").format(name=name), data={"file": name})
    att.file.delete(save=False)
    att.delete()
    return redirect(project.get_absolute_url() + "#documenti")


# --- Timeline, export e verifica -------------------------------------------------
EVENT_ICONS = {
    "created": "＋", "updated": "✎", "status": "◆", "deleted": "✕", "dependencies": "⇢", "unblocked": "▶",
    "recurrence": "↻", "task_created": "＋", "task_updated": "✎", "task_done": "✓", "task_reopened": "↺",
    "task_deleted": "✕", "log_added": "✍", "log_deleted": "✕", "file_added": "📎", "file_deleted": "✕",
    "export": "⎙", "import": "⇩",
}


@login_required
def project_timeline(request, pk):
    project = get_object_or_404(Project, pk=pk)
    key = audit.chain_key_for(project)
    what = request.GET.get("mostra", "tutto")
    events = AuditEvent.objects.filter(chain_key=key).select_related("user")
    if what == "diario":
        events = events.filter(action__in=["log_added", "log_deleted"])
    elif what == "attivita":
        events = events.filter(action__startswith="task_")
    elif what == "modifiche":
        events = events.exclude(action__in=["log_added", "log_deleted"])
    items = [{"at": e.created_at, "user": e.user, "user_label": e.user_label, "text": e.message,
              "action": e.action, "icon": EVENT_ICONS.get(e.action, "•"), "data": e.data, "hash": e.hash}
             for e in events.order_by("-id")]
    if what in ("tutto", "modifiche"):
        for le in project.log_entries.filter(kind=LogEntry.Kind.SYSTEM).select_related("author"):
            items.append({"at": le.created_at, "user": le.author, "user_label": display_name(le.author, "nessuno"), "text": le.text,
                          "action": "legacy", "icon": "•", "data": {}, "hash": ""})
        items.sort(key=lambda x: x["at"], reverse=True)
    days = [(d, list(g)) for d, g in groupby(items, key=lambda x: timezone.localtime(x["at"]).date())]
    ok, n, last_hash, bad = AuditEvent.verify_chain(key)
    return render(request, "core/timeline.html", {
        "project": project, "days": days, "what": what, "chain_ok": ok, "n_events": n,
        "last_hash": last_hash, "bad": bad, "exports": project.exports.all()[:10],
    })


@login_required
def project_export(request, pk):
    from .export import build_pdf

    project = get_object_or_404(Project, pk=pk)
    pdf, record = build_pdf(project, request.user)
    return pdf_response(pdf, f"registro_{project.title[:50]}_{record.pk}.pdf")


@login_required
def verify_document(request):
    form = VerifyForm(request.POST or None, request.FILES or None)
    result = None
    if request.method == "POST" and form.is_valid():
        digest = sha256_of(form.cleaned_data["file"])
        record = ExportRecord.objects.filter(pdf_sha256=digest).select_related("project").first()
        result = {"ok": bool(record), "record": record, "digest": digest}
        if record and record.project:
            audit.record(record.project, request.user, "verified",
                         gettext("Verificato il PDF dell'export n. {pk}: autentico").format(pk=record.pk), data={"sha256": digest})
    return render(request, "core/verify.html", {"form": form, "result": result})


# --- Impostazioni (solo super admin) --------------------------------------------
# sezione della pagina → (modulo, prefisso dei campi)
SETTINGS_SECTIONS = {
    "generale": (GeneralSettingsForm, "g"),
    "posta": (MailSettingsForm, "m"),
    "ldap": (LdapSettingsForm, "l"),
}


@superuser_required
def site_settings(request):
    from .ldap_backend import ldap_available, test_connection

    cfg = SiteConfig.get()
    section = request.POST.get("section") or request.GET.get("sezione", "generale")
    forms_ = {name: form_class(instance=cfg, prefix=prefix) for name, (form_class, prefix) in SETTINGS_SECTIONS.items()}
    ldap_result = None
    if request.method == "POST" and section in SETTINGS_SECTIONS:
        action = request.POST.get("action", "save")
        form_class, prefix = SETTINGS_SECTIONS[section]
        form = form_class(request.POST, instance=cfg, prefix=prefix)
        forms_[section] = form
        if form.is_valid():
            if action == "save":
                form.save()
                audit.record(None, request.user, "settings", gettext("Impostazioni modificate: {section}").format(section=section),
                             data={"campi": sorted(form.changed_data)})
                messages.success(request, gettext("Impostazioni salvate."))
                return redirect(f"{request.path}?sezione={section}")
            if action in ("test_ldap", "test_mail"):
                # la password appena scritta resta nel campo, così si può salvare dopo la prova
                for f in ("ldap_bind_password", "email_password"):
                    if f in form.fields:
                        form.fields[f].widget.render_value = True
            if action == "test_ldap":
                trial = form.save(commit=False)  # prova i valori del form senza salvarli
                ldap_result = test_connection(trial, request.POST.get("test_user", "").strip(),
                                              request.POST.get("test_password", ""))
                cfg = SiteConfig.get()
            if action == "test_mail":
                from django.core.mail import EmailMultiAlternatives
                from django.template.loader import render_to_string

                from .mail import ConfigEmailBackend

                trial = form.save(commit=False)
                to = request.POST.get("test_to", "").strip() or request.user.email
                if not to:
                    messages.error(request, gettext("Indica un indirizzo a cui mandare la prova."))
                else:
                    ctx = {"user": request.user, "site_name": trial.site_name, "site_url": trial.public_url}
                    try:
                        backend = ConfigEmailBackend(
                            host=trial.email_host, port=trial.email_port, username=trial.email_user or None,
                            password=trial.email_password or None, use_tls=trial.email_security == "starttls",
                            use_ssl=trial.email_security == "ssl", timeout=15)
                        backend.enabled = True
                        msg = EmailMultiAlternatives(gettext("[{site_name}] Mail di prova").format(site_name=trial.site_name),
                                                     render_to_string("core/email/test.txt", ctx),
                                                     trial.email_from or None, [to], connection=backend)
                        msg.attach_alternative(render_to_string("core/email/test.html", ctx), "text/html")
                        msg.send()
                        messages.success(request, gettext("Mail di prova inviata a {to}. Le impostazioni non sono ancora salvate.").format(to=to))
                    except Exception as e:
                        messages.error(request, gettext("Invio non riuscito: {e}").format(e=e))
                    cfg = SiteConfig.get()
    return render(request, "core/settings.html", {
        "section": section, "forms": forms_, "cfg": cfg, "ldap_result": ldap_result,
        "ldap_lib": ldap_available(),
    })


# --- Importazione Excel ---------------------------------------------------------
@login_required
def import_projects(request):
    step = "upload"
    ctx = {}
    if request.method == "POST" and "file" in request.FILES:
        form = ImportUploadForm(request.POST, request.FILES)
        if form.is_valid():
            f = form.cleaned_data["file"]
            data = f.read()
            from . import views_crono
            if f.name.lower().endswith((".xls", ".xlsx", ".xlsm")) and views_crono.is_cronoprogramma(f.name, data):
                f.seek(0)
                views_crono.save_upload(request, f, "crono_file")
                return redirect("import_crono")
            try:
                headers, rows = importer.read_rows(f.name, data)
            except Exception as e:
                messages.error(request, gettext("Non riesco a leggere il file: {e}").format(e=e))
                return redirect("import_projects")
            if not rows:
                messages.error(request, gettext("Il file non contiene righe."))
                return redirect("import_projects")
            request.session["import_file"] = {"name": f.name, "data": base64.b64encode(data).decode()}
            step = "map"
            ctx = {
                "headers": list(zip(range(len(headers)), headers, importer.guess_mapping(headers))),
                "preview": rows[:8],
                "n_rows": len(rows),
                "fields": importer.FIELDS,
                "filename": f.name,
            }
    elif request.method == "POST" and request.POST.get("confirm"):
        stored = request.session.get("import_file")
        if not stored:
            messages.error(request, gettext("Sessione scaduta, ricarica il file."))
            return redirect("import_projects")
        headers, rows = importer.read_rows(stored["name"], base64.b64decode(stored["data"]))
        mapping = [request.POST.get(f"col_{i}", "") for i in range(len(headers))]
        if "title" not in mapping:
            messages.error(request, gettext("Indica quale colonna contiene il titolo del progetto."))
            ctx = {
                "headers": list(zip(range(len(headers)), headers, mapping)),
                "preview": rows[:8], "n_rows": len(rows), "fields": importer.FIELDS, "filename": stored["name"],
            }
            step = "map"
        else:
            result = importer.import_rows(headers, rows, mapping, request.user,
                                          update_existing=bool(request.POST.get("update_existing")))
            request.session.pop("import_file", None)
            step = "done"
            ctx = {"result": result}
    else:
        form = ImportUploadForm()
    if step == "upload":
        ctx["form"] = ImportUploadForm()
    ctx["step"] = step
    return render(request, "core/import.html", ctx)


# --- Profilo --------------------------------------------------------------------
@login_required
def profile(request):
    prof, _ = Profile.objects.get_or_create(user=request.user)
    form = ProfileForm(request.POST or None, instance=prof, initial={
        "first_name": request.user.first_name,
        "last_name": request.user.last_name,
        "email": request.user.email,
    })
    is_ldap = not request.user.has_usable_password()
    if is_ldap:
        for f in ("first_name", "last_name", "email"):
            form.fields[f].disabled = True
            form.fields[f].help_text = gettext("Gestito da Active Directory")
    if request.method == "POST" and form.is_valid():
        form.save()
        if not is_ldap:
            u = request.user
            u.first_name = form.cleaned_data["first_name"]
            u.last_name = form.cleaned_data["last_name"]
            u.email = form.cleaned_data["email"]
            u.save()
        messages.success(request, gettext("Preferenze salvate."))
        return redirect("profile")
    return render(request, "core/profile.html", {"form": form, "is_ldap": is_ldap, "themes": Profile.Theme.choices})


@login_required
@require_POST
def set_theme(request):
    """Salva il tema scelto (chiaro, scuro, automatico) nel profilo dell'utente."""
    theme = request.POST.get("theme", "")
    if theme not in Profile.Theme.values:
        return HttpResponseBadRequest(gettext("Tema non valido"))
    prof, _ = Profile.objects.get_or_create(user=request.user)
    if prof.theme != theme:
        prof.theme = theme
        prof.save(update_fields=["theme"])
    if is_fetch(request):
        return JsonResponse({"theme": theme})
    return redirect(safe_next(request, "profile"))
