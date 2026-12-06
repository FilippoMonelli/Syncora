"""Report mensile dell'ufficio in PDF, scaricabile e inviato in automatico il primo del mese."""
import logging
from datetime import date, datetime, time, timedelta

from django.core.mail import EmailMessage
from django.db.models import Count, Sum
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.translation import gettext, pgettext

from .models import ChangeRecord, Contract, Entity, Meeting, Project, ReportLog, SiteConfig, Task, TimeEntry
from .utils import display_name, fmt_hours, name_from_row

log = logging.getLogger(__name__)



def hours_by_entity(entries):
    """Ore per Comune: se un progetto è di più Comuni, le ore si dividono in parti uguali."""
    from decimal import Decimal
    from .models import Project
    totals = {}
    rows = list(entries.values("task__project_id").annotate(h=Sum("hours")))
    ents = {}
    for p in Project.all_objects.filter(pk__in=[r["task__project_id"] for r in rows]).prefetch_related("entities"):
        ents[p.pk] = list(p.entities.all())
    for r in rows:
        es = ents.get(r["task__project_id"]) or [None]
        share = Decimal(r["h"]) / len(es)
        for e in es:
            key = e.name if e else gettext("Senza Comune")
            totals[key] = totals.get(key, Decimal(0)) + share
    return sorted(totals.items(), key=lambda kv: (kv[0] == "Senza Comune", -kv[1]))


def month_bounds(year, month):
    first = date(year, month, 1)
    last = (first + timedelta(days=32)).replace(day=1) - timedelta(days=1)
    tz = timezone.get_current_timezone()
    return first, last, timezone.make_aware(datetime.combine(first, time.min), tz), \
        timezone.make_aware(datetime.combine(last, time.max), tz)


def _plans():
    from .models import MaintenancePlan
    return MaintenancePlan.objects.all()  # filtrate per l'ufficio corrente


def collect(year, month):
    first, last, start, end = month_bounds(year, month)
    today = timezone.localdate()
    done = list(Project.objects.filter(status=Project.Status.DONE, completed_at__range=(start, end))
                .select_related("owner").order_by("completed_at"))
    for p in done:
        p.late_days = (timezone.localtime(p.completed_at).date() - p.due_date).days if p.due_date else None
    created = list(Project.objects.filter(created_at__range=(start, end)).select_related("owner").order_by("created_at"))
    overdue = list(Project.objects.filter(status__in=Project.OPEN_STATUSES, due_date__lt=min(today, last + timedelta(days=1)))
                   .select_related("owner").order_by("due_date"))
    tasks_done = Task.objects.filter(status=Task.Status.DONE, completed_at__range=(start, end))
    per_person = list(tasks_done.values("assignee__first_name", "assignee__last_name", "assignee__username")
                      .annotate(n=Count("id")).order_by("-n"))
    entries = TimeEntry.objects.filter(date__range=(first, last))
    hours_person = list(entries.values("user__first_name", "user__last_name", "user__username")
                        .annotate(h=Sum("hours")).order_by("-h"))
    hours_project = list(entries.values("task__project__title").annotate(h=Sum("hours")).order_by("-h")[:12])
    changes = list(ChangeRecord.objects.filter(performed_at__range=(start, end)).select_related("performed_by")
                   .order_by("performed_at"))
    contracts_soon = [c for c in Contract.objects.filter(status=Contract.Status.ACTIVE, end_date__lte=last + timedelta(days=60))
                      .select_related("supplier").order_by("end_date")]
    renewed = list(Contract.objects.filter(status=Contract.Status.RENEWED, updated_at__range=(start, end)).select_related("renewed_to"))
    meetings = list(Meeting.objects.filter(starts_at__range=(start, end)).order_by("starts_at"))
    from .models import MaintenanceRun
    maint_runs = list(MaintenanceRun.objects.filter(performed_at__range=(first, last), plan__in=_plans())
                      .select_related("plan", "performed_by").order_by("performed_at"))
    return {
        "label": date_format(first, "F Y").capitalize(), "first": first, "last": last,
        "done": done, "created": created, "overdue": overdue,
        "n_tasks_done": tasks_done.count(), "per_person": per_person,
        "hours_total": entries.aggregate(s=Sum("hours"))["s"] or 0,
        "hours_person": hours_person, "hours_project": hours_project,
        "hours_entity": hours_by_entity(entries) if Entity.objects.exists() else [],
        "changes": changes, "contracts_soon": contracts_soon, "renewed": renewed, "meetings": meetings, "maint_runs": maint_runs,
        "open_now": Project.objects.filter(status__in=Project.OPEN_STATUSES).count(),
    }


def build_pdf(year, month, user=None):
    from reportlab.platypus import Paragraph, Table, TableStyle

    from .models import Office
    from .offices import get_current_office
    from .pdf import ACCENT, FRAME_WIDTH, LINE, SOFT, PdfDocument
    from .pdf import text as _t

    cfg = SiteConfig.get()
    d = collect(year, month)
    doc = PdfDocument(gettext("{site_name} · Report {d}").format(site_name=cfg.site_name, d=d['label']), title=f"Report {d['label']}", creator=cfg.site_name)
    W = FRAME_WIDTH
    st = {
        "small": doc.style("s", 8, 10.5, textColor=doc.small.textColor),
        "h1": doc.style("h1", 20, 24, bold=True),
        "h2": doc.style("h2", 12, 15, bold=True, textColor=ACCENT, spaceBefore=14, spaceAfter=6, keepWithNext=1),
        "cell": doc.style("c", 8.6, 11),
        "kpi": doc.style("k", 18, 21, bold=True, alignment=1),
        "kpil": doc.style("kl", 7.8, 10, textColor=doc.small.textColor, alignment=1),
    }
    doc.small = st["small"]  # nel report il testo piccolo è appena più grande
    P = Paragraph
    story = doc.story

    def table(header, rows, widths, empty=gettext("Nessuno.")):
        return doc.data_table(header, rows, widths, st["cell"], empty=empty)

    office = get_current_office()
    head = cfg.org_name or cfg.site_name
    if office and Office.objects.filter(active=True).count() > 1:
        head += f" · {office.name}"
    doc.header(head, gettext("Report mensile · {d}").format(d=d['label']),
               gettext("Generato il {localtime:%d/%m/%Y %H:%M}").format(localtime=timezone.localtime()) + (gettext(" da {display_name}").format(display_name=display_name(user)) if user else " in automatico"),
               title_style=st["h1"], kicker_style=st["small"], after=12)
    kpis = [(len(d["done"]), gettext("progetti completati")), (len(d["created"]), gettext("progetti nuovi")),
            (d["n_tasks_done"], gettext("attività completate")), (len(d["overdue"]), gettext("progetti in ritardo")),
            (fmt_hours(d["hours_total"]), gettext("ore registrate")), (len(d["changes"]), gettext("modifiche ai sistemi"))]
    kt = Table([[P(_t(str(v)), st["kpi"]) for v, _ in kpis], [P(_t(l), st["kpil"]) for _, l in kpis]],
               colWidths=[W / len(kpis)] * len(kpis))
    kt.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), .6, LINE), ("INNERGRID", (0, 0), (-1, -1), .4, LINE),
                            ("BACKGROUND", (0, 0), (-1, -1), SOFT), ("TOPPADDING", (0, 0), (-1, -1), 6)]))
    story.append(kt)

    def add(title, flow):
        story.extend([P(_t(title), st["h2"]), flow])

    add(gettext("Progetti completati"), table([gettext("Progetto"), gettext("Responsabile"), gettext("Completato"), gettext("Rispetto alla scadenza")],
        [[p.title, display_name(p.owner), f"{timezone.localtime(p.completed_at):%d/%m/%Y}",
          "—" if p.late_days is None else ("in anticipo" if p.late_days < 0 else "in tempo" if p.late_days == 0 else gettext("{late_days} gg di ritardo").format(late_days=p.late_days))]
         for p in d["done"]], [.45, .22, .13, .2]))
    add(gettext("Progetti nuovi"), table([gettext("Progetto"), gettext("Responsabile"), gettext("Scadenza"), gettext("Stato")],
        [[p.title, display_name(p.owner), p.due_date.strftime("%d/%m/%Y") if p.due_date else "—", p.get_status_display()]
         for p in d["created"]], [.48, .22, .14, .16]))
    add(gettext("Progetti in ritardo a fine periodo"), table([gettext("Progetto"), gettext("Responsabile"), gettext("Scadenza"), gettext("Avanzamento")],
        [[p.title, display_name(p.owner), p.due_date.strftime("%d/%m/%Y"), f"{p.progress}%"] for p in d["overdue"]],
        [.48, .22, .14, .16], gettext("Nessun progetto in ritardo.")))
    add(gettext("Attività completate per persona"), table([gettext("Persona"), gettext("Attività")],
        [[name_from_row(r, "assignee", gettext("Non assegnate")), r["n"]]
         for r in d["per_person"]], [.7, .3]))
    if d["hours_total"]:
        add(gettext("Ore per persona"), table([gettext("Persona"), gettext("Ore")], [[name_from_row(r, "user"),
                                                          fmt_hours(r["h"])] for r in d["hours_person"]], [.7, .3]))
        add(gettext("Ore per progetto"), table([gettext("Progetto"), gettext("Ore")], [[r["task__project__title"], fmt_hours(r["h"])] for r in d["hours_project"]], [.7, .3]))
        if d["hours_entity"]:
            add(gettext("Ore per Comune"), table([gettext("Comune / ente"), gettext("Ore")], [[n, fmt_hours(h)] for n, h in d["hours_entity"]], [.7, .3]))
    add(gettext("Modifiche ai sistemi"), table([gettext("Quando"), gettext("Sistema"), pgettext("registro modifiche", "Modifica"), gettext("Esito")],
        [[f"{timezone.localtime(c.performed_at):%d/%m %H:%M}", c.system, c.title, c.get_outcome_display()] for c in d["changes"]],
        [.13, .2, .47, .2], gettext("Nessuna modifica registrata.")))
    add(gettext("Licenze e contratti: scadenze nei prossimi 60 giorni"), table([gettext("Nome"), gettext("Tipo"), gettext("Fornitore"), gettext("Scadenza")],
        [[c.name, c.get_kind_display(), c.supplier.name if c.supplier else c.vendor or "—", c.end_date.strftime("%d/%m/%Y")]
         for c in d["contracts_soon"]], [.4, .2, .24, .16], gettext("Nessuna scadenza vicina.")))
    if d["renewed"]:
        add(gettext("Rinnovati nel mese"), table([gettext("Nome"), gettext("Nuova scadenza")], [[c.name, c.renewed_to.end_date.strftime("%d/%m/%Y") if c.renewed_to else "—"]
                                                                    for c in d["renewed"]], [.7, .3]))
    if d["maint_runs"]:
        add(gettext("Manutenzioni eseguite"), table([gettext("Data"), gettext("Manutenzione"), gettext("Esito"), gettext("Eseguita da")],
            [[r.performed_at.strftime("%d/%m/%Y"), r.plan.name, r.get_outcome_display(), display_name(r.performed_by)] for r in d["maint_runs"]],
            [.14, .46, .2, .2]))
    if d["meetings"]:
        add(gettext("Riunioni"), table([gettext("Data"), gettext("Riunione"), gettext("Punti")], [[f"{timezone.localtime(m.starts_at):%d/%m/%Y}", m.title, m.items.count()]
                                                            for m in d["meetings"]], [.18, .62, .2]))

    return doc.render(), d


def recipients_for(office):
    own = [x.strip() for x in (office.report_recipients or "").replace(";", ",").split(",") if "@" in x]
    return own or recipients()


def recipients(cfg=None):
    cfg = cfg or SiteConfig.get()
    return [x.strip() for x in (cfg.report_recipients or "").replace(";", ",").split(",") if "@" in x]


def send_report(year, month, user=None, to=None, office=None):
    cfg = SiteConfig.get()
    to = to or (recipients_for(office) if office else recipients(cfg))
    if not to:
        return 0
    pdf, d = build_pdf(year, month, user)
    from .offices import get_current_office
    office = office or get_current_office()
    from .models import Office
    label = f" · {office.name}" if office and Office.objects.filter(active=True).count() > 1 else ""
    msg = EmailMessage(f"[{cfg.site_name}] Report mensile {d['label']}{label}",
                       gettext("In allegato il report di {d}: {done} progetti completati, {d2} attività chiuse, {overdue} progetti in ritardo.\n\n{public_url}/report/").format(d=d['label'].lower(), done=len(d['done']), d2=d['n_tasks_done'], overdue=len(d['overdue']), public_url=cfg.public_url),
                       cfg.email_from or None, to)
    msg.attach(f"report_{year}-{month:02d}.pdf", pdf, "application/pdf")
    return msg.send()


def send_previous_month_if_due(now=None):
    """Chiamata dal worker: il primo giorno del mese manda il report del mese precedente, uno per ufficio, una volta sola."""
    from .models import Office
    from .offices import use_office

    cfg = SiteConfig.get()
    if not cfg.report_enabled:
        return False
    now = now or timezone.localtime()
    if now.day > 3:  # se il server era spento il primo del mese, recupera nei giorni successivi
        return False
    prev = (now.date().replace(day=1) - timedelta(days=1))
    sent = False
    for office in Office.objects.filter(active=True):
        to = recipients_for(office)
        period = f"{prev.year}-{prev.month:02d}-o{office.pk}"
        if not to or ReportLog.objects.filter(period=period).exists():
            continue
        try:
            with use_office(office):
                if send_report(prev.year, prev.month, to=to, office=office):
                    ReportLog.objects.create(period=period, recipients=", ".join(to))
                    sent = True
        except Exception:
            log.exception("Invio del report mensile non riuscito (%s)", office)
    return sent
