"""Statistiche dell'ufficio: andamento dei progetti, puntualità, ore per persona e per Comune."""
from datetime import datetime, timedelta
from decimal import Decimal

from django.contrib.auth.decorators import login_required
from django.db.models import Count, Sum
from django.db.models.functions import TruncMonth
from django.shortcuts import render
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.translation import gettext

from . import charts
from .models import ChangeRecord, Contract, Entity, Project, Task, TimeEntry
from .report import hours_by_entity
from .utils import name_from_row



def _months(first, n):
    out, d = [], first
    for _ in range(n):
        out.append(d)
        d = (d + timedelta(days=32)).replace(day=1)
    return out


@login_required
def stats(request):
    today = timezone.localdate()
    n = int(request.GET.get("mesi", 12)) if request.GET.get("mesi", "12").isdigit() else 12
    n = n if n in (6, 12, 24) else 12
    ente = request.GET.get("ente", "")
    first = today.replace(day=1)
    for _ in range(n - 1):
        first = (first - timedelta(days=1)).replace(day=1)
    months = _months(first, n)
    labels = [date_format(m, "M").lower() + (" " + str(m.year)[2:] if m.month == 1 or i == 0 else "") for i, m in enumerate(months)]
    start = timezone.make_aware(datetime.combine(first, datetime.min.time()))

    projects = Project.objects.all()
    tasks = Task.objects.all()
    entries = TimeEntry.objects.filter(date__gte=first)
    changes = ChangeRecord.objects.filter(performed_at__gte=start)
    entity = None
    if ente.isdigit():
        entity = Entity.objects.filter(pk=int(ente)).first()
        if entity:
            projects = projects.filter(entities=entity)
            tasks = tasks.filter(project__entities=entity)
            entries = entries.filter(task__project__entities=entity)
            changes = changes.filter(entities=entity)

    def per_month(qs, field, agg=None):
        rows = qs.filter(**{f"{field}__gte": start if field.endswith("_at") else first}) \
            .annotate(m=TruncMonth(field)).values("m").annotate(v=agg or Count("id", distinct=True))
        by = {}
        for r in rows:
            m = r["m"]
            if isinstance(m, datetime):
                m = timezone.localtime(m) if timezone.is_aware(m) else m
            by[(m.year, m.month)] = float(r["v"] or 0)
        return [by.get((m.year, m.month), 0) for m in months]

    created = per_month(projects, "created_at")
    done_qs = projects.filter(status=Project.Status.DONE, completed_at__gte=start)
    completed = per_month(done_qs, "completed_at")
    hours_month = per_month(entries, "date", Sum("hours"))

    # puntualità e durata
    done_list = list(done_qs.only("due_date", "completed_at", "start_date", "created_at"))
    with_due = [p for p in done_list if p.due_date]
    on_time = sum(1 for p in with_due if timezone.localtime(p.completed_at).date() <= p.due_date)
    durations = [(timezone.localtime(p.completed_at).date() - (p.start_date or timezone.localtime(p.created_at).date())).days
                 for p in done_list]
    open_p = projects.filter(status__in=Project.OPEN_STATUSES)
    total_hours = sum(hours_month)

    kpis = [
        {"label": gettext("Progetti completati"), "value": len(done_list), "note": gettext("ultimi {n} mesi").format(n=n)},
        {"label": gettext("Completati in tempo"), "value": f"{round(on_time * 100 / len(with_due))}%" if with_due else "—",
         "note": gettext("{on_time} su {with_due} con scadenza").format(on_time=on_time, with_due=len(with_due))},
        {"label": gettext("Durata media"), "value": f"{round(sum(durations) / len(durations))} gg" if durations else "—",
         "note": gettext("dall'inizio al completamento")},
        {"label": gettext("In ritardo ora"), "value": open_p.filter(due_date__lt=today).count(), "note": gettext("su {count} aperti").format(count=open_p.count()),
         "late": True},
        {"label": gettext("Ore registrate"), "value": f"{_num(total_hours)} h", "note": gettext("ultimi {n} mesi").format(n=n)},
    ]

    by_person_hours = [(name_from_row(r, "user", gettext("Non assegnate")), float(r["h"]))
                       for r in entries.values("user__first_name", "user__last_name", "user__username")
                       .annotate(h=Sum("hours")).order_by("-h")]
    by_person_tasks = [(name_from_row(r, "assignee", gettext("Non assegnate")), r["n"])
                       for r in tasks.filter(status=Task.Status.DONE, completed_at__gte=start)
                       .values("assignee__first_name", "assignee__last_name", "assignee__username")
                       .annotate(n=Count("id")).order_by("-n")]
    by_entity = [(k, float(v)) for k, v in hours_by_entity(entries)] if Entity.objects.exists() else []
    by_status = [(label, open_p.filter(status=v).count()) for v, label in Project.Status.choices if v in Project.OPEN_STATUSES]
    by_system = [(r["system"], r["n"]) for r in changes.values("system").annotate(n=Count("id")).order_by("-n")[:10]]

    # scadenze di licenze e contratti nei prossimi 12 mesi
    future = _months(today.replace(day=1), 12)
    cs = Contract.objects.filter(status=Contract.Status.ACTIVE, end_date__gte=future[0],
                                 end_date__lt=(future[-1] + timedelta(days=32)).replace(day=1))
    if entity:
        cs = cs.filter(entities=entity)
    c_count = {}
    c_cost = {}
    for c in cs:
        key = (c.end_date.year, c.end_date.month)
        c_count[key] = c_count.get(key, 0) + 1
        c_cost[key] = c_cost.get(key, Decimal(0)) + (c.cost or 0)
    c_labels = [date_format(m, "M").lower() + (" " + str(m.year)[2:] if m.month == 1 or i == 0 else "") for i, m in enumerate(future)]

    blocks = [
        {"title": gettext("Progetti nuovi e completati"), "sub": gettext("per mese"),
         "svg": charts.columns(labels, [{"name": gettext("Nuovi"), "values": created, "var": "--chart-1"},
                                        {"name": gettext("Completati"), "values": completed, "var": "--chart-2"}]),
         "legend": [(gettext("Nuovi"), "--chart-1"), (gettext("Completati"), "--chart-2")],
         "table": ([gettext("Mese"), gettext("Nuovi"), gettext("Completati")], [[m.strftime("%m/%Y"), _num(a), _num(b)] for m, a, b in zip(months, created, completed)])},
        {"title": gettext("Ore registrate"), "sub": gettext("per mese"),
         "svg": charts.columns(labels, [{"name": gettext("Ore"), "values": hours_month, "var": "--accent"}], unit=" h"),
         "table": ([gettext("Mese"), gettext("Ore")], [[m.strftime("%m/%Y"), _num(v)] for m, v in zip(months, hours_month)])},
        {"title": gettext("Ore per persona"), "svg": charts.bars(by_person_hours, " h"),
         "table": ([gettext("Persona"), gettext("Ore")], [[k, _num(v)] for k, v in by_person_hours])},
        {"title": gettext("Attività completate per persona"), "svg": charts.bars(by_person_tasks),
         "table": ([gettext("Persona"), gettext("Attività")], [[k, v] for k, v in by_person_tasks])},
    ]
    if by_entity:
        blocks.append({"title": gettext("Ore per Comune"), "sub": gettext("un progetto di più Comuni divide le ore in parti uguali"),
                       "svg": charts.bars(by_entity, " h", var="--chart-ente"),
                       "table": ([gettext("Comune"), gettext("Ore")], [[k, _num(v)] for k, v in by_entity])})
    blocks += [
        {"title": gettext("Progetti aperti per stato"), "svg": charts.bars(by_status),
         "table": ([gettext("Stato"), gettext("Progetti")], [[k, v] for k, v in by_status])},
        {"title": gettext("Scadenze di licenze e contratti"), "sub": "prossimi 12 mesi",
         "svg": charts.columns(c_labels, [{"name": gettext("Scadenze"), "values": [c_count.get((m.year, m.month), 0) for m in future],
                                           "var": "--accent"}]),
         "table": ([gettext("Mese"), gettext("Scadenze"), gettext("Importo")], [[m.strftime("%m/%Y"), c_count.get((m.year, m.month), 0),
                                                       f"€ {c_cost.get((m.year, m.month), 0):.2f}".replace(".", ",")] for m in future])},
        {"title": gettext("Modifiche per sistema"), "sub": gettext("ultimi {n} mesi").format(n=n), "svg": charts.bars(by_system),
         "table": ([gettext("Sistema"), gettext("Modifiche")], [[k, v] for k, v in by_system])},
    ]
    return render(request, "core/stats.html", {
        "kpis": kpis, "blocks": blocks, "n": n, "ente": ente, "entities": Entity.objects.filter(active=True), "entity": entity})


def _num(v):
    v = float(v or 0)
    return f"{v:.1f}".replace(".", ",") if not v.is_integer() else f"{int(v)}"
