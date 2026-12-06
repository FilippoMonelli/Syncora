"""Importazione del cronoprogramma (un foglio per periodo) come progetti con il diario di bordo ricostruito."""
import secrets
import time

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.utils.translation import gettext

from . import crono
from .models import Entity

TMP = "import_tmp"

# nomi completi suggeriti per le sigle usate nei cronoprogrammi (si possono cambiare nell'anteprima).
# I Comuni non servono qui: si riconoscono dagli enti già inseriti in Impostazioni → Uffici e Comuni.
SUGGESTED = {
    "unione": "Unione", "pl polizia locale": "Polizia Locale",
}


def save_upload(request, f, key):
    folder = settings.MEDIA_ROOT / TMP
    folder.mkdir(parents=True, exist_ok=True)
    for stale in folder.glob("*"):
        if stale.stat().st_mtime < time.time() - 86400:
            stale.unlink(missing_ok=True)
    token = secrets.token_hex(16)
    ext = f.name.rsplit(".", 1)[-1].lower()
    with open(folder / f"{token}.{ext}", "wb") as out:
        for chunk in f.chunks():
            out.write(chunk)
    request.session[key] = {"name": f.name, "token": token, "ext": ext}


def stored_upload(request, key):
    info = request.session.get(key) or {}
    token, ext = info.get("token", ""), info.get("ext", "")
    if not token.isalnum() or not ext.isalnum():
        return None, info
    path = settings.MEDIA_ROOT / TMP / f"{token}.{ext}"
    return (path if path.exists() else None), info


def is_cronoprogramma(name, data):
    try:
        sheets, _ = crono.parse_workbook(name, data)
    except Exception:
        return False
    return len(sheets) >= 2


def _suggest(label, entities):
    e = crono.match_entity(label, entities)
    if e:
        return f"e:{e.pk}", e.name
    k = crono.norm(label)
    if k in SUGGESTED:
        return "new", SUGGESTED[k]
    return "", label.title()


@login_required
def import_crono(request):
    path, info = stored_upload(request, "crono_file")
    if not path:
        messages.error(request, gettext("Carica di nuovo il file del cronoprogramma."))
        return redirect("import_projects")
    data = path.read_bytes()
    sheets, skipped = crono.parse_workbook(info["name"], data)
    src = request.POST if request.method == "POST" else request.GET
    try:
        ci = int(src.get("sheet", len(sheets) - 1))
        ci = min(max(ci, 0), len(sheets) - 1)
    except ValueError:
        ci = len(sheets) - 1
    include_closed = src.get("closed") == "1"
    history = src.get("history", "1") == "1"
    plan = crono.build(sheets, ci, include_closed=include_closed)
    if not history:
        # solo il foglio scelto: le sue note diventano un aggiornamento del diario, gli altri fogli non contano
        include_closed = False
        plan["closed"] = []
        for p in plan["projects"]:
            lines = [ln for ln in p.item.notes if ln.strip()]
            p.history = [(None, p.sheet.name, lines)] if lines else []
            p.first_seen = None
    all_projects = plan["projects"] + plan["closed"]

    entities = list(Entity.objects.all())
    labels = sorted({p.item.area_label for p in all_projects if p.item.area_label})
    names = sorted({n for p in all_projects for n in crono.split_names(p.item.owner)})
    people = crono.match_people(names)
    users = list(get_user_model().objects.filter(is_active=True).order_by("first_name", "username"))

    if request.method == "POST" and request.POST.get("confirm"):
        # persone ed enti come scelti nell'anteprima
        by_pk = {u.pk: u for u in users}
        chosen_people = {}
        for i, n in enumerate(names):
            v = request.POST.get(f"person_{i}", "")
            chosen_people[n] = by_pk.get(int(v)) if v.isdigit() else None
        entity_for = {}
        ents = {e.pk: e for e in entities}
        for i, lab in enumerate(labels):
            v = request.POST.get(f"area_{i}", "")
            if v.startswith("e:") and v[2:].isdigit():
                entity_for[lab] = ents.get(int(v[2:]))
            elif v == "new":
                name = (request.POST.get(f"area_name_{i}") or lab).strip()[:100]
                ent = Entity.objects.filter(name__iexact=name).first() or Entity.objects.create(name=name)
                entity_for[lab] = ent
        res = crono.import_plan(plan, request.user, chosen_people, entity_for,
                                update_existing=request.POST.get("update_existing") == "1")
        path.unlink(missing_ok=True)
        request.session.pop("crono_file", None)
        msg = gettext("Cronoprogramma importato: {res} progetti creati, {res2} aggiornati").format(res=res['created'], res2=res['updated'])
        if res["closed"]:
            msg += gettext(" (di cui {res} conclusi)").format(res=res['closed'])
        if res["log"]:
            msg += gettext(", {res} aggiornamenti ricostruiti nel diario").format(res=res['log'])
        messages.success(request, msg + ".")
        missing = [n for n, u in chosen_people.items() if not u]
        if missing:
            messages.warning(request, gettext("Referenti non collegati a un utente (annotati nella descrizione): {names}").format(names=", ".join(missing)))
        return redirect("project_list")

    area_rows = []
    for i, lab in enumerate(labels):
        value, name = _suggest(lab, entities)
        area_rows.append({"i": i, "label": lab, "value": value, "name": name,
                          "entity_pk": int(value[2:]) if value.startswith("e:") else None,
                          "count": sum(1 for p in plan["projects"] if p.item.area_label == lab)})
    person_rows = [{"i": i, "name": n, "user": people.get(n),
                    "count": sum(1 for p in plan["projects"] if n in crono.split_names(p.item.owner))}
                   for i, n in enumerate(names)]
    closed_count = (len(crono.build(sheets, ci, include_closed=True)["closed"]) if not include_closed else len(plan["closed"])) if history else 0
    return render(request, "core/import_crono.html", {
        "filename": info["name"], "sheets": sheets, "ci": ci, "skipped": skipped, "plan": plan,
        "include_closed": include_closed, "history": history, "closed_count": closed_count,
        "n_log": sum(len(p.history) for p in all_projects), "areas": area_rows, "persons": person_rows,
        "users": users, "entities": entities,
    })
