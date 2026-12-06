"""Licenze software: product key cifrate e installazioni (a chi o su quale apparato è assegnata ogni copia)."""
from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.utils.translation import gettext, gettext_lazy
from django.views.decorators.http import require_POST

from . import audit
from .forms import DateInput, UserChoiceField, active_users
from .models import Asset, Contract, LicenseAssignment, LicenseKey


class KeyForm(forms.Form):
    key = forms.CharField(label=gettext_lazy("Product key"), max_length=500,
                          widget=forms.TextInput(attrs={"autocomplete": "off", "spellcheck": "false", "class": "mono"}))
    label = forms.CharField(label=gettext_lazy("Descrizione"), max_length=120, required=False)
    seats = forms.IntegerField(label=gettext_lazy("Installazioni coperte"), min_value=1, initial=1)


class AssignForm(forms.ModelForm):
    user = UserChoiceField(queryset=None, required=False, label=gettext_lazy("Persona"), empty_label="—")

    class Meta:
        model = LicenseAssignment
        fields = ["user", "asset", "target", "key", "assigned_on", "notes"]
        widgets = {"assigned_on": DateInput()}

    def __init__(self, *args, contract=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["user"].queryset = active_users()
        self.fields["asset"].queryset = Asset.objects.exclude(status=Asset.Status.RETIRED)
        self.fields["asset"].empty_label = "—"
        self.fields["key"].queryset = contract.keys.all() if contract else LicenseKey.objects.none()
        self.fields["key"].empty_label = "—"
        self.fields["key"].label_from_instance = lambda k: f"{k.label} ({k.masked})" if k.label else k.masked

    def clean(self):
        d = super().clean()
        if not (d.get("user") or d.get("asset") or d.get("target")):
            raise forms.ValidationError(gettext("Indica una persona, un apparato o una postazione."))
        return d


def _seats_warning(request, c):
    if c.quantity is not None and c.seats_used > c.quantity:
        messages.warning(request, gettext("Attenzione: {used} installazioni su {total} licenze acquistate.").format(
            used=c.seats_used, total=c.quantity))


@login_required
@require_POST
def key_add(request, pk):
    c = get_object_or_404(Contract, pk=pk)
    form = KeyForm(request.POST)
    if form.is_valid():
        k = LicenseKey(contract=c, label=form.cleaned_data["label"], seats=form.cleaned_data["seats"], created_by=request.user)
        k.key = form.cleaned_data["key"]
        k.save()
        # nella timeline mai la chiave: solo la descrizione e le ultime cifre
        audit.log(c, request.user, "key_added", gettext("Aggiunta la product key {key}").format(key=str(k)))
        messages.success(request, gettext("Product key salvata (cifrata)."))
    else:
        messages.error(request, gettext("Inserisci la product key."))
    return redirect(c.get_absolute_url() + "#licenza")


@login_required
@require_POST
def key_reveal(request, pk):
    """Restituisce la chiave in chiaro a chi ne ha il permesso e lo registra nella timeline."""
    k = get_object_or_404(LicenseKey.objects.select_related("contract"), pk=pk, contract__in=Contract.objects.all())
    audit.log(k.contract, request.user, "key_viewed", gettext("Vista la product key {key}").format(key=str(k)))
    value = k.key
    if not value:
        return JsonResponse({"ok": False, "error": gettext("La chiave non si può leggere: la SECRET_KEY è cambiata dopo il salvataggio.")}, status=409)
    return JsonResponse({"ok": True, "key": value})


@login_required
@require_POST
def key_delete(request, pk):
    k = get_object_or_404(LicenseKey.objects.select_related("contract"), pk=pk, contract__in=Contract.objects.all())
    c = k.contract
    label = str(k)
    k.delete()
    audit.log(c, request.user, "key_deleted", gettext("Eliminata la product key {key}").format(key=label))
    messages.success(request, gettext("Product key eliminata."))
    return redirect(c.get_absolute_url() + "#licenza")


@login_required
@require_POST
def assign_add(request, pk):
    c = get_object_or_404(Contract, pk=pk)
    form = AssignForm(request.POST, contract=c)
    if form.is_valid():
        a = form.save(commit=False)
        a.contract = c
        a.created_by = request.user
        a.save()
        audit.log(c, request.user, "assigned", gettext("Installata / assegnata a {who}").format(who=str(a)))
        messages.success(request, gettext("Installazione registrata."))
        _seats_warning(request, c)
    else:
        messages.error(request, " ".join(e for errs in form.errors.values() for e in errs))
    return redirect(c.get_absolute_url() + "#licenza")


@login_required
@require_POST
def assign_delete(request, pk):
    a = get_object_or_404(LicenseAssignment.objects.select_related("contract"), pk=pk, contract__in=Contract.objects.all())
    c = a.contract
    who = str(a)
    a.delete()
    audit.log(c, request.user, "unassigned", gettext("Liberata l'installazione di {who}").format(who=who))
    messages.success(request, gettext("Installazione liberata."))
    return redirect(c.get_absolute_url() + "#licenza")
