"""Pagina attività (commenti, ore), registro ore e carico di lavoro."""
import csv
from datetime import date, timedelta
from decimal import Decimal

from django import forms
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Q, Sum
from django.http import HttpResponse, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.translation import gettext, gettext_lazy
from django.views.decorators.http import require_POST

from . import audit
from .mentions import notify_mentions
from .models import Comment, Entity, Project, Task, TimeEntry
from .pdf import pdf_response
from .report import hours_by_entity
from .roles import can_edit_task
from .utils import display_name, fmt_hours, name_from_row, safe_next

User = get_user_model()



class CommentForm(forms.ModelForm):
    class Meta:
        model = Comment
        fields = ["text"]
        widgets = {"text": forms.Textarea(attrs={
            "rows": 3, "placeholder": gettext_lazy("Scrivi un commento… usa @ per menzionare un collega"), "data-mentions": "1"})}


class TimeEntryForm(forms.ModelForm):
    class Meta:
        model = TimeEntry
        fields = ["date", "hours", "note"]
        widgets = {
            "date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "hours": forms.NumberInput(attrs={"step": "0.25", "min": "0.25", "max": "24", "placeholder": "es. 1,5"}),
            "note": forms.TextInput(attrs={"placeholder": gettext_lazy("Facoltativo")}),
        }

    def clean_hours(self):
        h = self.cleaned_data["hours"]
        if h <= 0 or h > 24:
            raise forms.ValidationError(gettext("Tra 0,25 e 24 ore."))
        return h

    def clean_date(self):
        d = self.cleaned_data["date"]
        if d > timezone.localdate():
            raise forms.ValidationError(gettext("Non si registrano ore nel futuro."))
        return d


def mention_users():
    from .forms import active_users
    return [{"u": u.username, "n": display_name(u)} for u in active_users()]


# --- Pagina attività ------------------------------------------------------------
@login_required
def task_detail(request, pk):
    task = get_object_or_404(Task.objects.select_related("project", "assignee"), pk=pk)
    entries = task.time_entries.select_related("user")
    total = entries.aggregate(s=Sum("hours"))["s"] or Decimal(0)
    by_person = entries.values("user__first_name", "user__last_name", "user__username").annotate(h=Sum("hours")).order_by("-h")
    return render(request, "core/task_detail.html", {
        "task": task, "project": task.project,
        "comments": task.comments.select_related("author"),
        "entries": entries[:50], "total": total, "total_label": fmt_hours(total),
        "by_person": [{"name": name_from_row(r, "user"),
                       "h": fmt_hours(r["h"])} for r in by_person],
        "over_estimate": task.estimated_hours and total > task.estimated_hours,
        "pct": min(100, round(total * 100 / task.estimated_hours)) if task.estimated_hours else None,
        "comment_form": CommentForm(), "time_form": TimeEntryForm(initial={"date": timezone.localdate()}),
        "blockers": task.blockers() if task.status != Task.Status.DONE else [],
        "mention_users": mention_users(),
        "can_edit": can_edit_task(request.user, task),
    })


@login_required
@require_POST
def comment_add(request, pk):
    task = get_object_or_404(Task.objects.select_related("project"), pk=pk)
    form = CommentForm(request.POST)
    if form.is_valid():
        with transaction.atomic():
            c = form.save(commit=False)
            c.task, c.author = task, request.user
            c.save()
            mentioned = notify_mentions(c.text, request.user, f"«{task.title}»", task.get_absolute_url())
            # chi è assegnato all'attività viene avvisato anche senza menzione
            if task.assignee and task.assignee != request.user and task.assignee not in mentioned:
                from .notifications import notify_generic
                transaction.on_commit(lambda: notify_generic(
                    task.assignee, gettext("Nuovo commento su «{title}»").format(title=task.title),
                    gettext("{display_name} ha scritto:\n\n{text}").format(display_name=display_name(request.user), text=c.text), task.get_absolute_url(), by_user=request.user))
            audit.record(task.project, request.user, "comment", gettext("Commento su «{title}»: {text}").format(title=task.title, text=c.text), task=task,
                         data={"menzionati": [display_name(u) for u in mentioned]} if mentioned else None)
        if mentioned:
            messages.success(request, gettext("Commento aggiunto. Avvisati: {names}.").format(names=", ".join(display_name(u) for u in mentioned)))
    return redirect(task.get_absolute_url() + "#commenti")


@login_required
@require_POST
def comment_delete(request, pk):
    c = get_object_or_404(Comment.objects.select_related("task__project"), pk=pk)
    from .roles import can
    if not (can(request.user, "projects.edit_all") or c.author == request.user):
        return HttpResponseForbidden()
    task = c.task
    audit.record(task.project, request.user, "comment_deleted", gettext("Eliminato un commento su «{title}»: {text}").format(title=task.title, text=c.text), task=task)
    c.delete()
    return redirect(task.get_absolute_url() + "#commenti")


@login_required
@require_POST
def time_add(request, pk):
    task = get_object_or_404(Task.objects.select_related("project"), pk=pk)
    form = TimeEntryForm(request.POST)
    if form.is_valid():
        e = form.save(commit=False)
        e.task, e.user = task, request.user
        e.save()
        audit.record(task.project, request.user, "time", gettext("Registrate {fmt_hours} su «{title}» il {date:%d/%m/%Y}").format(fmt_hours=fmt_hours(e.hours), title=task.title, date=e.date)
                     + (f": {e.note}" if e.note else ""), task=task, data={"ore": str(e.hours), "giorno": e.date.isoformat()})
        messages.success(request, gettext("Registrate {fmt_hours}.").format(fmt_hours=fmt_hours(e.hours)))
    else:
        messages.error(request, gettext("Ore non registrate: ") + " ".join(" ".join(v) for v in form.errors.values()))
    return redirect(safe_next(request, task.get_absolute_url() + "#ore"))


@login_required
@require_POST
def time_delete(request, pk):
    e = get_object_or_404(TimeEntry.objects.select_related("task__project"), pk=pk)
    from .roles import can
    if not (can(request.user, "hours.all") or e.user == request.user):
        return HttpResponseForbidden()
    audit.record(e.task.project, request.user, "time_deleted",
                 gettext("Eliminate {fmt_hours} del {date:%d/%m/%Y} su «{title}» ({display_name})").format(fmt_hours=fmt_hours(e.hours), date=e.date, title=e.task.title, display_name=display_name(e.user)), task=e.task)
    url = safe_next(request, e.task.get_absolute_url() + "#ore")
    e.delete()
    return redirect(url)


# --- Registro ore ---------------------------------------------------------------
def _month(request):
    today = timezone.localdate()
    try:
        y, m = [int(x) for x in request.GET.get("mese", "").split("-")]
        return date(y, m, 1)
    except (ValueError, TypeError):
        return today.replace(day=1)


@login_required
def hours(request):
    first = _month(request)
    last = (first + timedelta(days=32)).replace(day=1) - timedelta(days=1)
    from .roles import can
    who = request.GET.get("chi", "me")
    if not can(request.user, "hours.all"):  # le ore degli altri le vede solo il responsabile
        who = "me"
    qs = TimeEntry.objects.filter(date__range=(first, last)).select_related("task__project", "user")
    if who == "me":
        qs = qs.filter(user=request.user)
    elif who.isdigit():
        qs = qs.filter(user_id=int(who))
    total = qs.aggregate(s=Sum("hours"))["s"] or Decimal(0)
    per_project = qs.values("task__project__id", "task__project__title").annotate(h=Sum("hours")).order_by("-h")
    per_person = qs.values("user__id", "user__first_name", "user__last_name", "user__username").annotate(h=Sum("hours")).order_by("-h")

    if request.GET.get("formato") == "csv":
        resp = HttpResponse(content_type="text/csv; charset=utf-8")
        resp["Content-Disposition"] = f'attachment; filename="ore_{first:%Y-%m}.csv"'
        resp.write("﻿")  # Excel riconosce l'UTF-8
        w = csv.writer(resp, delimiter=";")
        w.writerow([gettext("Giorno"), gettext("Persona"), gettext("Progetto"), gettext("Attività"), gettext("Ore"), gettext("Note")])
        for e in qs.order_by("date", "user__last_name"):
            w.writerow([e.date.strftime("%d/%m/%Y"), display_name(e.user), e.task.project.title, e.task.title,
                        str(e.hours).replace(".", ","), e.note])
        return resp

    days = {}
    for e in qs.order_by("-date", "-created_at"):
        days.setdefault(e.date, []).append(e)
    prev_m = (first - timedelta(days=1)).replace(day=1)
    next_m = last + timedelta(days=1)
    return render(request, "core/hours.html", {
        "first": first, "month_label": date_format(first, "F Y").capitalize(),
        "prev": prev_m.strftime("%Y-%m"), "next": next_m.strftime("%Y-%m"),
        "who": who, "people": User.objects.filter(time_entries__isnull=False).distinct().order_by("first_name"),
        "total": fmt_hours(total),
        "per_project": [{"id": r["task__project__id"], "title": r["task__project__title"], "h": fmt_hours(r["h"]),
                         "pct": round(r["h"] * 100 / total) if total else 0} for r in per_project],
        "per_person": [{"name": name_from_row(r, "user"),
                        "h": fmt_hours(r["h"])} for r in per_person],
        "days": [(d, items, fmt_hours(sum(i.hours for i in items))) for d, items in days.items()],
        "per_entity": [(n, fmt_hours(h)) for n, h in hours_by_entity(qs)] if Entity.objects.exists() else [],
        "fmt": fmt_hours,
    })


# --- Carico di lavoro -----------------------------------------------------------
@login_required
def workload(request):
    today = timezone.localdate()
    monday = today - timedelta(days=today.weekday())
    n_weeks = 6
    weeks = [(monday + timedelta(weeks=i), monday + timedelta(weeks=i, days=6)) for i in range(n_weeks)]
    open_tasks = Task.objects.exclude(status=Task.Status.DONE).filter(
        project__status__in=Project.OPEN_STATUSES).select_related("project")
    people = User.objects.filter(is_active=True).filter(
        Q(tasks__in=open_tasks) | Q(owned_projects__in=Project.objects.filter(status__in=Project.OPEN_STATUSES))
    ).distinct().order_by("first_name", "username")

    rows, max_cell = [], 1
    for u in people:
        mine = [t for t in open_tasks if t.assignee_id == u.pk]
        cells = []
        for start, end in weeks:
            items = [t for t in mine if t.due_date and start <= t.due_date <= end and t.due_date >= today]
            est = sum((t.estimated_hours or 0) for t in items)
            cells.append({"n": len(items), "est": est, "items": items, "start": start})
            max_cell = max(max_cell, len(items))
        late = [t for t in mine if t.due_date and t.due_date < today]
        nodate = [t for t in mine if not t.due_date]
        later = [t for t in mine if t.due_date and t.due_date > weeks[-1][1]]
        logged = TimeEntry.objects.filter(user=u, date__gte=monday - timedelta(weeks=4)).aggregate(s=Sum("hours"))["s"]
        rows.append({
            "user": u, "cells": cells, "late": late, "nodate": nodate, "later": len(later), "total": len(mine),
            "projects": Project.objects.filter(owner=u, status__in=Project.OPEN_STATUSES).count(),
            "logged": fmt_hours(logged or 0),
        })
    for r in rows:
        for c in r["cells"]:
            c["level"] = 0 if not c["n"] else min(4, 1 + (c["n"] - 1) * 3 // max(1, max_cell - 1)) if max_cell > 1 else 1
    unassigned = open_tasks.filter(assignee__isnull=True).order_by("due_date")
    return render(request, "core/workload.html", {
        "weeks": weeks, "rows": rows, "today": today, "unassigned": unassigned[:30],
        "n_unassigned": unassigned.count(),
    })


# --- Report mensile -----------------------------------------------------------------
@login_required
def monthly_report(request):
    from .models import ReportLog, SiteConfig
    from .report import build_pdf, collect, recipients, send_report

    today = timezone.localdate()
    default = (today.replace(day=1) - timedelta(days=1)) if today.day < 8 else today
    try:
        y, m = [int(x) for x in request.GET.get("mese", "").split("-")]
        date(y, m, 1)
    except (ValueError, TypeError):
        y, m = default.year, default.month
    if request.GET.get("formato") == "pdf":
        pdf, d = build_pdf(y, m, request.user)
        return pdf_response(pdf, f"report_{y}-{m:02d}.pdf")
    if request.method == "POST":
        to = [x.strip() for x in request.POST.get("to", "").replace(";", ",").split(",") if "@" in x]
        try:
            n = send_report(y, m, request.user, to or None)
            messages.success(request, gettext("Report inviato.") if n else gettext("Nessun destinatario: indicane uno o impostali in Impostazioni."))
        except Exception as e:
            messages.error(request, gettext("Invio non riuscito: {e}").format(e=e))
        return redirect(f"{request.path}?mese={y}-{m:02d}")
    months = []
    cur = today.replace(day=1)
    for _ in range(12):
        months.append(cur)
        cur = (cur - timedelta(days=1)).replace(day=1)
    cfg = SiteConfig.get()
    return render(request, "core/report.html", {
        "d": collect(y, m), "sel": f"{y}-{m:02d}", "months": months, "cfg": cfg, "recipients": recipients(cfg),
        "logs": ReportLog.objects.order_by("-period")[:6], "fmt": fmt_hours})
