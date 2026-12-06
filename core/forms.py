from django import forms
from django.db import models
from django.contrib.auth import get_user_model
from django.utils.translation import gettext, gettext_lazy

from . import services
from .models import Attachment, LogEntry, Profile, Project, SiteConfig, Task
from .utils import display_name

User = get_user_model()


class UserChoiceField(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        return display_name(obj)


class UserMultipleChoiceField(forms.ModelMultipleChoiceField):
    def label_from_instance(self, obj):
        return display_name(obj)


def entities_field(form):
    """Comuni attivi (più quelli già scelti); il campo sparisce se non ci sono Comuni."""
    from .models import Entity
    f = form.fields.get("entities")
    if f is None:
        return
    current = form.instance.pk and list(form.instance.entities.values_list("pk", flat=True)) or []
    f.queryset = Entity.objects.filter(models.Q(active=True) | models.Q(pk__in=current))
    f.widget = forms.CheckboxSelectMultiple(attrs={"class": "chips"})
    f.widget.choices = f.choices
    f.required = False
    if not f.queryset.exists():
        del form.fields["entities"]


def active_users():
    """Utenti attivi dell'ufficio corrente (più quelli non ancora assegnati a nessun ufficio)."""
    from django.db.models import Q

    from .offices import get_current_office
    qs = User.objects.filter(is_active=True)
    office = get_current_office()
    if office is not None:
        qs = qs.filter(Q(memberships__office=office) | Q(memberships__isnull=True) | Q(is_superuser=True)).distinct()
    return qs.order_by("first_name", "last_name", "username")


class DateInput(forms.DateInput):
    input_type = "date"

    def __init__(self, **kwargs):
        super().__init__(format="%Y-%m-%d", **kwargs)


class DependencyField(forms.MultipleChoiceField):
    def __init__(self, **kwargs):
        super().__init__(
            label=gettext("Inizia dopo"),
            required=False,
            help_text=gettext("Progetti o attività che devono essere completati prima. Clicca per aggiungere o togliere."),
            widget=forms.SelectMultiple(attrs={"size": 7}),
            **kwargs,
        )


class DependencyFormMixin:
    """Aggiunge il campo 'Inizia dopo' e controlla che non ci siano cicli."""

    def _init_dependencies(self):
        self.fields["depends_on"] = DependencyField()
        self.fields["depends_on"].choices = services.dependency_choices(exclude=self.instance if self.instance.pk else None)
        self.initial.setdefault("depends_on", services.current_dependency_values(self.instance))

    def clean_depends_on(self):
        values = self.cleaned_data.get("depends_on") or []
        pids, tids = services._parse(values)
        if self.instance.pk and services.creates_cycle(self.instance, pids, tids):
            raise forms.ValidationError(gettext("Non si può: si creerebbe un giro chiuso di dipendenze."))
        return values


class ProjectForm(DependencyFormMixin, forms.ModelForm):
    owner = UserChoiceField(queryset=User.objects.none(), required=False, label=gettext_lazy("Responsabile"))
    members = UserMultipleChoiceField(
        queryset=User.objects.none(), required=False, label=gettext_lazy("Persone coinvolte"),
        widget=forms.SelectMultiple(attrs={"size": 6}),
    )

    class Meta:
        model = Project
        fields = ["title", "code", "area", "entities", "description", "owner", "members", "status", "priority",
                  "start_date", "due_date", "recurrence"]
        widgets = {
            "start_date": DateInput(),
            "due_date": DateInput(),
            "description": forms.Textarea(attrs={"rows": 4}),
            "area": forms.TextInput(attrs={"list": "aree"}),
            "entities": forms.CheckboxSelectMultiple(attrs={"class": "chips"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        entities_field(self)
        self.fields["owner"].queryset = active_users()
        self.fields["owner"].empty_label = gettext("Nessuno (da assegnare)")
        self.fields["members"].queryset = active_users()
        self.fields["recurrence"].help_text = gettext("Quando lo completi, viene creata in automatico la prossima occorrenza con le date spostate.")
        self._init_dependencies()

    def clean(self):
        data = super().clean()
        s, d = data.get("start_date"), data.get("due_date")
        if s and d and d < s:
            self.add_error("due_date", gettext("La scadenza è prima della data di inizio."))
        return data


class TaskForm(DependencyFormMixin, forms.ModelForm):
    assignee = UserChoiceField(queryset=User.objects.none(), required=False, label=gettext_lazy("Assegnato a"))

    class Meta:
        model = Task
        fields = ["title", "assignee", "due_date", "priority", "status", "recurrence", "estimated_hours", "description"]
        widgets = {
            "due_date": DateInput(),
            "description": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["assignee"].queryset = active_users()
        self.fields["assignee"].empty_label = gettext("Nessuno (da assegnare)")
        self.fields["recurrence"].help_text = gettext("Quando la segni come fatta, viene ricreata con la scadenza successiva.")
        self._init_dependencies()


class QuickTaskForm(forms.ModelForm):
    assignee = UserChoiceField(queryset=User.objects.none(), required=False, label=gettext_lazy("Assegnato a"), empty_label=gettext_lazy("Nessuno"))

    class Meta:
        model = Task
        fields = ["title", "assignee", "due_date"]
        widgets = {
            "title": forms.TextInput(attrs={"placeholder": gettext_lazy("Nuova attività…")}),
            "due_date": DateInput(),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["assignee"].queryset = active_users()


class LogEntryForm(forms.ModelForm):
    class Meta:
        model = LogEntry
        fields = ["kind", "text"]
        widgets = {"text": forms.Textarea(attrs={"rows": 3, "data-mentions": "1",
                                                 "placeholder": gettext_lazy("Cosa è successo? Aggiornamenti, decisioni, problemi… usa @ per avvisare un collega")})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["kind"].choices = [c for c in LogEntry.Kind.choices if c[0] != LogEntry.Kind.SYSTEM]


class AttachmentForm(forms.ModelForm):
    class Meta:
        model = Attachment
        fields = ["file", "description"]
        widgets = {"description": forms.TextInput(attrs={"placeholder": gettext_lazy("Descrizione (facoltativa)")})}


class ProfileForm(forms.ModelForm):
    first_name = forms.CharField(label=gettext_lazy("Nome"), required=False)
    last_name = forms.CharField(label=gettext_lazy("Cognome"), required=False)
    email = forms.EmailField(label=gettext_lazy("Email"), required=False)

    class Meta:
        model = Profile
        fields = ["theme", "language", "notify_email", "daily_digest"]
        widgets = {"theme": forms.RadioSelect}


class ImportUploadForm(forms.Form):
    file = forms.FileField(label=gettext_lazy("File Excel o CSV"), help_text=gettext_lazy("Formati .xlsx, .xls o .csv. Un cronoprogramma con un "
                           "foglio per periodo viene riconosciuto da solo."))

    def clean_file(self):
        f = self.cleaned_data["file"]
        if not f.name.lower().endswith((".xlsx", ".xlsm", ".xls", ".csv")):
            raise forms.ValidationError(gettext("Carica un file .xlsx, .xls o .csv"))
        return f


class VerifyForm(forms.Form):
    file = forms.FileField(label=gettext_lazy("PDF esportato da verificare"))


class _PasswordField(forms.CharField):
    def __init__(self, **kwargs):
        super().__init__(required=False, strip=False, widget=forms.PasswordInput(render_value=False, attrs={
            "autocomplete": "new-password", "placeholder": gettext("Lascia vuoto per non cambiarla")}), **kwargs)


class GeneralSettingsForm(forms.ModelForm):
    class Meta:
        model = SiteConfig
        fields = ["site_name", "org_name", "site_url"]


class MailSettingsForm(forms.ModelForm):
    email_password = _PasswordField(label=gettext_lazy("Password"))
    clear_email_password = forms.BooleanField(label=gettext_lazy("Cancella la password salvata"), required=False)

    class Meta:
        model = SiteConfig
        fields = ["email_enabled", "email_host", "email_port", "email_security", "email_user",
                  "email_from", "reminder_hour", "reminder_days", "report_enabled", "report_recipients"]
        widgets = {"report_recipients": forms.Textarea(attrs={"rows": 2, "placeholder": gettext_lazy("responsabile@ente.it, segreteria@ente.it")})}

    def clean_reminder_hour(self):
        h = self.cleaned_data["reminder_hour"]
        if not 0 <= h <= 23:
            raise forms.ValidationError(gettext("Un'ora tra 0 e 23."))
        return h

    def clean(self):
        data = super().clean()
        if data.get("email_enabled") and not data.get("email_host"):
            self.add_error("email_host", gettext("Indica il server di posta."))
        return data

    def save(self, commit=True):
        obj = super().save(commit=False)
        if self.cleaned_data.get("clear_email_password"):
            obj.email_password = ""
        elif self.cleaned_data.get("email_password"):
            obj.email_password = self.cleaned_data["email_password"]
        if commit:
            obj.save()
        return obj


class LdapSettingsForm(forms.ModelForm):
    ldap_bind_password = _PasswordField(label=gettext_lazy("Password dell'utente di servizio"))
    clear_ldap_bind_password = forms.BooleanField(label=gettext_lazy("Cancella la password salvata"), required=False)

    class Meta:
        model = SiteConfig
        fields = ["ldap_enabled", "ldap_server_uri", "ldap_start_tls", "ldap_ignore_cert", "ldap_bind_dn",
                  "ldap_user_base_dn", "ldap_user_filter", "ldap_attr_first_name", "ldap_attr_last_name",
                  "ldap_attr_email", "ldap_group_base_dn", "ldap_group_type", "ldap_require_group", "ldap_admin_group",
                  "ldap_group_manager", "ldap_group_technician", "ldap_group_admin_staff"]

    def clean(self):
        data = super().clean()
        if data.get("ldap_enabled"):
            for f in ("ldap_server_uri", "ldap_user_base_dn"):
                if not data.get(f):
                    self.add_error(f, gettext("Necessario se LDAP è attivo."))
        flt = data.get("ldap_user_filter") or ""
        if flt and "%(user)s" not in flt:
            self.add_error("ldap_user_filter", gettext("Il filtro deve contenere %(user)s"))
        return data

    def save(self, commit=True):
        obj = super().save(commit=False)
        if self.cleaned_data.get("clear_ldap_bind_password"):
            obj.ldap_bind_password = ""
        elif self.cleaned_data.get("ldap_bind_password"):
            obj.ldap_bind_password = self.cleaned_data["ldap_bind_password"]
        if commit:
            obj.save()
        return obj
