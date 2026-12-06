"""Manutenzioni programmate: controlli periodici con checklist ed esito registrato a ogni esecuzione."""
from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.translation import gettext, gettext_lazy
from django.views.decorators.http import require_POST

from . import audit
from .forms import DateInput, UserChoiceField, active_users, entities_field
from .models import Article, ChangeRecord, Entity, MaintenancePlan, MaintenanceRun, shift_date
from .utils import filter_by_entity



class PlanForm(forms.ModelForm):
    owner = UserChoiceField(queryset=None, required=False, label=gettext_lazy("Responsabile"), empty_label=gettext_lazy("Nessuno"))

    class Meta:
        model = MaintenancePlan
        fields = ["name", "system", "entities", "recurrence", "next_due", "owner", "notice_days", "checklist",
                  "instructions", "active"]
        widgets = {"next_due": DateInput(), "checklist": forms.Textarea(attrs={
            "rows": 6, "placeholder": gettext_lazy("Verificare l'esito dei job della notte\nRipristinare un file di prova\nControllare lo spazio libero")}),
            "system": forms.TextInput(attrs={"list": "sistemi"})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["owner"].queryset = active_users()
        self.fields["instructions"].queryset = Article.objects.exclude(kind=Article.Kind.SECTION).order_by("title")
        self.fields["instructions"].empty_label = gettext("Nessuna")
        self.fields["instructions"].required = False
        entities_field(self)


class RunForm(forms.ModelForm):
    class Meta:
        model = MaintenanceRun
        fields = ["performed_at", "outcome", "duration_minutes", "notes"]
        widgets = {"performed_at": DateInput(), "notes": forms.Textarea(attrs={"rows": 3, "placeholder": gettext_lazy("Cosa è emerso? Anomalie, valori letti…")})}

    def clean_performed_at(self):
        d = self.cleaned_data["performed_at"]
        if d > timezone.localdate():
            raise forms.ValidationError(gettext("Non si registra un'esecuzione nel futuro."))
        return d


@login_required
def maintenance_list(request):
    show = request.GET.get("mostra", "attive")
    ente = request.GET.get("ente", "")
    qs = MaintenancePlan.objects.select_related("owner").prefetch_related("entities")
    if show == "attive":
        qs = qs.filter(active=True)
    elif show == "disattivate":
        qs = qs.filter(active=False)
    qs = filter_by_entity(qs, ente)
    plans = list(qs)
    for p in plans:
        p.last_run = next((r for r in MaintenanceRun.objects.filter(plan=p)[:1]), None)
    return render(request, "core/maintenance_list.html", {
        "plans": plans, "show": show, "ente": ente, "entities": Entity.objects.filter(active=True),
        "n_late": sum(1 for p in plans if p.state == "late"), "n_soon": sum(1 for p in plans if p.state == "soon")})


@login_required
def maintenance_edit(request, pk=None):
    plan = get_object_or_404(MaintenancePlan, pk=pk) if pk else MaintenancePlan()
    initial = {"next_due": timezone.localdate(), "owner": request.user} if not pk else None
    form = PlanForm(request.POST or None, instance=plan, initial=initial)
    if request.method == "POST" and form.is_valid():
        plan = form.save(commit=False)
        if not pk:
            plan.created_by = request.user
        plan.save()
        form.save_m2m()
        audit.log(plan, request.user, "updated" if pk else "created",
                  (gettext("Modificata") if pk else gettext("Creata")) + gettext(" la manutenzione «{name}» ({get_recurrence_display}, prossima il {next_due:%d/%m/%Y})").format(name=plan.name, get_recurrence_display=plan.get_recurrence_display().lower(), next_due=plan.next_due))
        messages.success(request, gettext("Manutenzione salvata."))
        return redirect(plan)
    return render(request, "core/maintenance_form.html", {"form": form, "plan": plan, "systems": ChangeRecord.known_systems()})


@login_required
def maintenance_detail(request, pk):
    plan = get_object_or_404(MaintenancePlan.objects.select_related("owner", "instructions"), pk=pk)
    form = RunForm(request.POST or None, initial={"performed_at": timezone.localdate()})
    items = plan.checklist_items
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            run = form.save(commit=False)
            run.plan, run.performed_by = plan, request.user
            run.results = [{"item": it, "done": request.POST.get(f"chk_{i}") == "1"} for i, it in enumerate(items)]
            run.save()
            old_due = plan.next_due
            nxt = shift_date(plan.next_due, plan.recurrence)
            while nxt <= run.performed_at:
                nxt = shift_date(nxt, plan.recurrence)
            plan.next_due = nxt
            plan.save(update_fields=["next_due"])
            missing = [r["item"] for r in run.results if not r["done"]]
            audit.log(plan, request.user, "run", gettext("Eseguita il {performed_at:%d/%m/%Y}: {get_outcome_display}").format(performed_at=run.performed_at, get_outcome_display=run.get_outcome_display().lower())
                      + (gettext("; controlli non fatti: {join}").format(join=', '.join(missing)) if missing else "")
                      + (f". {run.notes}" if run.notes else "") + gettext(". Prossima: {nxt:%d/%m/%Y}").format(nxt=nxt),
                      {"esito": run.outcome, "scadenza_precedente": old_due.isoformat(), "prossima": nxt.isoformat()})
        if run.outcome != MaintenanceRun.Outcome.OK and request.POST.get("log_change"):
            ch = ChangeRecord.objects.create(system=plan.system or plan.name, kind=ChangeRecord.Kind.OTHER,
                                             title=gettext("Anomalia nella manutenzione «{name}»").format(name=plan.name), description=run.notes,
                                             outcome=ChangeRecord.Outcome.ISSUES, performed_by=request.user, created_by=request.user)
            ch.entities.set(plan.entities.all())
        messages.success(request, gettext("Esecuzione registrata. Prossima scadenza: {next_due:%d/%m/%Y}.").format(next_due=plan.next_due))
        return redirect(plan)
    return render(request, "core/maintenance_detail.html", {
        "plan": plan, "form": form, "items": list(enumerate(items)), "runs": plan.runs.select_related("performed_by")[:30]})


@login_required
@require_POST
def maintenance_skip(request, pk):
    """Rimanda la manutenzione al periodo successivo senza eseguirla (resta traccia nello storico)."""
    plan = get_object_or_404(MaintenancePlan, pk=pk)
    old = plan.next_due
    plan.next_due = shift_date(plan.next_due, plan.recurrence)
    plan.save(update_fields=["next_due"])
    audit.log(plan, request.user, "skip", gettext("Saltata la scadenza del {old:%d/%m/%Y}: {get}").format(old=old, get=request.POST.get('reason', '').strip() or gettext('senza motivo indicato')))
    messages.success(request, gettext("Rimandata al {next_due:%d/%m/%Y}.").format(next_due=plan.next_due))
    return redirect(plan)
