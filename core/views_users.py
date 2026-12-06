"""Gestione utenti e ruoli (solo super amministratore)."""
from django import forms
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.contrib.auth.password_validation import validate_password
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext, gettext_lazy
from django.views.decorators.http import require_POST

from . import audit
from .models import Membership, Office, Profile, SiteConfig
from .roles import superuser_required
from .utils import safe_next

User = get_user_model()


class NewUserForm(forms.Form):
    username = forms.CharField(label=gettext_lazy("Nome utente"), max_length=150)
    first_name = forms.CharField(label=gettext_lazy("Nome"), max_length=150, required=False)
    last_name = forms.CharField(label=gettext_lazy("Cognome"), max_length=150, required=False)
    email = forms.EmailField(label=gettext_lazy("Email"), required=False)
    role = forms.ChoiceField(label=gettext_lazy("Ruolo"), choices=Profile.Role.choices, initial=Profile.Role.TECHNICIAN)
    password = forms.CharField(label=gettext_lazy("Password iniziale"), widget=forms.PasswordInput(render_value=False))

    def clean_username(self):
        u = self.cleaned_data["username"].strip()
        if User.objects.filter(username__iexact=u).exists():
            raise forms.ValidationError(gettext("Esiste già un utente con questo nome."))
        return u

    def clean_password(self):
        pw = self.cleaned_data["password"]
        validate_password(pw)
        return pw


@superuser_required
def users_admin(request):
    form = NewUserForm(request.POST or None) if request.POST.get("action") == "create" else NewUserForm()
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "create" and form.is_valid():
            d = form.cleaned_data
            u = User.objects.create_user(d["username"], d["email"], d["password"], first_name=d["first_name"],
                                         last_name=d["last_name"])
            Profile.objects.update_or_create(user=u, defaults={"role": d["role"]})
            office = getattr(request, "office", None) or Office.objects.first()
            Membership.objects.update_or_create(user=u, office=office, defaults={"role": d["role"]})
            audit.record(None, request.user, "user", gettext("Creato l'utente locale {username} ({Role})").format(username=u.username, Role=Profile.Role(d['role']).label))
            messages.success(request, gettext("Utente {username} creato.").format(username=u.username))
            return redirect("users_admin")
        if action == "save":
            n = 0
            offices = list(Office.objects.filter(active=True))
            labels = dict(Profile.Role.choices)
            for u in User.objects.all():
                if f"seen_{u.pk}" not in request.POST:
                    continue
                changes = []
                active = request.POST.get(f"active_{u.pk}") == "1" or u == request.user  # non ci si disattiva da soli
                if u.is_active != active:
                    u.is_active = active
                    u.save(update_fields=["is_active"])
                    changes.append("attivo" if active else "disattivato")
                for o in offices:
                    role = request.POST.get(f"role_{u.pk}_{o.pk}", "")
                    m = Membership.objects.filter(user=u, office=o).first()
                    if role in Profile.Role.values:
                        if not m or m.role != role:
                            Membership.objects.update_or_create(user=u, office=o, defaults={"role": role})
                            changes.append(f"{o.name}: {labels[role]}")
                    elif m:
                        m.delete()
                        changes.append(gettext("{name}: nessun accesso").format(name=o.name))
                if changes:
                    audit.record(None, request.user, "user", gettext("Utente {username}: ").format(username=u.username) + ", ".join(changes))
                    n += 1
            messages.success(request, gettext("Salvato ({n} utenti modificati).").format(n=n))
            return redirect("users_admin")
    offices = list(Office.objects.filter(active=True))
    users = list(User.objects.select_related("profile").order_by("-is_active", "first_name", "username"))
    memberships = {(m.user_id, m.office_id): m.role for m in Membership.objects.all()}
    for u in users:
        u.is_ldap = not u.has_usable_password()
        has_any = any((u.pk, o.pk) in memberships for o in offices)
        fallback = getattr(getattr(u, "profile", None), "role", "technician")
        u.office_roles = [(o, memberships.get((u.pk, o.pk), fallback if not has_any and o == offices[0] else ""))
                          for o in offices]
    return render(request, "core/users_admin.html", {
        "users": users, "form": form, "roles": Profile.Role.choices, "cfg": SiteConfig.get(), "section": "utenti",
        "offices": offices, "local_users": [u for u in users if not u.is_ldap]})


@superuser_required
@require_POST
def user_set_password(request, pk):
    u = get_object_or_404(User, pk=pk)
    if not u.has_usable_password():
        messages.error(request, gettext("{username} è un utente di Active Directory: la password si cambia sul dominio, non qui.").format(username=u.username))
        return redirect("users_admin")
    pw = request.POST.get("password", "")
    pw2 = request.POST.get("password2", pw)
    if not pw:
        messages.error(request, gettext("Password di {username} non cambiata: inserisci la nuova password.").format(username=u.username))
        return redirect("users_admin")
    if pw != pw2:
        messages.error(request, gettext("Password di {username} non cambiata: le due password non coincidono.").format(username=u.username))
        return redirect("users_admin")
    try:
        validate_password(pw, u)
    except forms.ValidationError as e:
        messages.error(request, gettext("Password di {username} non cambiata: ").format(username=u.username) + " ".join(e.messages))
        return redirect("users_admin")
    u.set_password(pw)
    u.save(update_fields=["password"])
    if u == request.user:
        from django.contrib.auth import update_session_auth_hash
        update_session_auth_hash(request, u)  # resta collegato chi cambia la propria
    audit.record(None, request.user, "user", gettext("Reimpostata la password dell'utente locale {username}").format(username=u.username))
    messages.success(request, gettext("Password di {username} reimpostata. Comunicala all'utente: potrà cambiarla da «Profilo» → «Cambia password».").format(username=u.username))
    return redirect("users_admin")


# --- Backup -----------------------------------------------------------------------
class BackupSettingsForm(forms.ModelForm):
    class Meta:
        model = SiteConfig
        fields = ["backup_enabled", "backup_hour", "backup_keep"]

    def clean_backup_hour(self):
        h = self.cleaned_data["backup_hour"]
        if not 0 <= h <= 23:
            raise forms.ValidationError(gettext("Un'ora tra 0 e 23."))
        return h


@superuser_required
def backup_admin(request):
    from .backup import backup_dir, create_backup, list_backups
    from .models import BackupLog

    cfg = SiteConfig.get()
    form = BackupSettingsForm(request.POST if request.POST.get("action") == "save" else None, instance=cfg)
    if request.method == "POST":
        if request.POST.get("action") == "save" and form.is_valid():
            form.save()
            messages.success(request, gettext("Impostazioni del backup salvate."))
            return redirect("backup_admin")
        if request.POST.get("action") == "run":
            entry = create_backup(user=request.user, kind="manual")
            audit.record(None, request.user, "backup", (gettext("Backup manuale: {filename} (riuscito)") if entry.ok else gettext("Backup manuale: {filename} (non riuscito)")).format(filename=entry.filename))
            if entry.ok:
                messages.success(request, gettext("Backup creato: {filename}").format(filename=entry.filename))
            else:
                messages.error(request, gettext("Backup non riuscito: {message}").format(message=entry.message))
            return redirect("backup_admin")
    files = [{"name": f.name, "size": f.stat().st_size, "mtime": f.stat().st_mtime} for f in list_backups()]
    total = sum(f["size"] for f in files)
    from datetime import datetime
    from django.utils import timezone as tz
    for f in files:
        f["date"] = tz.make_aware(datetime.fromtimestamp(f["mtime"]))
    return render(request, "core/backup_admin.html", {
        "form": form, "cfg": cfg, "files": files, "total": total, "dir": backup_dir(), "section": "backup",
        "logs": BackupLog.objects.select_related("user")[:15],
        "last_ok": BackupLog.objects.filter(ok=True).first(), "last": BackupLog.objects.first()})


@superuser_required
def backup_download(request, name):
    from django.http import FileResponse, Http404

    from .backup import safe_path

    p = safe_path(name)
    if not p:
        raise Http404()
    audit.record(None, request.user, "backup", gettext("Scaricato il backup {name}").format(name=name))
    return FileResponse(open(p, "rb"), as_attachment=True, filename=name)



# --- Uffici -------------------------------------------------------------------------
@superuser_required
def offices_admin(request):
    from .models import Entity
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "add_office" and request.POST.get("name", "").strip():
            name = request.POST["name"].strip()[:100]
            if Office.objects.filter(name__iexact=name).exists():
                messages.error(request, gettext("Esiste già un ufficio con questo nome."))
            else:
                o = Office.objects.create(name=name)
                Membership.objects.get_or_create(user=request.user, office=o, defaults={"role": "manager"})
                audit.record(None, request.user, "office", gettext("Creato l'ufficio «{name}»").format(name=o.name))
                messages.success(request, gettext("Ufficio «{name}» creato. Assegna le persone in «Utenti e ruoli».").format(name=o.name))
        elif action == "save_offices":
            for o in Office.objects.all():
                name = request.POST.get(f"name_{o.pk}", "").strip()
                active = request.POST.get(f"active_{o.pk}") == "1"
                if active is False and Office.objects.filter(active=True).exclude(pk=o.pk).count() == 0:
                    active = True  # deve restare almeno un ufficio attivo
                changed = False
                if name and name != o.name and not Office.objects.filter(name__iexact=name).exclude(pk=o.pk).exists():
                    o.name, changed = name[:100], True
                if active != o.active:
                    o.active, changed = active, True
                rec = request.POST.get(f"rec_{o.pk}", "").strip()
                if rec != o.report_recipients:
                    o.report_recipients, changed = rec, True
                if changed:
                    o.save()
            messages.success(request, gettext("Uffici salvati."))
        elif action == "add_entities":
            n = 0
            for line in request.POST.get("entities", "").splitlines():
                name = line.strip()[:100]
                if name and not Entity.objects.filter(name__iexact=name).exists():
                    Entity.objects.create(name=name, order=Entity.objects.count())
                    n += 1
            messages.success(request, gettext("Aggiunti {n} enti.").format(n=n))
        elif action == "save_entities":
            for e in Entity.objects.all():
                name = request.POST.get(f"ename_{e.pk}", "").strip()
                if name and name != e.name and not Entity.objects.filter(name__iexact=name).exclude(pk=e.pk).exists():
                    e.name = name[:100]
                e.short = request.POST.get(f"eshort_{e.pk}", "").strip()[:12]
                e.active = request.POST.get(f"eactive_{e.pk}") == "1"
                e.save()
            messages.success(request, gettext("Enti salvati."))
        return redirect("offices_admin")
    from django.db.models import Count
    offices = Office.objects.annotate(n_users=Count("memberships", distinct=True))
    from .models import Project
    counts = dict(Project.all_objects.values_list("office").annotate(n=Count("id")))
    for o in offices:
        o.n_projects = counts.get(o.pk, 0)
    return render(request, "core/offices_admin.html", {
        "offices": offices, "entities": Entity.objects.all(), "cfg": SiteConfig.get(), "section": "uffici"})


@login_required
@require_POST
def set_office(request, pk):
    from .offices import user_offices
    if any(o.pk == pk for o in user_offices(request.user)):
        request.session["office_id"] = pk
    nxt = safe_next(request, "/")
    # dopo il cambio di ufficio si torna a una pagina d'elenco, non al dettaglio di un oggetto dell'altro ufficio
    return redirect(nxt if nxt.count("/") <= 2 else "/")
