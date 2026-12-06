"""Rubrica fornitori."""
from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Count, Q
from django.forms import inlineformset_factory
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext, gettext_lazy
from django.views.decorators.http import require_POST

from . import audit
from .models import Contract, Supplier, SupplierContact

FIELDS_LOG = ["name", "category", "vat", "customer_code", "website", "email", "phone", "support_phone",
              "support_email", "support_portal", "address", "active"]


class SupplierForm(forms.ModelForm):
    class Meta:
        model = Supplier
        fields = ["name", "category", "vat", "customer_code", "website", "email", "phone", "support_phone",
                  "support_email", "support_portal", "address", "notes", "active"]
        widgets = {"notes": forms.Textarea(attrs={"rows": 4}), "category": forms.TextInput(attrs={"list": "categorie"})}


ContactFormSet = inlineformset_factory(
    Supplier, SupplierContact, fields=["name", "role", "email", "phone", "notes"], extra=2, can_delete=True,
    widgets={"name": forms.TextInput(attrs={"placeholder": gettext_lazy("Nome e cognome")}),
             "role": forms.TextInput(attrs={"placeholder": gettext_lazy("Ruolo")}),
             "email": forms.EmailInput(attrs={"placeholder": gettext_lazy("Email")}),
             "phone": forms.TextInput(attrs={"placeholder": gettext_lazy("Telefono")}),
             "notes": forms.TextInput(attrs={"placeholder": gettext_lazy("Note")})})



@login_required
def supplier_list(request):
    q = request.GET.get("q", "").strip()
    cat = request.GET.get("categoria", "")
    qs = Supplier.objects.annotate(
        n_active=Count("contracts", filter=Q(contracts__status=Contract.Status.ACTIVE), distinct=True))
    if request.GET.get("tutti") != "1":
        qs = qs.filter(active=True)
    if q:
        qs = qs.filter(Q(name__icontains=q) | Q(category__icontains=q) | Q(notes__icontains=q)
                       | Q(contacts__name__icontains=q) | Q(customer_code__icontains=q)).distinct()
    if cat:
        qs = qs.filter(category=cat)
    cats = Supplier.known_categories()
    return render(request, "core/supplier_list.html", {"suppliers": qs, "q": q, "cat": cat, "cats": cats,
                                                       "all": request.GET.get("tutti") == "1"})


@login_required
def supplier_detail(request, pk):
    s = get_object_or_404(Supplier, pk=pk)
    contracts = s.contracts.select_related("owner").order_by("status", "end_date")
    return render(request, "core/supplier_detail.html", {"s": s, "contracts": contracts, "contacts": s.contacts.all()})


@login_required
def supplier_edit(request, pk=None):
    s = get_object_or_404(Supplier, pk=pk) if pk else Supplier()
    tracker = audit.ChangeTracker(s, FIELDS_LOG)
    form = SupplierForm(request.POST or None, instance=s)
    formset = ContactFormSet(request.POST or None, instance=s, prefix="c")
    if request.method == "POST" and form.is_valid() and formset.is_valid():
        s = form.save()
        formset.instance = s
        formset.save()
        if tracker.is_new:
            audit.log(s, request.user, "created", gettext("Fornitore aggiunto: «{name}»").format(name=s.name))
        else:
            tracker.log_update(s, request.user)
        messages.success(request, gettext("Fornitore salvato."))
        return redirect(s)
    cats = Supplier.known_categories()
    return render(request, "core/supplier_form.html", {"form": form, "formset": formset, "s": s, "cats": cats})


@login_required
@require_POST
def supplier_link_vendors(request):
    """Collega ai fornitori della rubrica i contratti che hanno il fornitore scritto solo come testo."""
    n = 0
    for c in Contract.objects.filter(supplier__isnull=True).exclude(vendor=""):
        s = Supplier.objects.filter(name__iexact=c.vendor.strip()).first()
        if not s:
            s = Supplier.objects.create(name=c.vendor.strip())
            audit.log(s, request.user, "created", gettext("Fornitore creato dai contratti: «{name}»").format(name=s.name))
        c.supplier = s
        c.save(update_fields=["supplier"])
        n += 1
    messages.success(request, gettext("Collegati {n} contratti alla rubrica.").format(n=n))
    return redirect("supplier_list")
