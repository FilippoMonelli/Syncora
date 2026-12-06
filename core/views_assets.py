"""Inventario degli apparati: una scheda per server, switch, firewall, NAS… compilata a mano."""
import csv
from datetime import timedelta

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Count, Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.translation import gettext, gettext_lazy

from . import audit
from .forms import DateInput, UserChoiceField, active_users, entities_field
from .models import Article, Asset, Contract, Entity, MaintenancePlan, Supplier
from .roles import can
from .utils import display_name, filter_by_entity

FIELDS_LOG = ["name", "kind", "status", "manufacturer", "model", "serial", "asset_tag", "location", "entities",
              "hostname", "ip_address", "mac_address", "management_url", "os_firmware", "purchase_date", "warranty_end",
              "supplier", "owner", "contracts", "maintenances", "articles"]


class AssetForm(forms.ModelForm):
    owner = UserChoiceField(queryset=None, required=False, label=gettext_lazy("Referente"), empty_label=gettext_lazy("Nessuno"))

    class Meta:
        model = Asset
        fields = ["name", "kind", "status", "manufacturer", "model", "serial", "asset_tag", "location", "entities",
                  "hostname", "ip_address", "mac_address", "management_url", "os_firmware", "purchase_date",
                  "warranty_end", "supplier", "owner", "contracts", "maintenances", "articles", "notes"]
        widgets = {"purchase_date": DateInput(), "warranty_end": DateInput(), "notes": forms.Textarea(attrs={"rows": 4}),
                   "location": forms.TextInput(attrs={"list": "sedi"}), "manufacturer": forms.TextInput(attrs={"list": "marche"})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["owner"].queryset = active_users()
        entities_field(self)
        pk = self.instance.pk
        self.fields["supplier"].queryset = Supplier.objects.filter(Q(active=True) | Q(assets__pk=pk or 0)).distinct()
        self.fields["supplier"].empty_label = "—"
        self.fields["contracts"].queryset = Contract.objects.filter(
            Q(status=Contract.Status.ACTIVE) | Q(assets__pk=pk or 0)).distinct().order_by("name")
        self.fields["maintenances"].queryset = MaintenancePlan.objects.filter(Q(active=True) | Q(assets__pk=pk or 0)).distinct()
        self.fields["articles"].queryset = Article.objects.exclude(kind=Article.Kind.SECTION).order_by("title")
        for name in ("contracts", "maintenances", "articles"):
            self.fields[name].required = False
            self.fields[name].widget.attrs.update({"size": 6})
        self.fields["contracts"].help_text = gettext("Garanzie, contratti di assistenza, licenze legate a questo apparato.")

    def clean(self):
        d = super().clean()
        if d.get("purchase_date") and d.get("warranty_end") and d["warranty_end"] < d["purchase_date"]:
            self.add_error("warranty_end", gettext("La garanzia finisce prima dell'acquisto."))
        return d


def _filtered(request):
    q = request.GET.get("q", "").strip()
    kind = request.GET.get("tipo", "")
    status = request.GET.get("stato", "attivi")
    ente = request.GET.get("ente", "")
    qs = Asset.objects.select_related("owner", "supplier").prefetch_related("entities")
    qs = filter_by_entity(qs, ente)
    if q:
        qs = qs.filter(Q(name__icontains=q) | Q(hostname__icontains=q) | Q(ip_address__icontains=q)
                       | Q(serial__icontains=q) | Q(asset_tag__icontains=q) | Q(model__icontains=q)
                       | Q(manufacturer__icontains=q) | Q(location__icontains=q) | Q(mac_address__icontains=q))
    if kind:
        qs = qs.filter(kind=kind)
    if status == "attivi":
        qs = qs.exclude(status=Asset.Status.RETIRED)
    elif status == "garanzia":
        qs = qs.exclude(status=Asset.Status.RETIRED).filter(warranty_end__isnull=False,
                                                            warranty_end__lte=timezone.localdate() + timedelta(days=Asset.WARRANTY_NOTICE_DAYS))
    elif status in Asset.Status.values:
        qs = qs.filter(status=status)
    return qs, {"q": q, "kind": kind, "status": status, "ente": ente}


@login_required
def asset_list(request):
    qs, flt = _filtered(request)
    live = Asset.objects.exclude(status=Asset.Status.RETIRED)
    counts = dict(live.values_list("kind").annotate(n=Count("pk")))
    stats = {
        "total": live.count(),
        "warranty_soon": sum(1 for a in live.filter(warranty_end__isnull=False) if a.warranty_state in ("expired", "expiring")),
        "kinds": [(k, label, counts.get(k, 0)) for k, label in Asset.Kind.choices if counts.get(k)],
    }
    return render(request, "core/asset_list.html", {
        "assets": qs, **flt, "kinds": Asset.Kind.choices, "statuses": Asset.Status.choices, "stats": stats,
        "entities": Entity.objects.filter(active=True), "can_edit": can(request.user, "assets.edit")})


@login_required
def asset_detail(request, pk):
    a = get_object_or_404(Asset.objects.select_related("owner", "supplier"), pk=pk)
    return render(request, "core/asset_detail.html", {
        "a": a, "contracts": a.contracts.select_related("supplier").order_by("status", "end_date"),
        "maintenances": a.maintenances.all(), "licenses": a.licenses.select_related("contract", "key", "user"), "articles": a.articles.all(), "changes": a.related_changes()[:10],
        "events": a.audit_events(), "can_edit": can(request.user, "assets.edit")})


@login_required
def asset_edit(request, pk=None):
    a = get_object_or_404(Asset, pk=pk) if pk else Asset()
    if not pk and request.GET.get("copia", "").isdigit():  # parte da un apparato simile
        src = Asset.objects.filter(pk=int(request.GET["copia"])).first()
        initial = {f: getattr(src, f) for f in ("kind", "manufacturer", "model", "location", "os_firmware", "supplier",
                                                "purchase_date", "warranty_end", "owner")} if src else {}
    else:
        initial = {}
    tracker = audit.ChangeTracker(a, FIELDS_LOG)
    form = AssetForm(request.POST or None, instance=a, initial=initial)
    if request.method == "POST" and form.is_valid():
        a = form.save(commit=False)
        if tracker.is_new:
            a.created_by = request.user
        a.save()
        form.save_m2m()
        if tracker.is_new:
            audit.log(a, request.user, "created", gettext("Aggiunto all'inventario: «{name}» ({kind})").format(
                name=a.name, kind=a.get_kind_display()))
        else:
            tracker.log_update(a, request.user)
        messages.success(request, gettext("Apparato salvato."))
        return redirect(a)
    known = Asset.objects.exclude(location="").values_list("location", flat=True).distinct().order_by("location")
    makers = Asset.objects.exclude(manufacturer="").values_list("manufacturer", flat=True).distinct().order_by("manufacturer")
    return render(request, "core/asset_form.html", {"form": form, "a": a, "locations": known, "makers": makers})


@login_required
def asset_export(request):
    """Elenco filtrato in CSV (per Excel: separatore punto e virgola, con BOM)."""
    qs, _ = _filtered(request)
    resp = HttpResponse(content_type="text/csv; charset=utf-8")
    resp["Content-Disposition"] = f'attachment; filename="inventario_{timezone.localdate():%Y-%m-%d}.csv"'
    resp.write("﻿")
    w = csv.writer(resp, delimiter=";")
    w.writerow([gettext("Nome"), gettext("Tipo"), gettext("Stato"), gettext("Marca"), gettext("Modello"),
                gettext("Numero di serie"), gettext("N. inventario"), gettext("Sede / locale"), gettext("Comuni / enti"),
                gettext("Nome host"), gettext("Indirizzo IP"), gettext("MAC"), gettext("Sistema / firmware"),
                gettext("Data di acquisto"), gettext("Fine garanzia"), gettext("Fornitore"), gettext("Referente")])
    for a in qs:
        w.writerow([a.name, a.get_kind_display(), a.get_status_display(), a.manufacturer, a.model, a.serial, a.asset_tag,
                    a.location, ", ".join(e.name for e in a.entities.all()), a.hostname, a.ip_address, a.mac_address,
                    a.os_firmware, a.purchase_date.strftime("%d/%m/%Y") if a.purchase_date else "",
                    a.warranty_end.strftime("%d/%m/%Y") if a.warranty_end else "",
                    a.supplier.name if a.supplier else "", display_name(a.owner) if a.owner else ""])
    return resp
