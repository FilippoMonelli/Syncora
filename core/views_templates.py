"""Modelli di progetto: liste di attività riutilizzabili."""
from datetime import timedelta

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Count
from django.forms import inlineformset_factory
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.translation import gettext, gettext_lazy
from django.views.decorators.http import require_POST

from . import audit
from .forms import DateInput, UserChoiceField, active_users
from .models import Project, ProjectTemplate, Task, TemplateTask
from .notifications import notify_project_owner, notify_task_assigned
from .utils import display_name


class TemplateForm(forms.ModelForm):
    class Meta:
        model = ProjectTemplate
        fields = ["name", "area", "priority", "duration_days", "recurrence", "description"]
        widgets = {"description": forms.Textarea(attrs={"rows": 3}), "area": forms.TextInput(attrs={"list": "aree"})}


class TemplateTaskForm(forms.ModelForm):
    assignee = UserChoiceField(queryset=None, required=False, label=gettext_lazy("Assegnata a"), empty_label=gettext_lazy("—"))

    class Meta:
        model = TemplateTask
        fields = ["title", "offset_days", "assignee", "estimated_hours", "after_previous"]
        widgets = {
            "title": forms.TextInput(attrs={"placeholder": gettext_lazy("Attività")}),
            "offset_days": forms.NumberInput(attrs={"placeholder": gettext_lazy("giorni"), "min": 0}),
            "estimated_hours": forms.NumberInput(attrs={"placeholder": gettext_lazy("ore"), "step": "0.5", "min": 0}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["assignee"].queryset = active_users()


TaskFormSet = inlineformset_factory(ProjectTemplate, TemplateTask, form=TemplateTaskForm, extra=3, can_delete=True)


class UseTemplateForm(forms.Form):
    title = forms.CharField(label=gettext_lazy("Titolo del nuovo progetto"), max_length=200)
    code = forms.CharField(label=gettext_lazy("Codice"), max_length=30, required=False)
    start_date = forms.DateField(label=gettext_lazy("Inizio"), widget=DateInput())
    owner = UserChoiceField(queryset=None, required=False, label=gettext_lazy("Responsabile"), empty_label=gettext_lazy("Nessuno (da assegnare)"))
    area = forms.CharField(label=gettext_lazy("Area / Ente"), max_length=100, required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["owner"].queryset = active_users()


@login_required
def template_list(request):
    templates = ProjectTemplate.objects.annotate(n=Count("tasks")).order_by("name")
    return render(request, "core/template_list.html", {"templates": templates})


@login_required
def template_edit(request, pk=None):
    tpl = get_object_or_404(ProjectTemplate, pk=pk) if pk else ProjectTemplate()
    form = TemplateForm(request.POST or None, instance=tpl)
    formset = TaskFormSet(request.POST or None, instance=tpl, prefix="t")
    if request.method == "POST" and form.is_valid() and formset.is_valid():
        with transaction.atomic():
            tpl = form.save(commit=False)
            if not tpl.pk:
                tpl.created_by = request.user
            tpl.save()
            formset.instance = tpl
            formset.save(commit=False)  # prepara deleted_objects
            for obj in formset.deleted_objects:
                obj.delete()
            # l'ordine è quello delle righe nel modulo
            order = 0
            for f in formset.ordered_forms if formset.can_order else formset.forms:
                if f in formset.deleted_forms or not f.cleaned_data or not f.cleaned_data.get("title"):
                    continue
                obj = f.instance
                obj.template = tpl
                obj.order = order
                order += 1
                obj.save()
        messages.success(request, gettext("Modello salvato."))
        return redirect("template_list")
    return render(request, "core/template_form.html", {"form": form, "formset": formset, "tpl": tpl, "areas": Project.known_areas()})


@login_required
@require_POST
def template_delete(request, pk):
    tpl = get_object_or_404(ProjectTemplate, pk=pk)
    tpl.delete()
    messages.success(request, gettext("Modello «{name}» eliminato.").format(name=tpl.name))
    return redirect("template_list")


def create_project_from_template(tpl, user, title, start, owner=None, area="", code=""):
    """Crea progetto e attività dal modello. Ritorna il progetto."""
    project = Project.objects.create(
        title=title, code=code, area=area or tpl.area, description=tpl.description, owner=owner,
        priority=tpl.priority, start_date=start,
        due_date=start + timedelta(days=tpl.duration_days) if tpl.duration_days else None,
        recurrence=tpl.recurrence, status=Project.Status.PLANNED, created_by=user,
    )
    audit.record(project, user, "created", gettext("Progetto creato dal modello «{name}»: «{title}»").format(name=tpl.name, title=title),
                 data={"modello": tpl.name})
    previous = None
    for tt in tpl.tasks.all():
        t = Task.objects.create(
            project=project, title=tt.title, description=tt.description, assignee=tt.assignee,
            estimated_hours=tt.estimated_hours, created_by=user,
            due_date=start + timedelta(days=tt.offset_days) if tt.offset_days is not None else None,
        )
        if tt.after_previous and previous:
            t.depends_on_tasks.add(previous)
        audit.record(project, user, "task_created", gettext("Nuova attività «{title}»").format(title=t.title)
                     + (gettext(", assegnata a {display_name}").format(display_name=display_name(t.assignee)) if t.assignee else "")
                     + (gettext(", scadenza {due_date:%d/%m/%Y}").format(due_date=t.due_date) if t.due_date else ""), task=t)
        if t.assignee:
            project.members.add(t.assignee)
            transaction.on_commit(lambda t=t: notify_task_assigned(t, user))
        previous = t
    if owner:
        transaction.on_commit(lambda: notify_project_owner(project, user))
    return project


@login_required
def template_use(request, pk):
    tpl = get_object_or_404(ProjectTemplate, pk=pk)
    today = timezone.localdate()
    form = UseTemplateForm(request.POST or None, initial={
        "title": tpl.name, "start_date": today, "owner": request.user, "area": tpl.area})
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        with transaction.atomic():
            project = create_project_from_template(tpl, request.user, d["title"], d["start_date"], d["owner"],
                                                   d["area"], d["code"])
        messages.success(request, gettext("Progetto creato dal modello con {count} attività.").format(count=project.tasks.count()))
        return redirect(project)
    preview = []
    for tt in tpl.tasks.select_related("assignee"):
        preview.append({"t": tt, "due": today + timedelta(days=tt.offset_days) if tt.offset_days is not None else None})
    return render(request, "core/template_use.html", {"tpl": tpl, "form": form, "preview": preview})


@login_required
@require_POST
def template_from_project(request, pk):
    project = get_object_or_404(Project, pk=pk)
    with transaction.atomic():
        tpl = ProjectTemplate.objects.create(
            name=project.title, description=project.description, area=project.area, priority=project.priority,
            duration_days=(project.due_date - project.start_date).days if project.start_date and project.due_date else None,
            recurrence=project.recurrence, created_by=request.user,
        )
        previous_ids = {}
        for i, t in enumerate(project.tasks.order_by("created_at", "id")):
            offset = (t.due_date - project.start_date).days if t.due_date and project.start_date else None
            deps = list(t.depends_on_tasks.values_list("pk", flat=True))
            TemplateTask.objects.create(
                template=tpl, title=t.title, description=t.description, assignee=t.assignee,
                estimated_hours=t.estimated_hours, offset_days=offset if offset is None or offset >= 0 else 0,
                after_previous=bool(deps) and deps == [previous_ids.get(i - 1)], order=i,
            )
            previous_ids[i] = t.pk
    messages.success(request, gettext("Modello creato dal progetto: controllalo e sistemalo se serve."))
    return redirect("template_edit", pk=tpl.pk)
