"""Riunioni dell'ufficio: ordine del giorno dai progetti, verbale, decisioni nel diario."""
from datetime import timedelta

from django import forms
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.mail import EmailMessage
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.translation import gettext, gettext_lazy
from django.views.decorators.http import require_POST

from . import audit
from .forms import DateInput, UserChoiceField, UserMultipleChoiceField, active_users
from .models import Contract, LogEntry, Meeting, MeetingAction, MeetingItem, Project, SiteConfig, Task
from .notifications import notify_task_assigned
from .pdf import pdf_response
from .utils import display_name

User = get_user_model()



class MeetingForm(forms.ModelForm):
    attendees = UserMultipleChoiceField(queryset=None, required=False, label=gettext_lazy("Partecipanti"),
                                        widget=forms.CheckboxSelectMultiple)

    class Meta:
        model = Meeting
        fields = ["title", "starts_at", "location", "attendees"]
        widgets = {"starts_at": forms.DateTimeInput(attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M")}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["attendees"].queryset = active_users()
        self.fields["starts_at"].input_formats = ["%Y-%m-%dT%H:%M"]


class ActionForm(forms.Form):
    title = forms.CharField(max_length=250, widget=forms.TextInput(attrs={"placeholder": gettext_lazy("Cosa va fatto")}))
    assignee = UserChoiceField(queryset=None, required=False, empty_label=gettext_lazy("Chi?"))
    due_date = forms.DateField(required=False, widget=DateInput())
    project = forms.ModelChoiceField(queryset=None, required=False, empty_label=gettext_lazy("Progetto…"))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["assignee"].queryset = active_users()
        self.fields["project"].queryset = Project.objects.filter(status__in=Project.OPEN_STATUSES).order_by("title")


def agenda_candidates(since=None):
    """Punti proposti per l'ordine del giorno, presi dallo stato dei progetti."""
    today = timezone.localdate()
    since = since or (timezone.now() - timedelta(days=14))
    open_p = Project.objects.filter(status__in=Project.OPEN_STATUSES).select_related("owner")
    out = []
    for p in open_p.filter(due_date__lt=today).order_by("due_date"):
        out.append(("late", p, None, p.title, gettext("in ritardo dal {due_date:%d/%m} · {display_name}").format(due_date=p.due_date, display_name=display_name(p.owner))))
    for p in open_p.filter(due_date__gte=today, due_date__lte=today + timedelta(days=14)).order_by("due_date"):
        out.append(("due", p, None, p.title, gettext("scade il {due_date:%d/%m} · {progress}% fatto").format(due_date=p.due_date, progress=p.progress)))
    for p in open_p.filter(status=Project.Status.ON_HOLD).exclude(due_date__lt=today):
        reason = ", ".join(str(b) for b in p.blockers()) or "in attesa"
        out.append(("waiting", p, None, p.title, gettext("in attesa: {reason}").format(reason=reason)[:240]))
    for p in Project.objects.filter(status=Project.Status.DONE, completed_at__gte=since).order_by("completed_at"):
        out.append(("done", p, None, p.title, gettext("completato il {localtime:%d/%m}").format(localtime=timezone.localtime(p.completed_at))))
    from .models import MaintenancePlan
    for mp in MaintenancePlan.objects.filter(active=True, next_due__lt=today).order_by("next_due"):
        out.append(("late", None, None, gettext("Manutenzione: {name}").format(name=mp.name), gettext("da fare dal {next_due:%d/%m} · {display_name}").format(next_due=mp.next_due, display_name=display_name(mp.owner))))
    for c in Contract.objects.filter(status=Contract.Status.ACTIVE).order_by("end_date"):
        if c.state in ("expired", "expiring"):
            out.append(("contract", None, c, c.name, (gettext("scaduto il ") if c.state == "expired" else gettext("scade il ")) + f"{c.end_date:%d/%m/%Y}"))
    return out


@login_required
def meeting_list(request):
    now = timezone.now()
    return render(request, "core/meeting_list.html", {
        "upcoming": Meeting.objects.filter(status=Meeting.Status.PLANNED).order_by("starts_at"),
        "past": Meeting.objects.filter(status=Meeting.Status.HELD).order_by("-starts_at")[:30],
        "now": now})


@login_required
def meeting_create(request):
    last = Meeting.objects.filter(status=Meeting.Status.HELD).order_by("-starts_at").first()
    candidates = agenda_candidates(last.starts_at if last else None)
    start = (timezone.localtime() + timedelta(days=1)).replace(hour=9, minute=30, second=0, microsecond=0)
    form = MeetingForm(request.POST or None, initial={
        "starts_at": start, "attendees": list(active_users().values_list("pk", flat=True))})
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            m = form.save(commit=False)
            m.created_by = request.user
            m.save()
            form.save_m2m()
            order = 0
            for i, (kind, p, c, title, ctx) in enumerate(candidates):
                if request.POST.get(f"cand_{i}"):
                    MeetingItem.objects.create(meeting=m, project=p, contract=c, kind=kind, title=title, context=ctx, order=order)
                    order += 1
            for line in request.POST.get("free", "").splitlines():
                if line.strip():
                    MeetingItem.objects.create(meeting=m, kind=MeetingItem.Kind.FREE, title=line.strip()[:250], order=order)
                    order += 1
        messages.success(request, gettext("Riunione creata con l'ordine del giorno."))
        return redirect(m)
    groups = {}
    for i, cand in enumerate(candidates):
        groups.setdefault(cand[0], []).append((i, cand))
    labels = dict(MeetingItem.Kind.choices)
    return render(request, "core/meeting_form.html", {
        "form": form, "groups": [(labels[k], k, v) for k, v in groups.items()], "last": last})


def _save_notes(m, request):
    if "notes" in request.POST:
        m.notes = request.POST.get("notes", "")
        m.save(update_fields=["notes"])
    items = list(m.items.all())
    for it in items:
        val = request.POST.get(f"notes_{it.pk}")
        if val is not None and val != it.notes:
            it.notes = val
            it.save(update_fields=["notes"])
    if request.POST.get("new_item", "").strip():
        MeetingItem.objects.create(meeting=m, kind=MeetingItem.Kind.FREE, title=request.POST["new_item"].strip()[:250],
                                   order=len(items))


@login_required
def meeting_detail(request, pk):
    m = get_object_or_404(Meeting.objects.prefetch_related("attendees"), pk=pk)
    items = list(m.items.select_related("project", "contract").prefetch_related("actions__task__assignee"))
    if request.method == "POST" and request.POST.get("save_notes"):
        _save_notes(m, request)
        messages.success(request, gettext("Verbale salvato."))
        return redirect(m)
    return render(request, "core/meeting_detail.html", {
        "m": m, "items": items, "action_form": ActionForm(), "editable": m.status == Meeting.Status.PLANNED})


@login_required
@require_POST
def meeting_action(request, pk, item):
    """Crea un'attività vera a partire da un punto della riunione."""
    m = get_object_or_404(Meeting, pk=pk)
    it = get_object_or_404(MeetingItem, pk=item, meeting=m)
    form = ActionForm(request.POST)
    if form.is_valid():
        d = form.cleaned_data
        project = it.project or d["project"]
        if not project:
            messages.error(request, gettext("Scegli in quale progetto mettere l'attività."))
            return redirect(m)
        with transaction.atomic():
            t = Task.objects.create(project=project, title=d["title"], assignee=d["assignee"], due_date=d["due_date"],
                                    created_by=request.user, description=gettext("Decisa nella riunione del {localtime:%d/%m/%Y}.").format(localtime=timezone.localtime(m.starts_at)))
            MeetingAction.objects.create(item=it, task=t)
            audit.record(project, request.user, "task_created",
                         gettext("Nuova attività «{title}» decisa nella riunione del {localtime:%d/%m/%Y}").format(title=t.title, localtime=timezone.localtime(m.starts_at))
                         + (gettext(", assegnata a {display_name}").format(display_name=display_name(t.assignee)) if t.assignee else ""), task=t)
            if t.assignee:
                project.members.add(t.assignee)
                transaction.on_commit(lambda: notify_task_assigned(t, request.user))
        messages.success(request, gettext("Attività creata in «{title}».").format(title=project.title))
    return redirect(f"{m.get_absolute_url()}#item-{it.pk}")


@login_required
@require_POST
def meeting_close(request, pk):
    """Chiude la riunione: le decisioni finiscono nel diario dei progetti e il verbale va ai partecipanti."""
    m = get_object_or_404(Meeting, pk=pk, status=Meeting.Status.PLANNED)
    _save_notes(m, request)
    when = timezone.localtime(m.starts_at)
    n = 0
    with transaction.atomic():
        for it in m.items.select_related("project"):
            if it.project and it.notes.strip():
                LogEntry.objects.create(project=it.project, author=request.user, kind=LogEntry.Kind.DECISION,
                                        text=gettext("Riunione del {when:%d/%m/%Y}: {strip}").format(when=when, strip=it.notes.strip()))
                audit.record(it.project, request.user, "log_added",
                             gettext("Diario (decisione, riunione del {when:%d/%m/%Y}): {strip}").format(when=when, strip=it.notes.strip()))
                n += 1
        m.status, m.closed_at = Meeting.Status.HELD, timezone.now()
        m.save(update_fields=["status", "closed_at"])
    sent, to = 0, []
    if request.POST.get("send"):
        pdf = build_minutes_pdf(m)
        to = [u.email for u in m.attendees.all() if u.email]
        if to:
            cfg = SiteConfig.get()
            msg = EmailMessage(f"[{cfg.site_name}] Verbale: {m}",
                               gettext("In allegato il verbale della riunione del {when:%d/%m/%Y}.\n\n{public_url}{get_absolute_url}").format(when=when, public_url=cfg.public_url, get_absolute_url=m.get_absolute_url()),
                               cfg.email_from or None, to)
            msg.attach(f"verbale_{when:%Y-%m-%d}.pdf", pdf, "application/pdf")
            try:
                sent = msg.send()
            except Exception as e:
                messages.error(request, gettext("Verbale non inviato: {e}").format(e=e))
    messages.success(request, gettext("Riunione chiusa. {n} decisioni riportate nel diario dei progetti").format(n=n)
                     + (gettext("; verbale inviato a {to} persone.").format(to=len(to)) if sent else "."))
    return redirect(m)


@login_required
@require_POST
def meeting_reopen(request, pk):
    m = get_object_or_404(Meeting, pk=pk)
    m.status = Meeting.Status.PLANNED
    m.save(update_fields=["status"])
    return redirect(m)


@login_required
@require_POST
def meeting_delete(request, pk):
    m = get_object_or_404(Meeting, pk=pk)
    m.delete()
    messages.success(request, gettext("Riunione eliminata."))
    return redirect("meeting_list")


def build_minutes_pdf(m):
    from reportlab.platypus import KeepTogether, Paragraph

    from .pdf import ACCENT, PdfDocument
    from .pdf import text as _t

    cfg = SiteConfig.get()
    when = timezone.localtime(m.starts_at)
    doc = PdfDocument(gettext("{site_name} · Verbale del {when:%d/%m/%Y}").format(site_name=cfg.site_name, when=when), title=f"Verbale {m}", creator=cfg.site_name)
    body = doc.style("b", 9.8, 13.5, spaceAfter=4)
    small = doc.style("s", 8, 10.5, textColor=doc.small.textColor)
    h2 = doc.style("h2", 11.5, 15, bold=True, textColor=ACCENT, spaceBefore=12, spaceAfter=4)
    h3 = doc.style("h3", 10.2, 13.5, bold=True, spaceBefore=8)
    story = doc.story
    doc.header(cfg.org_name or cfg.site_name, gettext("Verbale · {title}").format(title=m.title),
               when.strftime(gettext("%d/%m/%Y, ore %H:%M")) + (f" · {m.location}" if m.location else ""), kicker_style=small)
    story.append(Paragraph("<b>Partecipanti:</b> " + _t(", ".join(display_name(u) for u in m.attendees.all()) or "—"), body))
    story.append(Paragraph(gettext("Ordine del giorno"), h2))
    labels = dict(MeetingItem.Kind.choices)
    for i, it in enumerate(m.items.select_related("project").prefetch_related("actions__task__assignee"), 1):
        block = [Paragraph(_t(f"{i}. {it.title}"), h3)]
        ctx = labels.get(it.kind, "") + (f" · {it.context}" if it.context else "")
        block.append(Paragraph(_t(ctx), small))
        if it.notes.strip():
            block.append(Paragraph(_t(it.notes.strip()), body))
        for a in it.actions.all():
            if a.task:
                block.append(Paragraph("→ " + _t(f"{a.task.title} — {display_name(a.task.assignee)}"
                                                 + (gettext(", entro il {due_date:%d/%m/%Y}").format(due_date=a.task.due_date) if a.task.due_date else "")), body))
        story.append(KeepTogether(block))
    if m.notes.strip():
        story += [Paragraph(gettext("Altre note"), h2), Paragraph(_t(m.notes.strip()), body)]

    return doc.render()


@login_required
def meeting_pdf(request, pk):
    m = get_object_or_404(Meeting, pk=pk)
    return pdf_response(build_minutes_pdf(m), f"verbale_{timezone.localtime(m.starts_at):%Y-%m-%d}.pdf")
