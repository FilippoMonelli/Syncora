"""Vista calendario, spostamento delle date e feed iCal."""
import calendar as pycal
from datetime import date, timedelta

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Q
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.translation import gettext
from django.views.decorators.http import require_POST

from . import audit
from .models import Contract, MaintenancePlan, Meeting, Profile, Project, Recurrence, SiteConfig, Task, shift_date
from django.utils.dates import WEEKDAYS_ABBR
from django.utils.formats import date_format

from .utils import display_name

GIORNI = [WEEKDAYS_ABBR[i] for i in range(7)]  # abbreviazioni tradotte da Django (lun… / Mon…)



def collect_events(user, start, end, scope="me", kinds="tutto", include_done=False, projections=True):
    """Eventi tra start ed end (inclusi). Ogni evento è un dict pronto per il template."""
    today = timezone.localdate()
    events = []

    projects = Project.objects.exclude(status=Project.Status.CANCELLED).select_related("owner")
    tasks = Task.objects.exclude(project__status=Project.Status.CANCELLED).select_related("project", "assignee")
    if scope == "me":
        projects = projects.filter(Q(owner=user) | Q(members=user)).distinct()
        tasks = tasks.filter(assignee=user)
    if not include_done:
        projects = projects.exclude(status=Project.Status.DONE)
        tasks = tasks.exclude(status=Task.Status.DONE)

    def add(d, kind, obj, title, sub, done, projected=False, field=None):
        late = not done and not projected and kind != "start" and d < today
        events.append({
            "date": d, "kind": kind, "title": title, "sub": sub, "url": obj.get_absolute_url(),
            "done": done, "late": late, "projected": projected,
            "move": None if projected or done else f"{'p' if isinstance(obj, Project) else 't'}:{obj.pk}:{field}",
            "recurring": bool(obj.recurrence),
        })

    def projected_dates(obj, base):
        if not projections or not obj.recurrence or not base or obj.next_created:
            return
        d = base
        for _ in range(60):
            d = shift_date(d, obj.recurrence)
            if d > end:
                break
            if d >= start:
                yield d

    if kinds in ("tutto", "progetti"):
        for p in projects.filter(Q(due_date__range=(start, end)) | Q(start_date__range=(start, end))
                                 | (Q(recurrence__gt="") & Q(due_date__lte=end))):
            done = p.status == Project.Status.DONE
            if p.start_date and start <= p.start_date <= end and p.start_date != p.due_date:
                add(p.start_date, "start", p, p.title, gettext("inizio progetto") + (f" · {display_name(p.owner)}" if p.owner else ""),
                    done, field="start_date")
            if p.due_date and start <= p.due_date <= end:
                add(p.due_date, "project", p, p.title, gettext("scadenza progetto") + (f" · {display_name(p.owner)}" if p.owner else ""),
                    done, field="due_date")
            if not done:
                for d in projected_dates(p, p.due_date):
                    add(d, "project", p, p.title, gettext("prossima occorrenza prevista ({every})").format(every=Recurrence(p.recurrence).label.lower()),
                        False, projected=True)

    if kinds in ("tutto", "attivita"):
        for t in tasks.filter(Q(due_date__range=(start, end)) | (Q(recurrence__gt="") & Q(due_date__lte=end))):
            done = t.status == Task.Status.DONE
            sub = t.project.title + (f" · {display_name(t.assignee)}" if scope != "me" and t.assignee else "")
            if t.due_date and start <= t.due_date <= end:
                add(t.due_date, "task", t, t.title, sub, done, field="due_date")
            if not done:
                for d in projected_dates(t, t.due_date):
                    add(d, "task", t, t.title, gettext("{project} · ricorrenza prevista").format(project=t.project.title), False, projected=True)

    if kinds in ("tutto", "contratti"):
        cs = Contract.objects.filter(end_date__range=(start, end)).select_related("supplier")
        cs = cs.filter(status=Contract.Status.ACTIVE) if not include_done else cs
        if scope == "me":
            cs = cs.filter(Q(owner=user) | (Q(owner__isnull=True) if user.is_superuser else Q(pk__in=[])))
        for c in cs:
            events.append({
                "date": c.end_date, "kind": "contract", "title": c.name,
                "sub": gettext("scadenza {kind}").format(kind=c.get_kind_display().lower()) + (f" · {c.supplier.name}" if c.supplier else ""),
                "url": c.get_absolute_url(), "done": c.status != Contract.Status.ACTIVE,
                "late": c.status == Contract.Status.ACTIVE and c.end_date < today, "projected": False,
                "move": None, "recurring": False, "uid": f"c{c.pk}",
            })

    if kinds in ("tutto", "attivita"):
        mp = MaintenancePlan.objects.filter(active=True, next_due__range=(start, end))
        if scope == "me":
            mp = mp.filter(owner=user)
        for m in mp:
            events.append({
                "date": m.next_due, "kind": "maintenance", "title": m.name, "sub": gettext("manutenzione") + (f" · {m.system}" if m.system else ""),
                "url": m.get_absolute_url(), "done": False, "late": m.next_due < today, "projected": False,
                "move": None, "recurring": True, "uid": f"mt{m.pk}",
            })
    if kinds == "tutto":
        ms = Meeting.objects.filter(starts_at__date__range=(start, end))
        if scope == "me":
            ms = ms.filter(attendees=user)
        for m in ms.distinct():
            loc = timezone.localtime(m.starts_at)
            events.append({
                "date": loc.date(), "kind": "meeting", "title": f"{loc:%H:%M} {m.title}", "sub": m.location or gettext("riunione"),
                "url": m.get_absolute_url(), "done": m.status == Meeting.Status.HELD, "late": False, "projected": False,
                "move": None, "recurring": False, "uid": f"m{m.pk}",
            })

    order = {"meeting": -1, "start": 0, "project": 1, "contract": 2, "maintenance": 3, "task": 4}
    events.sort(key=lambda e: (e["date"], e["projected"], order[e["kind"]], e["title"].lower()))
    return events


@login_required
def calendar_month(request):
    today = timezone.localdate()
    try:
        y, m = [int(x) for x in request.GET.get("mese", "").split("-")]
        first = date(y, m, 1)
    except (ValueError, TypeError):
        first = today.replace(day=1)
    scope = request.GET.get("chi") or request.session.get("cal_scope", "me")
    scope = scope if scope in ("me", "tutti") else "me"
    request.session["cal_scope"] = scope
    kinds = request.GET.get("cosa", "tutto")
    kinds = kinds if kinds in ("tutto", "progetti", "attivita", "contratti") else "tutto"
    from .roles import can
    technical = can(request.user, "technical")
    if not technical:  # l'amministrativo vede solo le scadenze di licenze e contratti
        kinds, scope = "contratti", "tutti"
    include_done = request.GET.get("completati") == "1"

    weeks = pycal.Calendar(firstweekday=0).monthdatescalendar(first.year, first.month)
    start, end = weeks[0][0], weeks[-1][-1]
    events = collect_events(request.user, start, end, scope, kinds, include_done)
    by_day = {}
    for e in events:
        by_day.setdefault(e["date"], []).append(e)
    grid = [[{"date": d, "in_month": d.month == first.month, "today": d == today, "weekend": d.weekday() >= 5,
              "events": by_day.get(d, [])} for d in week] for week in weeks]

    prev_m = (first - timedelta(days=1)).replace(day=1)
    next_m = (first + timedelta(days=32)).replace(day=1)
    month_events = [e for e in events if e["date"].month == first.month]
    agenda = []
    for e in month_events:
        if not agenda or agenda[-1][0] != e["date"]:
            agenda.append((e["date"], []))
        agenda[-1][1].append(e)

    profile, _ = Profile.objects.get_or_create(user=request.user)
    token = profile.get_calendar_token()
    base = SiteConfig.get().public_url
    feed = f"{base}/calendario/feed/{token}.ics"
    return render(request, "core/calendar.html", {
        "grid": grid, "weekdays": GIORNI, "month_label": date_format(first, "F Y").capitalize(),
        "first": first, "prev": prev_m.strftime("%Y-%m"), "next": next_m.strftime("%Y-%m"),
        "this_month": today.strftime("%Y-%m"), "is_this_month": first.year == today.year and first.month == today.month,
        "scope": scope, "kinds": kinds, "include_done": include_done,
        "agenda": agenda, "n_events": len(month_events),
        "n_late": sum(1 for e in month_events if e["late"]),
        "feed_url": feed, "feed_url_all": feed + "?tutti=1", "technical": technical,
    })


@login_required
@require_POST
def calendar_move(request):
    """Trascinando un evento nel calendario si sposta la data (registrato nella timeline)."""
    try:
        kind, pk, field = request.POST["item"].split(":")
        new_date = date.fromisoformat(request.POST["date"])
    except (KeyError, ValueError):
        return JsonResponse({"ok": False, "error": gettext("Dati non validi")}, status=400)
    if field not in ("due_date", "start_date") or (kind == "t" and field != "due_date"):
        return JsonResponse({"ok": False, "error": gettext("Campo non valido")}, status=400)
    obj = get_object_or_404(Project if kind == "p" else Task, pk=pk)
    project = obj if kind == "p" else obj.project
    from .roles import can_edit_project, can_edit_task
    if not (can_edit_project(request.user, obj) if kind == "p" else can_edit_task(request.user, obj)):
        return JsonResponse({"ok": False, "error": gettext("Puoi spostare solo le date dei progetti in cui sei coinvolto.")}, status=403)
    old = getattr(obj, field)
    if old == new_date:
        return JsonResponse({"ok": True})
    if kind == "p":
        s = new_date if field == "start_date" else obj.start_date
        d = new_date if field == "due_date" else obj.due_date
        if s and d and d < s:
            return JsonResponse({"ok": False, "error": gettext("La scadenza non può essere prima dell'inizio.")}, status=400)
    label = gettext("Scadenza") if field == "due_date" else gettext("Inizio")
    with transaction.atomic():
        setattr(obj, field, new_date)
        obj.save(update_fields=[field, "updated_at"])
        what = gettext("del progetto") if kind == "p" else gettext("dell'attività «{title}»").format(title=obj.title)
        old_s = old.strftime("%d/%m/%Y") if old else "—"
        audit.record(project, request.user, "updated" if kind == "p" else "task_updated",
                     gettext("{label} {what} spostata dal calendario: {old_s} → {new_date:%d/%m/%Y}").format(label=label, what=what, old_s=old_s, new_date=new_date),
                     task=obj if kind == "t" else None,
                     data={"modifiche": [{"campo": label, "prima": old_s, "dopo": new_date.strftime("%d/%m/%Y")}]})
    return JsonResponse({"ok": True})


@login_required
@require_POST
def calendar_regenerate(request):
    profile, _ = Profile.objects.get_or_create(user=request.user)
    profile.get_calendar_token(regenerate=True)
    from django.contrib import messages
    messages.success(request, gettext("Nuovo link creato: quello vecchio non funziona più. Aggiornalo nel tuo calendario."))
    return redirect("calendar")


# --- feed iCal -------------------------------------------------------------------
def _ics_text(s):
    s = str(s or "").replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
    return s.replace("\r\n", "\\n").replace("\n", "\\n")


def _fold(line):
    """Le righe iCal non devono superare 75 byte."""
    out, raw = [], line.encode()
    while len(raw) > 75:
        cut = 75
        while (raw[cut] & 0xC0) == 0x80:  # non spezzare un carattere UTF-8
            cut -= 1
        out.append(raw[:cut].decode())
        raw = b" " + raw[cut:]
    out.append(raw.decode())
    return "\r\n".join(out)


def calendar_feed(request, token):
    profile = Profile.objects.filter(calendar_token=token).select_related("user").first() if token else None
    if not profile or not profile.user.is_active:
        raise Http404()
    user = profile.user
    cfg = SiteConfig.get()
    today = timezone.localdate()
    scope = "tutti" if request.GET.get("tutti") == "1" else "me"
    from .offices import use_office, user_offices
    from .roles import PERMS, role
    events = []
    for office in user_offices(user):  # un feed unico con le scadenze di tutti gli uffici dell'utente
        with use_office(office):
            if role(user, office) is None:
                continue
            technical = "technical" in PERMS.get(role(user, office), set())
            events += collect_events(user, today - timedelta(days=90), today + timedelta(days=400),
                                     scope if technical else "tutti", "tutto" if technical else "contratti",
                                     include_done=False, projections=False)
    host = (cfg.public_url.split("//")[-1].split("/")[0]) or "syncora"
    stamp = timezone.now().strftime("%Y%m%dT%H%M%SZ")
    lines = [
        "BEGIN:VCALENDAR", "VERSION:2.0", f"PRODID:-//{_ics_text(cfg.site_name)}//IT//",
        "CALSCALE:GREGORIAN", "METHOD:PUBLISH",
        f"X-WR-CALNAME:{_ics_text(cfg.site_name)}" + (" – tutti" if scope == "tutti" else f" – {display_name(user)}"),
        f"X-WR-TIMEZONE:{settings.TIME_ZONE}", "REFRESH-INTERVAL;VALUE=DURATION:PT1H", "X-PUBLISHED-TTL:PT1H",
    ]
    prefix = {"start": "▶ " + gettext("Inizio: "), "project": "⚑ " + gettext("Scadenza progetto: "), "task": "☐ ", "contract": "⌛ " + gettext("Scadenza: "),
              "meeting": "👥 ", "maintenance": "🔧 " + gettext("Manutenzione: ")}
    for e in events:
        uid_kind = e.get("uid") or ("".join(e["move"].split(":")) if e["move"] else e["url"])
        lines += [
            "BEGIN:VEVENT",
            f"UID:{_ics_text(uid_kind)}@{host}",
            f"DTSTAMP:{stamp}",
            f"DTSTART;VALUE=DATE:{e['date']:%Y%m%d}",
            f"DTEND;VALUE=DATE:{e['date'] + timedelta(days=1):%Y%m%d}",
            f"SUMMARY:{_ics_text(prefix[e['kind']] + e['title'])}",
            f"DESCRIPTION:{_ics_text(e['sub'] + chr(10) + cfg.public_url + e['url'])}",
            f"URL:{cfg.public_url}{e['url']}",
            "TRANSP:TRANSPARENT",
            "END:VEVENT",
        ]
    lines.append("END:VCALENDAR")
    body = "\r\n".join(_fold(line) for line in lines) + "\r\n"
    resp = HttpResponse(body, content_type="text/calendar; charset=utf-8")
    resp["Content-Disposition"] = 'inline; filename="syncora.ics"'
    return resp
