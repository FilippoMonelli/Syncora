"""Scadenzario di licenze e contratti, con importazione da calendario (.ics di Zimbra)."""
import base64
import re
from datetime import datetime, timedelta

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Q, Sum
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.translation import gettext, gettext_lazy
from django.views.decorators.http import require_POST

from . import audit
from .forms import DateInput, UserChoiceField, active_users
from .models import Contract, Entity, Project, ProjectTemplate, shift_date
from .notifications import notify_project_owner
from .utils import filter_by_entity


class ContractForm(forms.ModelForm):
    owner = UserChoiceField(queryset=None, required=False, label=gettext_lazy("Referente"), empty_label=gettext_lazy("Nessuno"))

    class Meta:
        model = Contract
        fields = ["name", "kind", "product", "license_type", "supplier", "reference", "area", "entities", "owner", "start_date",
                  "end_date", "notice_days", "auto_renew", "cost", "quantity", "notes", "document", "check_host"]
        widgets = {"start_date": DateInput(), "end_date": DateInput(), "notes": forms.Textarea(attrs={"rows": 4}),
                   "area": forms.TextInput(attrs={"list": "aree"})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["owner"].queryset = active_users()
        self.fields["owner"].help_text = gettext("Riceve gli avvisi. Se vuoto, li ricevono gli amministratori.")
        from .forms import entities_field
        entities_field(self)
        from .models import Supplier
        self.fields["supplier"].queryset = Supplier.objects.filter(active=True) | Supplier.objects.filter(
            pk=self.instance.supplier_id or 0)
        self.fields["supplier"].empty_label = "—"

    def clean(self):
        d = super().clean()
        if d.get("start_date") and d.get("end_date") and d["end_date"] < d["start_date"]:
            self.add_error("end_date", gettext("La scadenza è prima della decorrenza."))
        if d.get("check_host"):
            from .expiry_checks import CheckError, parse_target
            if d.get("kind") not in (Contract.Kind.CERTIFICATE, Contract.Kind.DOMAIN):
                self.add_error("check_host", gettext("Il controllo automatico vale solo per certificati e domini."))
            else:
                try:
                    parse_target(d["check_host"])
                except (CheckError, ValueError):
                    self.add_error("check_host", gettext("Indirizzo non valido."))
        return d


class RenewForm(forms.Form):
    end_date = forms.DateField(label=gettext_lazy("Nuova scadenza"), widget=DateInput())
    cost = forms.DecimalField(label=gettext_lazy("Importo (€)"), required=False, max_digits=10, decimal_places=2)
    reference = forms.CharField(label=gettext_lazy("Nuovo riferimento"), required=False, max_length=150)
    note = forms.CharField(label=gettext_lazy("Nota"), required=False, max_length=250)


FIELDS_LOG = ["name", "kind", "product", "license_type", "check_host", "supplier", "reference", "area", "entities", "owner", "start_date", "end_date", "notice_days",
              "auto_renew", "cost", "quantity", "status"]


# --- Elenco e dettaglio ---------------------------------------------------------
@login_required
def contract_list(request):
    today = timezone.localdate()
    show = request.GET.get("mostra", "attenzione")
    kind = request.GET.get("tipo", "")
    ente = request.GET.get("ente", "")
    q = request.GET.get("q", "").strip()
    qs = Contract.objects.select_related("owner", "supplier").prefetch_related("entities")
    qs = filter_by_entity(qs, ente)
    if q:
        qs = qs.filter(Q(name__icontains=q) | Q(vendor__icontains=q) | Q(supplier__name__icontains=q) | Q(reference__icontains=q) | Q(area__icontains=q))
    if kind:
        qs = qs.filter(kind=kind)
    active = qs.filter(status=Contract.Status.ACTIVE)
    if show == "attenzione":
        items = [c for c in active if c.state in ("expired", "expiring")]
    elif show == "attivi":
        items = list(active)
    elif show == "chiusi":
        items = list(qs.exclude(status=Contract.Status.ACTIVE))
    else:
        items = list(qs)
    all_active = list(Contract.objects.filter(status=Contract.Status.ACTIVE))
    stats = {
        "expired": sum(1 for c in all_active if c.state == "expired"),
        "expiring": sum(1 for c in all_active if c.state == "expiring"),
        "active": len(all_active),
        "next90": sum(1 for c in all_active if c.days_left is not None and 0 <= c.days_left <= 90),
        "cost": Contract.objects.filter(status=Contract.Status.ACTIVE, end_date__gte=today,
                                        end_date__lte=today + timedelta(days=365)).aggregate(s=Sum("cost"))["s"],
    }
    return render(request, "core/contract_list.html", {
        "items": items, "show": show, "kind": kind, "q": q, "kinds": Contract.Kind.choices, "stats": stats,
        "ente": ente, "entities": Entity.objects.filter(active=True)})


@login_required
def contract_detail(request, pk):
    c = get_object_or_404(Contract.objects.select_related("owner", "renewal_project", "renewed_to"), pk=pk)
    events = c.audit_events()
    previous = Contract.objects.filter(renewed_to=c).first()
    from .roles import can
    from .views_licenses import AssignForm, KeyForm
    return render(request, "core/contract_detail.html", {
        "c": c, "events": events, "previous": previous,
        "keys": c.keys.all(), "assignments": c.assignments.select_related("user", "asset", "key"),
        "key_form": KeyForm(), "assign_form": AssignForm(contract=c),
        "can_keys": can(request.user, "licenses.keys"), "can_assign": can(request.user, "licenses.assign"),
        "renew_form": RenewForm(initial={"end_date": shift_date(c.end_date, "yearly") if c.end_date else None, "cost": c.cost}),
        "templates": ProjectTemplate.objects.order_by("name"),
    })


@login_required
def contract_edit(request, pk=None):
    c = get_object_or_404(Contract, pk=pk) if pk else Contract()
    tracker = audit.ChangeTracker(c, FIELDS_LOG)
    initial = {"supplier": request.GET.get("fornitore")} if not pk and request.GET.get("fornitore") else None
    form = ContractForm(request.POST or None, request.FILES or None, instance=c, initial=initial)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            c = form.save(commit=False)
            if not pk:
                c.created_by = request.user
            c.save()
            if tracker.is_new:
                audit.log(c, request.user, "created", gettext("Registrato: «{name}», scadenza {end_date:%d/%m/%Y}").format(name=c.name, end_date=c.end_date)
                          if c.end_date else gettext("Registrato: «{name}», senza scadenza").format(name=c.name))
            else:
                doc = ([{"campo": gettext("Documento"), "prima": "", "dopo": c.document.name.rsplit("/", 1)[-1] if c.document else "—"}]
                       if "document" in form.changed_data else [])
                tracker.log_update(c, request.user, extra=doc)
        messages.success(request, gettext("Salvato."))
        if c.check_host and ("check_host" in form.changed_data or not c.checked_at):
            _check_and_report(request, c)
        return redirect(c)
    return render(request, "core/contract_form.html", {"form": form, "c": c, "areas": Project.known_areas()})


def _check_and_report(request, c):
    from .expiry_checks import run_check
    ok, msg = run_check(c, request.user)
    (messages.success if ok else messages.warning)(request, gettext("Controllo automatico: {msg}").format(msg=msg))


@login_required
@require_POST
def contract_check(request, pk):
    """«Controlla ora»: legge subito la scadenza del certificato o del dominio."""
    c = get_object_or_404(Contract, pk=pk)
    if c.check_host:
        _check_and_report(request, c)
    return redirect(c)


@login_required
def contract_document(request, pk):
    c = get_object_or_404(Contract, pk=pk)
    if not c.document:
        raise Http404()
    return FileResponse(c.document.open("rb"), as_attachment=True, filename=c.document.name.rsplit("/", 1)[-1])


@login_required
@require_POST
def contract_renew(request, pk):
    c = get_object_or_404(Contract, pk=pk, status=Contract.Status.ACTIVE)
    form = RenewForm(request.POST)
    if not form.is_valid():
        messages.error(request, gettext("Controlla la nuova scadenza."))
        return redirect(c)
    d = form.cleaned_data
    with transaction.atomic():
        new = Contract.objects.get(pk=c.pk)
        new.pk = None
        new.start_date = c.end_date + timedelta(days=1) if c.end_date else timezone.localdate()
        new.end_date = d["end_date"]
        new.cost = d["cost"] if d["cost"] is not None else c.cost
        new.reference = d["reference"] or c.reference
        new.renewal_project = None
        new.renewed_to = None
        new.document = None
        new.created_by = request.user
        new.save()
        c.status, c.renewed_to = Contract.Status.RENEWED, new
        c.save(update_fields=["status", "renewed_to", "updated_at"])
        audit.log(c, request.user, "renewed", gettext("Rinnovato fino al {end_date:%d/%m/%Y}").format(end_date=new.end_date) + (f": {d['note']}" if d["note"] else ""),
                  {"nuovo": new.pk})
        audit.log(new, request.user, "created", gettext("Rinnovo di «{name}» (scadenza precedente {end_date:%d/%m/%Y}), nuova scadenza {end_date2:%d/%m/%Y}").format(name=c.name, end_date=c.end_date, end_date2=new.end_date), {"precedente": c.pk})
    messages.success(request, gettext("Rinnovo registrato."))
    return redirect(new)


@login_required
@require_POST
def contract_dismiss(request, pk):
    c = get_object_or_404(Contract, pk=pk)
    c.status = Contract.Status.DISMISSED if c.status == Contract.Status.ACTIVE else Contract.Status.ACTIVE
    c.save(update_fields=["status", "updated_at"])
    audit.log(c, request.user, "status", gettext("Dismesso: non va rinnovato") if c.status == Contract.Status.DISMISSED else gettext("Riattivato"))
    return redirect(c)


@login_required
@require_POST
def contract_project(request, pk):
    """Crea il progetto di rinnovo (anche da un modello)."""
    c = get_object_or_404(Contract, pk=pk)
    tpl = ProjectTemplate.objects.filter(pk=request.POST.get("template") or 0).first()
    start = timezone.localdate()
    due = max(start, c.end_date - timedelta(days=7)) if c.end_date else None
    title = gettext("Rinnovo {name}").format(name=c.name)
    with transaction.atomic():
        if tpl:
            from .views_templates import create_project_from_template
            p = create_project_from_template(tpl, request.user, title, start, c.owner, c.area)
            p.due_date = due
            p.save(update_fields=["due_date"])
        else:
            p = Project.objects.create(title=title, area=c.area, owner=c.owner, start_date=start, due_date=due,
                                       status=Project.Status.PLANNED, created_by=request.user,
                                       description=gettext("Rinnovo di «{name}» ({get_kind_display}").format(name=c.name, get_kind_display=c.get_kind_display().lower())
                                                   + (f", {c.supplier or c.vendor}" if (c.supplier or c.vendor) else "") + (gettext("), in scadenza il {end_date:%d/%m/%Y}.").format(end_date=c.end_date) if c.end_date else ")."))
            audit.record(p, request.user, "created", gettext("Progetto creato per il rinnovo di «{name}»").format(name=c.name))
            if c.owner:
                transaction.on_commit(lambda: notify_project_owner(p, request.user))
        c.renewal_project = p
        c.save(update_fields=["renewal_project", "updated_at"])
        audit.log(c, request.user, "project", gettext("Creato il progetto di rinnovo «{title}»").format(title=p.title), {"progetto": p.pk})
    messages.success(request, gettext("Progetto di rinnovo creato."))
    return redirect(p)


# --- Importazione da calendario (.ics) --------------------------------------------
KIND_WORDS = [
    (Contract.Kind.CERTIFICATE, ["certificat", "ssl", "tls", "wildcard"]),
    (Contract.Kind.DOMAIN, ["dominio", "domain", "dns"]),
    (Contract.Kind.WARRANTY, ["garanzia", "warranty"]),
    (Contract.Kind.SUBSCRIPTION, ["abbonamento", "canone", "subscription"]),
    (Contract.Kind.CONTRACT, ["contratto", "assistenza", "manutenzione", "supporto", "noleggio"]),
    (Contract.Kind.LICENSE, ["licenz", "license", "veeam", "antivirus", "office", "microsoft", "windows"]),
]


def guess_kind(text):
    t = (text or "").lower()
    for kind, words in KIND_WORDS:
        if any(w in t for w in words):
            return kind
    return Contract.Kind.OTHER


def _ics_unescape(s):
    return s.replace("\\n", "\n").replace("\\N", "\n").replace("\\,", ",").replace("\\;", ";").replace("\\\\", "\\")


def _ics_date(value):
    v = value.strip()[:8]
    return datetime.strptime(v, "%Y%m%d").date()


def parse_ics(data):
    """Legge i VEVENT di un file .ics: titolo, data, descrizione, ripetizione annuale."""
    text = data.decode("utf-8", errors="replace").replace("\r\n", "\n")
    text = re.sub(r"\n[ \t]", "", text)  # righe spezzate
    events, cur = [], None
    for line in text.split("\n"):
        if line == "BEGIN:VEVENT":
            cur = {}
        elif line == "END:VEVENT" and cur is not None:
            events.append(cur)
            cur = None
        elif cur is not None and ":" in line:
            key, _, value = line.partition(":")
            name = key.split(";")[0].upper()
            cur.setdefault(name, value)
    today = timezone.localdate()
    out = []
    for e in events:
        if "DTSTART" not in e or "SUMMARY" not in e:
            continue
        try:
            d = _ics_date(e["DTSTART"])
        except ValueError:
            continue
        rule = e.get("RRULE", "")
        freq = re.search(r"FREQ=(\w+)", rule)
        rec = {"YEARLY": "yearly", "MONTHLY": "monthly", "WEEKLY": "weekly"}.get(freq.group(1) if freq else "", "")
        if rec:
            # per gli eventi ricorrenti si prende la prossima occorrenza
            for _ in range(500):
                if d >= today - timedelta(days=30):
                    break
                d = shift_date(d, rec)
        title = _ics_unescape(e["SUMMARY"]).strip()
        desc = _ics_unescape(e.get("DESCRIPTION", "")).strip()
        out.append({"title": title[:200], "date": d, "notes": desc, "kind": guess_kind(title + " " + desc),
                    "recurring": rec, "selected": d >= today - timedelta(days=30)})
    out.sort(key=lambda x: x["date"])
    return out


@login_required
def contract_import(request):
    rows, step = None, "upload"
    if request.method == "POST" and request.FILES.get("file"):
        data = request.FILES["file"].read()
        rows = parse_ics(data)
        if not rows:
            messages.error(request, gettext("Nel file non ho trovato appuntamenti. Serve un file .ics esportato dal calendario."))
            return redirect("contract_import")
        request.session["contract_ics"] = base64.b64encode(data).decode()
        step = "preview"
    elif request.method == "POST" and request.POST.get("confirm"):
        stored = request.session.pop("contract_ics", None)
        if not stored:
            messages.error(request, gettext("Sessione scaduta, ricarica il file."))
            return redirect("contract_import")
        rows = parse_ics(base64.b64decode(stored))
        notice = int(request.POST.get("notice_days") or 60)
        created = skipped = 0
        with transaction.atomic():
            for i, r in enumerate(rows):
                if not request.POST.get(f"sel_{i}"):
                    continue
                name = request.POST.get(f"name_{i}", r["title"]).strip()[:200] or r["title"]
                kind = request.POST.get(f"kind_{i}", r["kind"])
                if Contract.objects.filter(name__iexact=name, end_date=r["date"]).exists():
                    skipped += 1
                    continue
                c = Contract.objects.create(name=name, kind=kind if kind in Contract.Kind.values else Contract.Kind.OTHER,
                                            end_date=r["date"], notes=r["notes"], notice_days=notice,
                                            owner=request.user if request.POST.get("me_owner") else None,
                                            created_by=request.user)
                audit.log(c, request.user, "import", gettext("Importato dal calendario: «{name}», scadenza {r:%d/%m/%Y}").format(name=name, r=r['date']))
                created += 1
        messages.success(request, gettext("Importati {created} elementi").format(created=created) + (gettext(", {skipped} già presenti").format(skipped=skipped) if skipped else "") + ".")
        return redirect("contract_list")
    return render(request, "core/contract_import.html", {
        "step": step, "rows": rows, "kinds": Contract.Kind.choices})
