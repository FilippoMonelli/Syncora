"""Registro delle modifiche all'infrastruttura."""
from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.translation import gettext, gettext_lazy

from . import audit
from .forms import UserChoiceField, active_users
from .models import ChangeRecord, Entity, Project
from .utils import filter_by_entity

FIELDS_LOG = ["performed_at", "system", "area", "entities", "kind", "title", "impact", "downtime", "outcome", "performed_by", "project"]


class ChangeForm(forms.ModelForm):
    performed_by = UserChoiceField(queryset=None, required=False, label=gettext_lazy("Eseguita da"), empty_label=gettext_lazy("—"))

    class Meta:
        model = ChangeRecord
        fields = ["performed_at", "system", "area", "entities", "kind", "title", "description", "reason", "impact", "downtime",
                  "rollback", "outcome", "performed_by", "project"]
        widgets = {
            "performed_at": forms.DateTimeInput(attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"),
            "description": forms.Textarea(attrs={"rows": 5}), "reason": forms.Textarea(attrs={"rows": 2}),
            "rollback": forms.Textarea(attrs={"rows": 2}),
            "system": forms.TextInput(attrs={"list": "sistemi"}), "area": forms.TextInput(attrs={"list": "aree"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["performed_by"].queryset = active_users()
        self.fields["project"].queryset = Project.objects.exclude(status=Project.Status.CANCELLED).order_by("title")
        self.fields["project"].empty_label = gettext("Nessuno")
        self.fields["performed_at"].input_formats = ["%Y-%m-%dT%H:%M"]
        from .forms import entities_field
        entities_field(self)



@login_required
def change_list(request):
    q = request.GET.get("q", "").strip()
    system = request.GET.get("sistema", "")
    kind = request.GET.get("tipo", "")
    ente = request.GET.get("ente", "")
    qs = ChangeRecord.objects.select_related("performed_by", "project").prefetch_related("entities")
    qs = filter_by_entity(qs, ente)
    if q:
        qs = qs.filter(Q(title__icontains=q) | Q(system__icontains=q) | Q(description__icontains=q) | Q(reason__icontains=q))
    if system:
        qs = qs.filter(system=system)
    if kind:
        qs = qs.filter(kind=kind)
    systems = ChangeRecord.known_systems()
    return render(request, "core/change_list.html", {
        "changes": qs[:300], "q": q, "system": system, "kind": kind, "systems": systems,
        "kinds": ChangeRecord.Kind.choices, "ente": ente,
        "entities": Entity.objects.filter(active=True)})


@login_required
def change_detail(request, pk):
    c = get_object_or_404(ChangeRecord.objects.select_related("performed_by", "project"), pk=pk)
    history = c.audit_events()
    same_system = ChangeRecord.objects.filter(system=c.system).exclude(pk=c.pk)[:10]
    return render(request, "core/change_detail.html", {"c": c, "history": history, "same_system": same_system})


@login_required
def change_edit(request, pk=None):
    c = get_object_or_404(ChangeRecord, pk=pk) if pk else ChangeRecord()
    tracker = audit.ChangeTracker(c, FIELDS_LOG)
    initial = None
    if not pk:
        initial = {"performed_by": request.user, "performed_at": timezone.localtime().replace(second=0, microsecond=0)}
        if request.GET.get("progetto"):
            initial["project"] = request.GET["progetto"]
        if request.GET.get("sistema"):
            initial["system"] = request.GET["sistema"]
    form = ChangeForm(request.POST or None, instance=c, initial=initial)
    if request.method == "POST" and form.is_valid():
        c = form.save(commit=False)
        if not pk:
            c.created_by = request.user
        c.save()
        if tracker.is_new:
            audit.log(c, request.user, "change", gettext("Registrata modifica su {system}: {title} ({get_outcome_display})").format(system=c.system, title=c.title, get_outcome_display=c.get_outcome_display().lower()))
        else:
            tracker.log_update(c, request.user)
        messages.success(request, gettext("Modifica registrata."))
        return redirect(c)
    return render(request, "core/change_form.html", {"form": form, "c": c, "areas": Project.known_areas(),
                                                     "systems": ChangeRecord.known_systems()})
