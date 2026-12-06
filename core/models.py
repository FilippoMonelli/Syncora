import hashlib
import json
import os

from .offices import OfficeManager, ProjectOfficeManager, TaskOfficeManager
from .utils import distinct_values
from datetime import timedelta
from datetime import timezone as dt_timezone

from django.conf import settings
from django.db import models
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext, gettext_lazy, pgettext_lazy

User = settings.AUTH_USER_MODEL


class Recurrence(models.TextChoices):
    NONE = "", gettext_lazy("Non si ripete")
    WEEKLY = "weekly", gettext_lazy("Ogni settimana")
    MONTHLY = "monthly", gettext_lazy("Ogni mese")
    QUARTERLY = "quarterly", gettext_lazy("Ogni 3 mesi")
    SEMIANNUAL = "semiannual", gettext_lazy("Ogni 6 mesi")
    YEARLY = "yearly", gettext_lazy("Ogni anno")


def add_months(d, months):
    import calendar
    m = d.month - 1 + months
    y = d.year + m // 12
    m = m % 12 + 1
    return d.replace(year=y, month=m, day=min(d.day, calendar.monthrange(y, m)[1]))


def shift_date(d, recurrence):
    if d is None:
        return None
    if recurrence == Recurrence.WEEKLY:
        return d + timedelta(days=7)
    months = {Recurrence.MONTHLY: 1, Recurrence.QUARTERLY: 3, Recurrence.SEMIANNUAL: 6, Recurrence.YEARLY: 12}.get(recurrence)
    return add_months(d, months) if months else d


class Office(models.Model):
    """Ufficio che usa l'applicazione (Ufficio IT, Segreteria, Lavori pubblici…)."""
    name = models.CharField(gettext_lazy("Nome"), max_length=100, unique=True)
    active = models.BooleanField(gettext_lazy("Attivo"), default=True)
    order = models.IntegerField(gettext_lazy("Ordine"), default=0)
    report_recipients = models.TextField(gettext_lazy("Destinatari del report mensile"), blank=True,
                                         help_text=gettext_lazy("Indirizzi separati da virgola. Se vuoto si usano quelli delle impostazioni generali."))

    class Meta:
        ordering = ["order", "name"]
        verbose_name = gettext_lazy("Ufficio")
        verbose_name_plural = gettext_lazy("Uffici")

    def __str__(self):
        return self.name


class Membership(models.Model):
    """In quali uffici lavora un utente, e con quale ruolo."""
    ROLES = [("manager", gettext_lazy("Responsabile")), ("technician", gettext_lazy("Tecnico")), ("admin_staff", gettext_lazy("Amministrativo"))]
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="memberships")
    office = models.ForeignKey(Office, on_delete=models.CASCADE, related_name="memberships")
    role = models.CharField(gettext_lazy("Ruolo"), max_length=12, choices=ROLES, default="technician")

    class Meta:
        unique_together = [("user", "office")]


def _fernet():
    import base64

    from cryptography.fernet import Fernet
    # il prefisso "bordo:" è il nome storico del progetto: non cambiarlo, o le password salvate non si leggono più
    key = base64.urlsafe_b64encode(hashlib.sha256(("bordo:" + settings.SECRET_KEY).encode()).digest())
    return Fernet(key)


def encrypt_secret(value):
    """Cifra password e product key con una chiave derivata da SECRET_KEY."""
    return _fernet().encrypt(value.encode()).decode() if value else ""


def decrypt_secret(value):
    if not value:
        return ""
    try:
        return _fernet().decrypt(value.encode()).decode()
    except Exception:  # SECRET_KEY cambiata: il segreto non è più leggibile
        return ""


def _office_fk():
    return models.ForeignKey(Office, on_delete=models.PROTECT, related_name="+", verbose_name=gettext_lazy("Ufficio"), null=True, blank=True)


class Entity(models.Model):
    """Comune o ente servito dall'ufficio (Borgonuovo, Valverde, Unione…)."""
    name = models.CharField(gettext_lazy("Nome"), max_length=100, unique=True)
    short = models.CharField(gettext_lazy("Sigla"), max_length=12, blank=True)
    active = models.BooleanField(gettext_lazy("Attivo"), default=True)
    order = models.IntegerField(gettext_lazy("Ordine"), default=0)

    class Meta:
        ordering = ["order", "name"]
        verbose_name = gettext_lazy("Ente")
        verbose_name_plural = gettext_lazy("Enti")

    def __str__(self):
        return self.name

    @property
    def label(self):
        return self.short or self.name


class PlanningMixin(models.Model):
    """Campi comuni a progetti e attività: ricorrenza e dipendenze."""

    recurrence = models.CharField(gettext_lazy("Ripeti"), max_length=12, choices=Recurrence.choices, blank=True, default="")
    next_created = models.BooleanField(default=False, editable=False)
    previous_occurrence = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.SET_NULL, related_name="+", editable=False,
    )
    waiting_dependencies = models.BooleanField(default=False, editable=False)

    class Meta:
        abstract = True

    def blockers(self):
        """Progetti e attività da cui dipende e che non sono ancora completati."""
        items = [p for p in self.depends_on_projects.all() if p.status != Project.Status.DONE]
        items += [t for t in self.depends_on_tasks.select_related("project") if t.status != Task.Status.DONE]
        return items

    @property
    def is_blocked(self):
        return bool(self.blockers())

    def dependencies(self):
        return list(self.depends_on_projects.all()) + list(self.depends_on_tasks.select_related("project"))

    @property
    def is_done(self):
        return self.status == "done"


class AuditTrailMixin:
    """Oggetto con una propria timeline di eventi (catena di hash) separata da quella dei progetti.

    Ogni modello dichiara solo il prefisso della catena e come si chiama nella timeline;
    `audit.log(obj, ...)` e `obj.audit_events()` fanno il resto.
    """
    audit_prefix = ""          # es. "c" → catena "c12" per il contratto 12
    audit_kind = ""            # es. "Contratto" → etichetta "Contratto: <nome>"
    audit_title_field = "name"

    @property
    def audit_chain(self):
        return f"{self.audit_prefix}{self.pk}"

    @property
    def audit_label(self):
        return f"{self.audit_kind}: {getattr(self, self.audit_title_field)}"

    @property
    def audit_project(self):
        """Progetto a cui collegare l'evento (nessuno, salvo eccezioni)."""
        return None

    def audit_events(self):
        return AuditEvent.objects.filter(chain_key=self.audit_chain).order_by("-id")


class Project(PlanningMixin):
    class Status(models.TextChoices):
        PLANNED = "planned", gettext_lazy("Da avviare")
        ACTIVE = "active", gettext_lazy("In corso")
        ON_HOLD = "on_hold", gettext_lazy("In attesa")
        DONE = "done", gettext_lazy("Completato")
        CANCELLED = "cancelled", gettext_lazy("Annullato")

    class Priority(models.IntegerChoices):
        LOW = 1, gettext_lazy("Bassa")
        MEDIUM = 2, gettext_lazy("Media")
        HIGH = 3, gettext_lazy("Alta")

    OPEN_STATUSES = [Status.PLANNED, Status.ACTIVE, Status.ON_HOLD]

    code = models.CharField(gettext_lazy("Codice"), max_length=30, blank=True, help_text=gettext_lazy("Facoltativo, es. IT-2026-014"))
    title = models.CharField(gettext_lazy("Titolo"), max_length=200)
    description = models.TextField(gettext_lazy("Descrizione"), blank=True)
    area = models.CharField(gettext_lazy("Area"), max_length=100, blank=True, help_text=gettext_lazy("Es. Rete, Server, Telefonia"))
    entities = models.ManyToManyField(Entity, blank=True, related_name="projects", verbose_name=gettext_lazy("Comuni / enti"))
    owner = models.ForeignKey(
        User, verbose_name=gettext_lazy("Responsabile"), null=True, blank=True,
        on_delete=models.SET_NULL, related_name="owned_projects",
    )
    members = models.ManyToManyField(User, verbose_name=gettext_lazy("Persone coinvolte"), blank=True, related_name="projects")
    status = models.CharField(gettext_lazy("Stato"), max_length=20, choices=Status.choices, default=Status.PLANNED)
    priority = models.IntegerField(gettext_lazy("Priorità"), choices=Priority.choices, default=Priority.MEDIUM)
    start_date = models.DateField(gettext_lazy("Inizio"), null=True, blank=True)
    due_date = models.DateField(gettext_lazy("Scadenza"), null=True, blank=True)
    completed_at = models.DateTimeField(gettext_lazy("Completato il"), null=True, blank=True)
    depends_on_projects = models.ManyToManyField(
        "self", symmetrical=False, blank=True, related_name="dependent_projects", verbose_name=gettext_lazy("Inizia dopo i progetti"))
    depends_on_tasks = models.ManyToManyField(
        "Task", blank=True, related_name="dependent_projects", verbose_name=gettext_lazy("Inizia dopo le attività"))
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    office = _office_fk()

    objects = OfficeManager()
    all_objects = models.Manager()

    class Meta:
        ordering = ["due_date", "-priority", "title"]
        verbose_name = gettext_lazy("Progetto")
        verbose_name_plural = gettext_lazy("Progetti")

    def __str__(self):
        return f"{self.code} · {self.title}" if self.code else self.title

    def get_absolute_url(self):
        return reverse("project_detail", args=[self.pk])

    @classmethod
    def known_areas(cls):
        """Aree già usate: suggerimenti nei moduli (progetti, contratti, modifiche, conoscenza)."""
        return distinct_values(cls.objects.all(), "area")

    @property
    def is_open(self):
        return self.status in self.OPEN_STATUSES

    @property
    def is_overdue(self):
        return self.is_open and self.due_date is not None and self.due_date < timezone.localdate()

    @property
    def days_left(self):
        if self.due_date is None:
            return None
        return (self.due_date - timezone.localdate()).days

    @property
    def progress(self):
        """Percentuale di task completati (0-100). Se non ci sono task, segue lo stato."""
        total = self.tasks.count()
        if total == 0:
            return 100 if self.status == self.Status.DONE else 0
        done = self.tasks.filter(status=Task.Status.DONE).count()
        return round(done * 100 / total)

    @property
    def last_update(self):
        return self.log_entries.order_by("-created_at").first()

    def save(self, *args, **kwargs):
        if self.status == self.Status.DONE and self.completed_at is None:
            self.completed_at = timezone.now()
        elif self.status != self.Status.DONE:
            self.completed_at = None
        super().save(*args, **kwargs)


class Task(PlanningMixin):
    class Status(models.TextChoices):
        TODO = "todo", gettext_lazy("Da fare")
        DOING = "doing", gettext_lazy("In lavorazione")
        DONE = "done", gettext_lazy("Fatto")

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="tasks", verbose_name=gettext_lazy("Progetto"))
    title = models.CharField(gettext_lazy("Attività"), max_length=250)
    description = models.TextField(gettext_lazy("Note"), blank=True)
    assignee = models.ForeignKey(
        User, verbose_name=gettext_lazy("Assegnato a"), null=True, blank=True,
        on_delete=models.SET_NULL, related_name="tasks",
    )
    status = models.CharField(gettext_lazy("Stato"), max_length=10, choices=Status.choices, default=Status.TODO)
    priority = models.IntegerField(gettext_lazy("Priorità"), choices=Project.Priority.choices, default=Project.Priority.MEDIUM)
    due_date = models.DateField(gettext_lazy("Scadenza"), null=True, blank=True)
    estimated_hours = models.DecimalField(gettext_lazy("Stima ore"), max_digits=6, decimal_places=1, null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    depends_on_projects = models.ManyToManyField(
        Project, blank=True, related_name="dependent_tasks", verbose_name=gettext_lazy("Inizia dopo i progetti"))
    depends_on_tasks = models.ManyToManyField(
        "self", symmetrical=False, blank=True, related_name="dependent_tasks", verbose_name=gettext_lazy("Inizia dopo le attività"))
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = ProjectOfficeManager()
    all_objects = models.Manager()

    class Meta:
        ordering = ["status", "due_date", "-priority", "id"]
        verbose_name = gettext_lazy("Attività")
        verbose_name_plural = gettext_lazy("Attività")

    def __str__(self):
        return self.title

    def get_absolute_url(self):
        return reverse("task_detail", args=[self.pk])

    @property
    def is_overdue(self):
        return self.status != self.Status.DONE and self.due_date is not None and self.due_date < timezone.localdate()

    @property
    def days_left(self):
        if self.due_date is None:
            return None
        return (self.due_date - timezone.localdate()).days

    def save(self, *args, **kwargs):
        if self.status == self.Status.DONE and self.completed_at is None:
            self.completed_at = timezone.now()
        elif self.status != self.Status.DONE:
            self.completed_at = None
        super().save(*args, **kwargs)


class LogEntry(models.Model):
    """Diario di bordo: aggiornamenti, decisioni, problemi."""

    class Kind(models.TextChoices):
        UPDATE = "update", gettext_lazy("Aggiornamento")
        DECISION = "decision", gettext_lazy("Decisione")
        ISSUE = "issue", gettext_lazy("Problema")
        NOTE = "note", gettext_lazy("Nota")
        SYSTEM = "system", gettext_lazy("Automatico")

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="log_entries")
    author = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    kind = models.CharField(gettext_lazy("Tipo"), max_length=10, choices=Kind.choices, default=Kind.UPDATE)
    text = models.TextField(gettext_lazy("Testo"))
    created_at = models.DateTimeField(gettext_lazy("Data"), default=timezone.now)

    objects = ProjectOfficeManager()
    all_objects = models.Manager()

    class Meta:
        ordering = ["-created_at"]
        verbose_name = gettext_lazy("Voce di diario")
        verbose_name_plural = gettext_lazy("Diario di bordo")

    def __str__(self):
        return f"{self.project} – {self.created_at:%d/%m/%Y}"


def attachment_path(instance, filename):
    return f"progetti/{instance.project_id}/{timezone.now():%Y%m}/{filename}"


class Attachment(models.Model):
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="attachments")
    file = models.FileField(gettext_lazy("File"), upload_to=attachment_path)
    description = models.CharField(gettext_lazy("Descrizione"), max_length=250, blank=True)
    uploaded_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    uploaded_at = models.DateTimeField(auto_now_add=True)

    objects = ProjectOfficeManager()
    all_objects = models.Manager()

    class Meta:
        ordering = ["-uploaded_at"]
        verbose_name = gettext_lazy("Documento")
        verbose_name_plural = gettext_lazy("Documenti")

    def __str__(self):
        return self.filename

    @property
    def filename(self):
        return os.path.basename(self.file.name)

    @property
    def extension(self):
        return os.path.splitext(self.file.name)[1].lower().lstrip(".")


class Profile(models.Model):
    class Role(models.TextChoices):
        MANAGER = "manager", gettext_lazy("Responsabile")
        TECHNICIAN = "technician", gettext_lazy("Tecnico")
        ADMIN_STAFF = "admin_staff", gettext_lazy("Amministrativo")

    class Theme(models.TextChoices):
        AUTO = "auto", gettext_lazy("Automatico (come il sistema)")
        LIGHT = "light", gettext_lazy("Chiaro")
        DARK = "dark", gettext_lazy("Scuro")

    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="profile")
    role = models.CharField(gettext_lazy("Ruolo"), max_length=12, choices=Role.choices, default=Role.TECHNICIAN)
    notify_email = models.BooleanField(gettext_lazy("Ricevi notifiche via mail"), default=True)
    daily_digest = models.BooleanField(gettext_lazy("Riepilogo giornaliero delle scadenze"), default=True)
    calendar_token = models.CharField(max_length=48, blank=True, db_index=True, editable=False)
    theme = models.CharField(gettext_lazy("Tema"), max_length=5, choices=Theme.choices, default=Theme.AUTO)
    language = models.CharField(gettext_lazy("Lingua"), max_length=5, blank=True, default="",
                                choices=[("", gettext_lazy("Come l'installazione")), ("it", "Italiano"), ("en", "English")])
    # doppia autenticazione (TOTP): segreto cifrato, ultimo passo usato (anti-riuso), codici di recupero (hash)
    totp_enabled = models.BooleanField(default=False, editable=False)
    totp_secret_enc = models.TextField(blank=True, editable=False)
    totp_last_step = models.BigIntegerField(default=0, editable=False)
    totp_recovery = models.JSONField(default=list, blank=True, editable=False)

    @property
    def totp_secret(self):
        return decrypt_secret(self.totp_secret_enc)

    @totp_secret.setter
    def totp_secret(self, value):
        self.totp_secret_enc = encrypt_secret(value)

    def get_calendar_token(self, regenerate=False):
        import secrets
        if regenerate or not self.calendar_token:
            self.calendar_token = secrets.token_urlsafe(24)
            self.save(update_fields=["calendar_token"])
        return self.calendar_token

    def __str__(self):
        return f"Profilo {self.user}"


class NotificationLog(models.Model):
    """Evita di mandare due volte lo stesso promemoria."""

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="+")
    key = models.CharField(max_length=120)
    sent_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = [("user", "key")]

    @classmethod
    def already_sent(cls, user, key):
        return cls.objects.filter(user=user, key=key).exists()

    @classmethod
    def cleanup(cls, days=120):
        cls.objects.filter(sent_at__lt=timezone.now() - timedelta(days=days)).delete()


# --- Timeline non modificabile ---------------------------------------------------
class AuditEvent(models.Model):
    """
    Evento della timeline. Non si modifica né si cancella: ogni evento contiene
    l'hash del precedente dello stesso progetto (catena), così qualunque
    alterazione successiva diventa rilevabile.
    """

    project = models.ForeignKey(Project, null=True, blank=True, on_delete=models.SET_NULL, related_name="events")
    project_label = models.CharField(max_length=250, blank=True)
    task = models.ForeignKey(Task, null=True, blank=True, on_delete=models.SET_NULL, related_name="events")
    task_label = models.CharField(max_length=250, blank=True)
    user = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    user_label = models.CharField(max_length=150, blank=True)
    action = models.CharField(max_length=40)
    message = models.TextField()
    data = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    chain_key = models.CharField(max_length=40, db_index=True)
    prev_hash = models.CharField(max_length=64, blank=True)
    hash = models.CharField(max_length=64)

    class Meta:
        ordering = ["created_at", "id"]
        verbose_name = gettext_lazy("Evento della timeline")
        verbose_name_plural = gettext_lazy("Timeline (eventi)")

    def __str__(self):
        return f"{self.created_at:%d/%m/%Y %H:%M} {self.message}"

    def payload(self):
        return json.dumps({
            "prev": self.prev_hash, "chain": self.chain_key, "project": self.project_label,
            "task": self.task_label, "user": self.user_label, "action": self.action,
            "message": self.message, "data": self.data,
            "at": self.created_at.astimezone(dt_timezone.utc).isoformat(timespec="microseconds"),
        }, sort_keys=True, ensure_ascii=False, default=str)

    def compute_hash(self):
        return hashlib.sha256(self.payload().encode()).hexdigest()

    def save(self, *args, **kwargs):
        if self.pk:
            raise ValueError(gettext("Gli eventi della timeline non si possono modificare."))
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError(gettext("Gli eventi della timeline non si possono cancellare."))

    @classmethod
    def verify_chain(cls, chain_key):
        """Ricalcola la catena. Ritorna (ok, numero eventi, hash finale, primo evento non valido)."""
        prev = ""
        n = 0
        for ev in cls.objects.filter(chain_key=chain_key).order_by("id"):
            if ev.prev_hash != prev or ev.compute_hash() != ev.hash:
                return False, n, prev, ev
            prev = ev.hash
            n += 1
        return True, n, prev, None


class ExportRecord(models.Model):
    """Registro dei PDF esportati, per verificarne l'autenticità."""

    project = models.ForeignKey(Project, null=True, blank=True, on_delete=models.SET_NULL, related_name="exports")
    project_label = models.CharField(max_length=250)
    user = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    user_label = models.CharField(max_length=150, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    content_hash = models.CharField(max_length=64, blank=True)
    chain_hash = models.CharField(max_length=64, blank=True)
    pdf_sha256 = models.CharField(max_length=64, blank=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = gettext_lazy("Export certificato")
        verbose_name_plural = gettext_lazy("Export certificati")

    def __str__(self):
        return gettext("Export #{pk} – {project_label}").format(pk=self.pk, project_label=self.project_label)


# --- Impostazioni modificabili dall'amministratore -------------------------------
class SiteConfig(models.Model):
    """Impostazioni (unica riga). Al primo avvio vengono riempite dalle variabili d'ambiente."""

    # Generale
    site_name = models.CharField(gettext_lazy("Nome dell'applicazione"), max_length=60, default="Syncora")
    org_name = models.CharField(gettext_lazy("Ente / ufficio"), max_length=150, blank=True, help_text=gettext_lazy("Compare nell'intestazione dei PDF esportati"))
    site_url = models.CharField(gettext_lazy("Indirizzo pubblico"), max_length=200, blank=True, help_text=gettext_lazy("Usato nei link delle mail, es. https://syncora.ente.it"))

    # Posta
    email_enabled = models.BooleanField(gettext_lazy("Invio mail attivo"), default=False)
    email_host = models.CharField(gettext_lazy("Server SMTP"), max_length=200, blank=True)
    email_port = models.PositiveIntegerField(gettext_lazy("Porta"), default=587)
    email_security = models.CharField(gettext_lazy("Sicurezza"), max_length=10, default="starttls", choices=[
        ("none", gettext_lazy("Nessuna")), ("starttls", gettext_lazy("STARTTLS (di solito porta 587)")), ("ssl", gettext_lazy("SSL/TLS (di solito porta 465)"))])
    email_user = models.CharField(gettext_lazy("Utente"), max_length=200, blank=True)
    email_password_enc = models.TextField(blank=True, editable=False)
    email_from = models.CharField(gettext_lazy("Mittente"), max_length=200, blank=True, help_text=gettext_lazy("Es. Syncora <syncora@ente.it>"))
    reminder_hour = models.PositiveSmallIntegerField(gettext_lazy("Ora del riepilogo giornaliero"), default=8)
    reminder_days = models.PositiveSmallIntegerField(gettext_lazy("Giorni di preavviso nel riepilogo"), default=7)
    report_enabled = models.BooleanField(gettext_lazy("Invia il report mensile in PDF"), default=False)
    report_recipients = models.TextField(gettext_lazy("Destinatari del report"), blank=True,
                                         help_text=gettext_lazy("Indirizzi separati da virgola. Il report parte il primo giorno di ogni mese, all'ora del riepilogo."))

    # LDAP
    ldap_enabled = models.BooleanField(gettext_lazy("Accesso con LDAP / Active Directory"), default=False)
    ldap_server_uri = models.CharField(gettext_lazy("Server"), max_length=300, blank=True, help_text=gettext_lazy("ldap://dc01.dominio.local o ldaps://dc01.dominio.local:636 (più server separati da spazio)"))
    ldap_start_tls = models.BooleanField(gettext_lazy("Usa STARTTLS"), default=False)
    ldap_ignore_cert = models.BooleanField(gettext_lazy("Non verificare il certificato"), default=False, help_text=gettext_lazy("Solo per prove o con certificati interni non distribuiti"))
    ldap_bind_dn = models.CharField(gettext_lazy("Utente di servizio (DN o UPN)"), max_length=300, blank=True, help_text=gettext_lazy("Es. CN=svc-syncora,OU=Servizi,DC=dominio,DC=local oppure svc-syncora@dominio.local"))
    ldap_bind_password_enc = models.TextField(blank=True, editable=False)
    ldap_user_base_dn = models.CharField(gettext_lazy("Dove cercare gli utenti (base DN)"), max_length=300, blank=True)
    ldap_user_filter = models.CharField(gettext_lazy("Filtro utente"), max_length=200, default="(sAMAccountName=%(user)s)")
    ldap_attr_first_name = models.CharField(gettext_lazy("Attributo nome"), max_length=50, default="givenName")
    ldap_attr_last_name = models.CharField(gettext_lazy("Attributo cognome"), max_length=50, default="sn")
    ldap_attr_email = models.CharField(gettext_lazy("Attributo email"), max_length=50, default="mail")
    ldap_group_base_dn = models.CharField(gettext_lazy("Dove cercare i gruppi (base DN)"), max_length=300, blank=True)
    ldap_group_type = models.CharField(gettext_lazy("Tipo di gruppi"), max_length=12, default="ad", choices=[
        ("ad", gettext_lazy("Active Directory")), ("groupofnames", "OpenLDAP (groupOfNames)")])
    ldap_require_group = models.CharField(gettext_lazy("Gruppo richiesto per accedere (DN)"), max_length=300, blank=True)
    ldap_admin_group = models.CharField(gettext_lazy("Gruppo amministratori (DN)"), max_length=300, blank=True)
    backup_enabled = models.BooleanField(gettext_lazy("Backup automatico ogni notte"), default=True)
    backup_hour = models.PositiveSmallIntegerField(gettext_lazy("Ora del backup"), default=2)
    backup_keep = models.PositiveSmallIntegerField(gettext_lazy("Backup da conservare"), default=14,
                                                   help_text=gettext_lazy("I più vecchi vengono cancellati in automatico"))
    ldap_group_manager = models.CharField(gettext_lazy("Gruppo → ruolo Responsabile (DN)"), max_length=300, blank=True)
    ldap_group_technician = models.CharField(gettext_lazy("Gruppo → ruolo Tecnico (DN)"), max_length=300, blank=True)
    ldap_group_admin_staff = models.CharField(gettext_lazy("Gruppo → ruolo Amministrativo (DN)"), max_length=300, blank=True)

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = gettext_lazy("Impostazioni")
        verbose_name_plural = gettext_lazy("Impostazioni")

    def __str__(self):
        return gettext("Impostazioni")

    # cifratura delle password salvate nel database
    @staticmethod
    def _fernet():
        return _fernet()

    def _decrypt(self, value):
        return decrypt_secret(value)

    def _encrypt(self, value):
        return encrypt_secret(value)

    @property
    def email_password(self):
        return self._decrypt(self.email_password_enc)

    @email_password.setter
    def email_password(self, value):
        self.email_password_enc = self._encrypt(value)

    @property
    def ldap_bind_password(self):
        return self._decrypt(self.ldap_bind_password_enc)

    @ldap_bind_password.setter
    def ldap_bind_password(self, value):
        self.ldap_bind_password_enc = self._encrypt(value)

    @property
    def public_url(self):
        return (self.site_url or settings.SITE_URL).rstrip("/")

    @classmethod
    def get(cls):
        obj = cls.objects.filter(pk=1).first()
        if obj is None:
            obj = cls.from_env()
            obj.pk = 1
            obj.save()
        return obj

    @classmethod
    def from_env(cls):
        e = os.environ.get

        def b(name):
            return (e(name, "") or "").lower() in ("1", "true", "yes", "si", "on")

        obj = cls(
            site_name=e("SITE_NAME", "Syncora"),
            org_name=e("ORG_NAME", ""),
            site_url=e("SITE_URL", ""),
            email_enabled=bool(e("EMAIL_HOST")) and e("EMAIL_HOST") != "localhost",
            email_host=e("EMAIL_HOST", ""),
            email_port=int(e("EMAIL_PORT", "587") or 587),
            email_security="ssl" if b("EMAIL_USE_SSL") else ("starttls" if b("EMAIL_USE_TLS") else "none"),
            email_user=e("EMAIL_HOST_USER", ""),
            email_from=e("DEFAULT_FROM_EMAIL", ""),
            reminder_hour=int(e("REMINDER_HOUR", "8") or 8),
            ldap_enabled=b("LDAP_ENABLED"),
            ldap_server_uri=e("LDAP_SERVER_URI", ""),
            ldap_start_tls=b("LDAP_START_TLS"),
            ldap_ignore_cert=b("LDAP_IGNORE_CERT"),
            ldap_bind_dn=e("LDAP_BIND_DN", ""),
            ldap_user_base_dn=e("LDAP_USER_BASE_DN", ""),
            ldap_user_filter=e("LDAP_USER_FILTER", "(sAMAccountName=%(user)s)"),
            ldap_group_base_dn=e("LDAP_GROUP_BASE_DN", ""),
            ldap_group_type=e("LDAP_GROUP_TYPE", "ad"),
            ldap_require_group=e("LDAP_REQUIRE_GROUP", ""),
            ldap_admin_group=e("LDAP_ADMIN_GROUP", ""),
        )
        days = [int(x) for x in (e("REMINDER_DAYS_BEFORE", "7") or "7").split(",") if x.strip().isdigit()]
        obj.reminder_days = max(days or [7])
        obj.email_password = e("EMAIL_HOST_PASSWORD", "")
        obj.ldap_bind_password = e("LDAP_BIND_PASSWORD", "")
        return obj


# --- Commenti e registro ore ------------------------------------------------------
class Comment(models.Model):
    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="comments")
    author = models.ForeignKey(User, null=True, on_delete=models.SET_NULL, related_name="+")
    text = models.TextField(gettext_lazy("Commento"))
    created_at = models.DateTimeField(auto_now_add=True)

    objects = TaskOfficeManager()
    all_objects = models.Manager()

    class Meta:
        ordering = ["created_at"]
        verbose_name = gettext_lazy("Commento")
        verbose_name_plural = gettext_lazy("Commenti")


class TimeEntry(models.Model):
    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="time_entries")
    user = models.ForeignKey(User, on_delete=models.PROTECT, related_name="time_entries", verbose_name=gettext_lazy("Persona"))
    date = models.DateField(gettext_lazy("Giorno"), default=timezone.localdate)
    hours = models.DecimalField(gettext_lazy("Ore"), max_digits=5, decimal_places=2)
    note = models.CharField(gettext_lazy("Cosa hai fatto"), max_length=250, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    objects = TaskOfficeManager()
    all_objects = models.Manager()

    class Meta:
        ordering = ["-date", "-created_at"]
        verbose_name = gettext_lazy("Ore lavorate")
        verbose_name_plural = gettext_lazy("Registro ore")


# --- Modelli di progetto -----------------------------------------------------------
class ProjectTemplate(models.Model):
    name = models.CharField(gettext_lazy("Nome del modello"), max_length=150)
    description = models.TextField(gettext_lazy("Descrizione"), blank=True)
    area = models.CharField(gettext_lazy("Area predefinita"), max_length=100, blank=True)
    priority = models.IntegerField(gettext_lazy("Priorità"), choices=Project.Priority.choices, default=Project.Priority.MEDIUM)
    duration_days = models.PositiveIntegerField(gettext_lazy("Durata (giorni)"), null=True, blank=True,
                                                help_text=gettext_lazy("Se indicata, la scadenza del progetto è l'inizio più questi giorni"))
    recurrence = models.CharField(gettext_lazy("Ripeti"), max_length=12, choices=Recurrence.choices, blank=True, default="")
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    office = _office_fk()

    objects = OfficeManager()
    all_objects = models.Manager()

    class Meta:
        ordering = ["name"]
        verbose_name = gettext_lazy("Modello di progetto")
        verbose_name_plural = gettext_lazy("Modelli di progetto")

    def __str__(self):
        return self.name


class TemplateTask(models.Model):
    template = models.ForeignKey(ProjectTemplate, on_delete=models.CASCADE, related_name="tasks")
    title = models.CharField(gettext_lazy("Attività"), max_length=250)
    description = models.TextField(gettext_lazy("Note"), blank=True)
    offset_days = models.IntegerField(gettext_lazy("Scade dopo (giorni dall'inizio)"), null=True, blank=True)
    assignee = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+",
                                 verbose_name=gettext_lazy("Assegnata a"))
    estimated_hours = models.DecimalField(gettext_lazy("Stima ore"), max_digits=6, decimal_places=1, null=True, blank=True)
    after_previous = models.BooleanField(gettext_lazy("Inizia dopo la precedente"), default=False)
    order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["order", "id"]


# --- Licenze e contratti -----------------------------------------------------------
def contract_path(instance, filename):
    return f"contratti/{timezone.now():%Y%m}/{filename}"


class Contract(AuditTrailMixin, models.Model):
    audit_prefix, audit_kind = "c", gettext_lazy("Contratto")


    class Kind(models.TextChoices):
        LICENSE = "license", gettext_lazy("Licenza software")
        SUBSCRIPTION = "subscription", gettext_lazy("Abbonamento / canone")
        CONTRACT = "contract", gettext_lazy("Contratto / assistenza")
        CERTIFICATE = "certificate", gettext_lazy("Certificato")
        DOMAIN = "domain", gettext_lazy("Dominio")
        WARRANTY = "warranty", gettext_lazy("Garanzia hardware")
        OTHER = "other", gettext_lazy("Altro")

    class Status(models.TextChoices):
        ACTIVE = "active", gettext_lazy("Attivo")
        RENEWED = "renewed", gettext_lazy("Rinnovato")
        DISMISSED = "dismissed", gettext_lazy("Dismesso")

    name = models.CharField(gettext_lazy("Nome"), max_length=200)
    kind = models.CharField(gettext_lazy("Tipo"), max_length=15, choices=Kind.choices, default=Kind.LICENSE)
    vendor = models.CharField(gettext_lazy("Fornitore (testo)"), max_length=150, blank=True)
    supplier = models.ForeignKey("Supplier", null=True, blank=True, on_delete=models.SET_NULL, related_name="contracts",
                                 verbose_name=gettext_lazy("Fornitore"))
    reference = models.CharField(gettext_lazy("Riferimento"), max_length=150, blank=True, help_text=gettext_lazy("N. contratto, ordine, CIG, chiave…"))
    area = models.CharField(gettext_lazy("Area"), max_length=100, blank=True)
    entities = models.ManyToManyField(Entity, blank=True, related_name="contracts", verbose_name=gettext_lazy("Comuni / enti"))
    owner = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="contracts",
                              verbose_name=gettext_lazy("Referente"))
    start_date = models.DateField(gettext_lazy("Decorrenza"), null=True, blank=True)
    end_date = models.DateField(gettext_lazy("Scadenza"), null=True, blank=True,
                                help_text=gettext_lazy("Vuota per le licenze perpetue, che non scadono"))
    notice_days = models.PositiveIntegerField(gettext_lazy("Avvisa con giorni di anticipo"), default=60)
    auto_renew = models.BooleanField(gettext_lazy("Rinnovo automatico"), default=False)
    cost = models.DecimalField(gettext_lazy("Importo (€)"), max_digits=10, decimal_places=2, null=True, blank=True)
    quantity = models.PositiveIntegerField(gettext_lazy("Quantità / postazioni"), null=True, blank=True)
    product = models.CharField(gettext_lazy("Prodotto"), max_length=150, blank=True,
                               help_text=gettext_lazy("Es. Microsoft Office LTSC Standard 2021, Veeam Backup & Replication"))
    license_type = models.CharField(gettext_lazy("Tipo di licenza"), max_length=12, blank=True, choices=[
        ("perpetual", gettext_lazy("Perpetua")), ("subscription", gettext_lazy("Abbonamento")),
        ("volume", gettext_lazy("Volume (MAK / KMS)")), ("oem", gettext_lazy("OEM (legata al PC)")),
        ("user", gettext_lazy("Per utente")), ("device", gettext_lazy("Per dispositivo"))])
    notes = models.TextField(gettext_lazy("Note"), blank=True)
    document = models.FileField(gettext_lazy("Documento"), upload_to=contract_path, blank=True)
    check_host = models.CharField(gettext_lazy("Controllo automatico della scadenza"), max_length=200, blank=True,
                                  help_text=gettext_lazy("Certificati: host o host:porta (es. posta.ente.it, 10.0.0.5:5001). "
                                                         "Domini: il dominio (es. ente.it). Syncora legge la scadenza ogni giorno."))
    checked_at = models.DateTimeField(null=True, blank=True, editable=False)
    check_error = models.TextField(blank=True, editable=False)
    check_info = models.JSONField(default=dict, blank=True, editable=False)
    status = models.CharField(gettext_lazy("Stato"), max_length=10, choices=Status.choices, default=Status.ACTIVE)
    renewed_to = models.ForeignKey("self", null=True, blank=True, on_delete=models.SET_NULL, related_name="+",
                                   verbose_name=gettext_lazy("Rinnovato con"))
    renewal_project = models.ForeignKey(Project, null=True, blank=True, on_delete=models.SET_NULL,
                                        related_name="contracts", verbose_name=gettext_lazy("Progetto di rinnovo"))
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    office = _office_fk()

    objects = OfficeManager()
    all_objects = models.Manager()

    class Meta:
        ordering = ["end_date", "name"]
        verbose_name = gettext_lazy("Licenza / contratto")
        verbose_name_plural = gettext_lazy("Licenze e contratti")

    def __str__(self):
        return self.name

    def get_absolute_url(self):
        return reverse("contract_detail", args=[self.pk])

    @property
    def days_left(self):
        return (self.end_date - timezone.localdate()).days if self.end_date else None

    @property
    def state(self):
        """'expired', 'expiring', 'ok' oppure 'closed' (rinnovato o dismesso). Senza scadenza è sempre 'ok'."""
        if self.status != self.Status.ACTIVE:
            return "closed"
        d = self.days_left
        if d is None:
            return "ok"
        if d < 0:
            return "expired"
        if d <= self.notice_days:
            return "expiring"
        return "ok"

    @property
    def state_label(self):
        return {"expired": gettext("Scaduto"), "expiring": gettext("In scadenza"), "ok": gettext("Valido"), "closed": self.get_status_display()}[self.state]

    @property
    def seats_used(self):
        return self.assignments.count()

    @property
    def seats_free(self):
        return None if self.quantity is None else self.quantity - self.seats_used

    @property
    def is_license(self):
        return self.kind in (self.Kind.LICENSE, self.Kind.SUBSCRIPTION) or bool(self.product or self.license_type)

    @property
    def alert_date(self):
        return self.end_date - timedelta(days=self.notice_days) if self.end_date else None


class ReportLog(models.Model):
    period = models.CharField(max_length=20, unique=True)  # AAAA-MM oppure AAAA-MM-o<ufficio>
    sent_at = models.DateTimeField(auto_now_add=True)
    recipients = models.TextField(blank=True)


# --- Rubrica fornitori -------------------------------------------------------------
class Supplier(AuditTrailMixin, models.Model):
    audit_prefix, audit_kind = "s", gettext_lazy("Fornitore")


    name = models.CharField(gettext_lazy("Ragione sociale"), max_length=200)
    category = models.CharField(gettext_lazy("Categoria"), max_length=100, blank=True, help_text=gettext_lazy("Es. Software, Hardware, Connettività, Assistenza"))
    vat = models.CharField(gettext_lazy("P. IVA / C.F."), max_length=30, blank=True)
    customer_code = models.CharField(gettext_lazy("Nostro codice cliente"), max_length=100, blank=True)
    website = models.URLField(gettext_lazy("Sito web"), blank=True)
    email = models.EmailField(gettext_lazy("Email"), blank=True)
    phone = models.CharField(gettext_lazy("Telefono"), max_length=60, blank=True)
    support_phone = models.CharField(gettext_lazy("Telefono assistenza"), max_length=60, blank=True)
    support_email = models.EmailField(gettext_lazy("Email assistenza"), blank=True)
    support_portal = models.URLField(gettext_lazy("Portale assistenza / ticket"), blank=True)
    address = models.CharField(gettext_lazy("Indirizzo"), max_length=250, blank=True)
    notes = models.TextField(gettext_lazy("Note"), blank=True, help_text=gettext_lazy("Orari, SLA, come aprire una richiesta…"))
    active = models.BooleanField(gettext_lazy("Attivo"), default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]
        verbose_name = gettext_lazy("Fornitore")
        verbose_name_plural = gettext_lazy("Fornitori")

    def __str__(self):
        return self.name

    def get_absolute_url(self):
        return reverse("supplier_detail", args=[self.pk])

    @classmethod
    def known_categories(cls):
        return distinct_values(cls.objects.all(), "category")


class SupplierContact(models.Model):
    supplier = models.ForeignKey(Supplier, on_delete=models.CASCADE, related_name="contacts")
    name = models.CharField(gettext_lazy("Nome"), max_length=150)
    role = models.CharField(gettext_lazy("Ruolo"), max_length=100, blank=True, help_text=gettext_lazy("Es. commerciale, tecnico, amministrazione"))
    email = models.EmailField(gettext_lazy("Email"), blank=True)
    phone = models.CharField(gettext_lazy("Telefono"), max_length=60, blank=True)
    notes = models.CharField(gettext_lazy("Note"), max_length=250, blank=True)

    class Meta:
        ordering = ["name"]


# --- Registro delle modifiche (change log) -----------------------------------------
class ChangeRecord(AuditTrailMixin, models.Model):
    audit_prefix, audit_kind, audit_title_field = "m", pgettext_lazy("registro modifiche", "Modifica"), "system"


    class Kind(models.TextChoices):
        CONFIG = "config", gettext_lazy("Configurazione")
        UPDATE = "update", gettext_lazy("Aggiornamento / patch")
        INSTALL = "install", gettext_lazy("Installazione")
        REMOVE = "remove", gettext_lazy("Dismissione")
        MIGRATION = "migration", gettext_lazy("Migrazione")
        EMERGENCY = "emergency", gettext_lazy("Intervento urgente")
        OTHER = "other", gettext_lazy("Altro")

    class Impact(models.TextChoices):
        NONE = "none", gettext_lazy("Nessun disservizio")
        LOW = "low", gettext_lazy("Basso")
        MEDIUM = "medium", gettext_lazy("Medio")
        HIGH = "high", gettext_lazy("Alto")

    class Outcome(models.TextChoices):
        PLANNED = "planned", gettext_lazy("Pianificata")
        OK = "ok", gettext_lazy("Completata")
        ISSUES = "issues", gettext_lazy("Completata con problemi")
        ROLLED_BACK = "rolled_back", gettext_lazy("Annullata / ripristinata")

    performed_at = models.DateTimeField(gettext_lazy("Quando"), default=timezone.now)
    system = models.CharField(gettext_lazy("Sistema / servizio"), max_length=150, help_text=gettext_lazy("Es. firewall OPNsense, Zimbra, DC01, switch piano 2"))
    area = models.CharField(gettext_lazy("Area"), max_length=100, blank=True)
    entities = models.ManyToManyField(Entity, blank=True, related_name="changes", verbose_name=gettext_lazy("Comuni / enti"))
    kind = models.CharField(gettext_lazy("Tipo"), max_length=12, choices=Kind.choices, default=Kind.CONFIG)
    title = models.CharField(gettext_lazy("Cosa è stato modificato"), max_length=250)
    description = models.TextField(gettext_lazy("Dettagli"), blank=True, help_text=gettext_lazy("Comandi, impostazioni, versioni prima/dopo…"))
    reason = models.TextField(gettext_lazy("Perché"), blank=True)
    impact = models.CharField(gettext_lazy("Impatto"), max_length=8, choices=Impact.choices, default=Impact.NONE)
    downtime = models.CharField(gettext_lazy("Disservizio"), max_length=150, blank=True, help_text=gettext_lazy("Es. 10 minuti, solo VPN"))
    rollback = models.TextField(gettext_lazy("Come tornare indietro"), blank=True)
    outcome = models.CharField(gettext_lazy("Esito"), max_length=12, choices=Outcome.choices, default=Outcome.OK)
    performed_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+",
                                     verbose_name=gettext_lazy("Eseguita da"))
    project = models.ForeignKey(Project, null=True, blank=True, on_delete=models.SET_NULL, related_name="changes",
                                verbose_name=gettext_lazy("Progetto collegato"))
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    office = _office_fk()

    objects = OfficeManager()
    all_objects = models.Manager()

    class Meta:
        ordering = ["-performed_at"]
        verbose_name = pgettext_lazy("registro modifiche", "Modifica")
        verbose_name_plural = gettext_lazy("Registro delle modifiche")

    def __str__(self):
        return f"{self.system}: {self.title}"

    def get_absolute_url(self):
        return reverse("change_detail", args=[self.pk])

    @property
    def audit_project(self):
        # le modifiche legate a un progetto compaiono anche nella sua timeline
        return self.project

    @classmethod
    def known_systems(cls):
        return distinct_values(cls.objects.all(), "system")


# --- Base di conoscenza --------------------------------------------------------------
class Article(AuditTrailMixin, models.Model):
    audit_prefix, audit_kind, audit_title_field = "k", gettext_lazy("Conoscenza"), "title"


    class Kind(models.TextChoices):
        PROCEDURE = "procedure", gettext_lazy("Procedura")
        NOTE = "note", gettext_lazy("Nota tecnica")
        LINK = "link", gettext_lazy("Collegamento")
        SECTION = "section", gettext_lazy("Sezione")

    title = models.CharField(gettext_lazy("Titolo"), max_length=250)
    kind = models.CharField(gettext_lazy("Tipo"), max_length=10, choices=Kind.choices, default=Kind.PROCEDURE)
    parent = models.ForeignKey("self", null=True, blank=True, on_delete=models.SET_NULL, related_name="children",
                               verbose_name=gettext_lazy("Si trova sotto"))
    url = models.URLField(gettext_lazy("Collegamento"), max_length=1000, blank=True)
    body = models.TextField(gettext_lazy("Testo"), blank=True)
    tags = models.CharField(gettext_lazy("Etichette"), max_length=250, blank=True, help_text=gettext_lazy("Separate da virgola, es. zimbra, backup, vpn"))
    area = models.CharField(gettext_lazy("Area"), max_length=100, blank=True)
    order = models.IntegerField(gettext_lazy("Ordine"), default=0)
    projects = models.ManyToManyField(Project, blank=True, related_name="articles", verbose_name=gettext_lazy("Progetti collegati"))
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    updated_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    office = _office_fk()

    objects = OfficeManager()
    all_objects = models.Manager()

    class Meta:
        ordering = ["order", "title"]
        verbose_name = gettext_lazy("Voce della base di conoscenza")
        verbose_name_plural = gettext_lazy("Base di conoscenza")

    def __str__(self):
        return self.title

    def get_absolute_url(self):
        return reverse("article_detail", args=[self.pk])

    def ancestors(self):
        out, node, seen = [], self.parent, set()
        while node and node.pk not in seen:
            seen.add(node.pk)
            out.insert(0, node)
            node = node.parent
        return out

    @property
    def tag_list(self):
        return [t.strip() for t in self.tags.split(",") if t.strip()]


class ArticleRevision(models.Model):
    article = models.ForeignKey(Article, on_delete=models.CASCADE, related_name="revisions")
    title = models.CharField(max_length=250)
    body = models.TextField(blank=True)
    url = models.URLField(max_length=1000, blank=True)
    edited_by = models.ForeignKey(User, null=True, on_delete=models.SET_NULL, related_name="+")
    edited_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-edited_at"]


class ArticleImage(models.Model):
    """Immagine inserita nel testo di una voce (es. importata da un documento Word)."""
    article = models.ForeignKey(Article, null=True, blank=True, on_delete=models.CASCADE, related_name="images")
    file = models.FileField(upload_to="conoscenza/%Y/%m/")
    content_type = models.CharField(max_length=60, default="image/png")
    created_at = models.DateTimeField(auto_now_add=True)

    office = _office_fk()

    objects = OfficeManager()
    all_objects = models.Manager()

    def get_absolute_url(self):
        return reverse("kb_image", args=[self.pk])


# --- Riunioni ------------------------------------------------------------------------
class Meeting(models.Model):
    class Status(models.TextChoices):
        PLANNED = "planned", gettext_lazy("In programma")
        HELD = "held", gettext_lazy("Svolta")

    title = models.CharField(gettext_lazy("Titolo"), max_length=200, default=gettext_lazy("Riunione dell'ufficio"))
    starts_at = models.DateTimeField(gettext_lazy("Data e ora"))
    location = models.CharField(gettext_lazy("Luogo / collegamento"), max_length=250, blank=True)
    attendees = models.ManyToManyField(User, blank=True, related_name="meetings", verbose_name=gettext_lazy("Partecipanti"))
    notes = models.TextField(gettext_lazy("Note generali del verbale"), blank=True)
    status = models.CharField(gettext_lazy("Stato"), max_length=8, choices=Status.choices, default=Status.PLANNED)
    closed_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    office = _office_fk()

    objects = OfficeManager()
    all_objects = models.Manager()

    class Meta:
        ordering = ["-starts_at"]
        verbose_name = gettext_lazy("Riunione")
        verbose_name_plural = gettext_lazy("Riunioni")

    def __str__(self):
        return gettext("{title} del {localtime:%d/%m/%Y}").format(title=self.title, localtime=timezone.localtime(self.starts_at))

    def get_absolute_url(self):
        return reverse("meeting_detail", args=[self.pk])


class MeetingItem(models.Model):
    class Kind(models.TextChoices):
        LATE = "late", gettext_lazy("In ritardo")
        DUE = "due", gettext_lazy("In scadenza")
        WAITING = "waiting", gettext_lazy("In attesa")
        DONE = "done", gettext_lazy("Completato")
        CONTRACT = "contract", gettext_lazy("Licenza / contratto")
        FREE = "free", gettext_lazy("Altro")

    meeting = models.ForeignKey(Meeting, on_delete=models.CASCADE, related_name="items")
    project = models.ForeignKey(Project, null=True, blank=True, on_delete=models.SET_NULL, related_name="meeting_items")
    contract = models.ForeignKey(Contract, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.FREE)
    title = models.CharField(gettext_lazy("Punto"), max_length=250)
    context = models.CharField(max_length=250, blank=True)
    notes = models.TextField(gettext_lazy("Discussione / decisione"), blank=True)
    order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["order", "id"]


class MeetingAction(models.Model):
    """Attività decisa in riunione (diventa un'attività vera del progetto)."""
    item = models.ForeignKey(MeetingItem, on_delete=models.CASCADE, related_name="actions")
    task = models.ForeignKey(Task, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")


class BackupLog(models.Model):
    filename = models.CharField(max_length=200)
    size = models.BigIntegerField(default=0)
    kind = models.CharField(max_length=10, default="auto", choices=[
        ("auto", "automatico"), ("manual", "manuale"), ("prerestore", gettext_lazy("prima del ripristino"))])
    ok = models.BooleanField(default=True)
    message = models.TextField(blank=True)
    user = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]


# --- Manutenzioni programmate ---------------------------------------------------------
class MaintenancePlan(AuditTrailMixin, models.Model):
    audit_prefix, audit_kind = "mt", gettext_lazy("Manutenzione")


    name = models.CharField(gettext_lazy("Manutenzione"), max_length=200, help_text=gettext_lazy("Es. Prova di ripristino dei backup"))
    system = models.CharField(gettext_lazy("Sistema / servizio"), max_length=150, blank=True)
    entities = models.ManyToManyField(Entity, blank=True, related_name="maintenances", verbose_name=gettext_lazy("Comuni / enti"))
    recurrence = models.CharField(gettext_lazy("Ogni quanto"), max_length=12, choices=[c for c in Recurrence.choices if c[0]],
                                  default=Recurrence.MONTHLY)
    next_due = models.DateField(gettext_lazy("Prossima scadenza"))
    owner = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="maintenances",
                              verbose_name=gettext_lazy("Responsabile"))
    checklist = models.TextField(gettext_lazy("Controlli da fare"), blank=True, help_text=gettext_lazy("Uno per riga: diventano caselle da spuntare a ogni esecuzione"))
    instructions = models.ForeignKey("Article", null=True, blank=True, on_delete=models.SET_NULL, related_name="+",
                                     verbose_name=gettext_lazy("Procedura nella base di conoscenza"))
    notice_days = models.PositiveSmallIntegerField(gettext_lazy("Avvisa con giorni di anticipo"), default=3)
    active = models.BooleanField(gettext_lazy("Attiva"), default=True)
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    office = _office_fk()

    objects = OfficeManager()
    all_objects = models.Manager()

    class Meta:
        ordering = ["next_due", "name"]
        verbose_name = gettext_lazy("Manutenzione programmata")
        verbose_name_plural = gettext_lazy("Manutenzioni programmate")

    def __str__(self):
        return self.name

    def get_absolute_url(self):
        return reverse("maintenance_detail", args=[self.pk])

    @property
    def checklist_items(self):
        return [line.strip().lstrip("-•[] ").strip() for line in self.checklist.splitlines() if line.strip()]

    @property
    def days_left(self):
        return (self.next_due - timezone.localdate()).days

    @property
    def state(self):
        if not self.active:
            return "off"
        if self.days_left < 0:
            return "late"
        if self.days_left <= self.notice_days:
            return "soon"
        return "ok"


class MaintenanceRun(models.Model):
    class Outcome(models.TextChoices):
        OK = "ok", gettext_lazy("Tutto regolare")
        ISSUES = "issues", gettext_lazy("Con anomalie")
        FAILED = "failed", gettext_lazy("Non riuscita")

    plan = models.ForeignKey(MaintenancePlan, on_delete=models.CASCADE, related_name="runs")
    performed_at = models.DateField(gettext_lazy("Eseguita il"), default=timezone.localdate)
    performed_by = models.ForeignKey(User, null=True, on_delete=models.SET_NULL, related_name="+", verbose_name=gettext_lazy("Da"))
    outcome = models.CharField(gettext_lazy("Esito"), max_length=8, choices=Outcome.choices, default=Outcome.OK)
    results = models.JSONField(default=list, blank=True)  # [{"item": "...", "done": true}]
    notes = models.TextField(gettext_lazy("Note"), blank=True)
    duration_minutes = models.PositiveIntegerField(gettext_lazy("Durata (minuti)"), null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-performed_at", "-created_at"]


class Asset(AuditTrailMixin, models.Model):
    """Apparato dell'inventario: server, switch, firewall, NAS… Niente agent né scansioni: si compila a mano."""
    audit_prefix, audit_kind = "a", gettext_lazy("Apparato")

    class Kind(models.TextChoices):
        SERVER = "server", gettext_lazy("Server")
        VM = "vm", gettext_lazy("Macchina virtuale")
        STORAGE = "storage", gettext_lazy("NAS / storage")
        SWITCH = "switch", gettext_lazy("Switch")
        FIREWALL = "firewall", gettext_lazy("Firewall / router")
        WIFI = "wifi", gettext_lazy("Access point")
        UPS = "ups", gettext_lazy("UPS")
        PHONE = "phone", gettext_lazy("Centralino / telefonia")
        PRINTER = "printer", gettext_lazy("Stampante / multifunzione")
        PC = "pc", gettext_lazy("PC / portatile")
        OTHER = "other", gettext_lazy("Altro")

    class Status(models.TextChoices):
        IN_USE = "in_use", gettext_lazy("In servizio")
        SPARE = "spare", gettext_lazy("Di scorta")
        REPAIR = "repair", gettext_lazy("In riparazione")
        RETIRED = "retired", gettext_lazy("Dismesso")

    name = models.CharField(gettext_lazy("Nome"), max_length=120, help_text=gettext_lazy("Es. SW-PIANO2, NAS01, FW-UNIONE"))
    kind = models.CharField(gettext_lazy("Tipo"), max_length=10, choices=Kind.choices, default=Kind.SERVER)
    status = models.CharField(gettext_lazy("Stato"), max_length=8, choices=Status.choices, default=Status.IN_USE)
    manufacturer = models.CharField(gettext_lazy("Marca"), max_length=100, blank=True)
    model = models.CharField(gettext_lazy("Modello"), max_length=120, blank=True)
    serial = models.CharField(gettext_lazy("Numero di serie"), max_length=100, blank=True)
    asset_tag = models.CharField(gettext_lazy("N. inventario"), max_length=60, blank=True)
    location = models.CharField(gettext_lazy("Sede / locale"), max_length=150, blank=True,
                                help_text=gettext_lazy("Es. Municipio Borgonuovo, CED piano terra, armadio A"))
    entities = models.ManyToManyField(Entity, blank=True, related_name="assets", verbose_name=gettext_lazy("Comuni / enti"))
    hostname = models.CharField(gettext_lazy("Nome host"), max_length=150, blank=True)
    ip_address = models.CharField(gettext_lazy("Indirizzo IP"), max_length=200, blank=True,
                                  help_text=gettext_lazy("Uno o più, separati da virgola"))
    mac_address = models.CharField(gettext_lazy("MAC"), max_length=60, blank=True)
    management_url = models.URLField(gettext_lazy("Pagina di gestione"), blank=True)
    os_firmware = models.CharField(gettext_lazy("Sistema / firmware"), max_length=120, blank=True)
    purchase_date = models.DateField(gettext_lazy("Data di acquisto"), null=True, blank=True)
    warranty_end = models.DateField(gettext_lazy("Fine garanzia"), null=True, blank=True)
    supplier = models.ForeignKey("Supplier", null=True, blank=True, on_delete=models.SET_NULL, related_name="assets",
                                 verbose_name=gettext_lazy("Fornitore"))
    owner = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="assets",
                              verbose_name=gettext_lazy("Referente"))
    contracts = models.ManyToManyField(Contract, blank=True, related_name="assets",
                                       verbose_name=gettext_lazy("Contratti, licenze e garanzie"))
    maintenances = models.ManyToManyField(MaintenancePlan, blank=True, related_name="assets",
                                          verbose_name=gettext_lazy("Manutenzioni programmate"))
    articles = models.ManyToManyField(Article, blank=True, related_name="assets",
                                      verbose_name=gettext_lazy("Procedure nella base di conoscenza"))
    notes = models.TextField(gettext_lazy("Note"), blank=True)
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    office = _office_fk()

    objects = OfficeManager()
    all_objects = models.Manager()

    WARRANTY_NOTICE_DAYS = 60

    class Meta:
        ordering = ["kind", "name"]
        verbose_name = gettext_lazy("Apparato")
        verbose_name_plural = gettext_lazy("Inventario")

    def __str__(self):
        return self.name

    def get_absolute_url(self):
        return reverse("asset_detail", args=[self.pk])

    @property
    def warranty_state(self):
        """'expired', 'expiring', 'ok' oppure '' se la garanzia non è indicata o l'apparato è dismesso."""
        if not self.warranty_end or self.status == self.Status.RETIRED:
            return ""
        d = (self.warranty_end - timezone.localdate()).days
        if d < 0:
            return "expired"
        return "expiring" if d <= self.WARRANTY_NOTICE_DAYS else "ok"

    @property
    def ip_list(self):
        return [x.strip() for x in self.ip_address.replace(";", ",").split(",") if x.strip()]

    def related_changes(self):
        """Modifiche registrate su questo apparato (il campo «Sistema» del registro coincide con nome o host)."""
        names = {n for n in (self.name, self.hostname) if n}
        if not names:
            return ChangeRecord.objects.none()
        q = models.Q()
        for n in names:
            q |= models.Q(system__iexact=n)
        return ChangeRecord.objects.filter(q).order_by("-performed_at")


class LicenseKey(models.Model):
    """Product key di una licenza: salvata cifrata, si vede solo premendo «Mostra» (e resta traccia)."""
    contract = models.ForeignKey(Contract, on_delete=models.CASCADE, related_name="keys")
    label = models.CharField(gettext_lazy("Descrizione"), max_length=120, blank=True,
                             help_text=gettext_lazy("Es. chiave volume MAK, PC ragioneria 3"))
    key_enc = models.TextField(editable=False)
    hint = models.CharField(max_length=8, blank=True, editable=False)  # ultimi caratteri, per riconoscerla
    seats = models.PositiveIntegerField(gettext_lazy("Installazioni coperte"), default=1)
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]
        verbose_name = gettext_lazy("Product key")
        verbose_name_plural = gettext_lazy("Product key")

    def __str__(self):
        return self.label or self.masked

    @property
    def key(self):
        return decrypt_secret(self.key_enc)

    @key.setter
    def key(self, value):
        value = (value or "").strip()
        self.key_enc = encrypt_secret(value)
        tail = "".join(ch for ch in value if ch.isalnum())[-5:]
        self.hint = tail

    @property
    def masked(self):
        return f"•••••-•••••-{self.hint}" if self.hint else "•••••"

    @property
    def used(self):
        return self.assignments.count()


class LicenseAssignment(models.Model):
    """Un'installazione o un'assegnazione della licenza: a una persona, a un apparato o a un PC indicato a mano."""
    contract = models.ForeignKey(Contract, on_delete=models.CASCADE, related_name="assignments")
    key = models.ForeignKey(LicenseKey, null=True, blank=True, on_delete=models.SET_NULL, related_name="assignments",
                            verbose_name=gettext_lazy("Product key"))
    user = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="licenses",
                             verbose_name=gettext_lazy("Persona"))
    asset = models.ForeignKey("Asset", null=True, blank=True, on_delete=models.SET_NULL, related_name="licenses",
                              verbose_name=gettext_lazy("Apparato"))
    target = models.CharField(gettext_lazy("Altro (PC, postazione…)"), max_length=150, blank=True)
    assigned_on = models.DateField(gettext_lazy("Dal"), default=timezone.localdate)
    notes = models.CharField(gettext_lazy("Note"), max_length=250, blank=True)
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["assigned_on", "id"]
        verbose_name = gettext_lazy("Installazione della licenza")
        verbose_name_plural = gettext_lazy("Installazioni della licenza")

    def __str__(self):
        parts = [str(x) for x in (self.asset, self.target) if x]
        if self.user_id:
            from .utils import display_name
            parts.insert(0, display_name(self.user))
        return " · ".join(parts) or "—"
