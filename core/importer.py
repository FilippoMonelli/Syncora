"""Importazione progetti da un file Excel (.xlsx) o CSV."""
import csv
import io
import re
from datetime import date, datetime

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Q
from django.utils.translation import gettext, gettext_lazy

from . import audit
from .models import LogEntry, Project
from .utils import normalize as norm

FIELDS = [
    ("", gettext_lazy("— ignora —")),
    ("code", gettext_lazy("Codice")),
    ("title", gettext_lazy("Titolo del progetto")),
    ("description", gettext_lazy("Descrizione")),
    ("area", gettext_lazy("Area / Ente")),
    ("owner", gettext_lazy("Responsabile / Assegnato a")),
    ("status", gettext_lazy("Stato")),
    ("priority", gettext_lazy("Priorità")),
    ("start_date", gettext_lazy("Data inizio")),
    ("due_date", gettext_lazy("Scadenza")),
    ("update", gettext_lazy("Ultimi aggiornamenti / Note")),
]

SYNONYMS = {
    "code": ["codice", "id", "cod", "n", "numero", "rif", "riferimento", "code", "ref", "reference", "no"],
    "title": ["titolo", "progetto", "nome progetto", "oggetto", "attivita", "nome", "progetti", "title", "project", "project name", "name", "subject"],
    "description": ["descrizione", "dettagli", "dettaglio", "description", "details"],
    "area": ["area", "ente", "comune", "settore", "categoria", "ambito", "servizio", "department", "category", "site"],
    "owner": ["responsabile", "assegnato", "assegnato a", "referente", "incaricato", "chi", "owner", "risorsa", "assignee", "assigned to", "responsible", "lead"],
    "status": ["stato", "status", "avanzamento", "state", "progress"],
    "priority": ["priorita", "urgenza", "importanza", "priority", "urgency"],
    "start_date": ["inizio", "data inizio", "avvio", "data avvio", "start", "start date"],
    "due_date": ["scadenza", "data scadenza", "fine", "data fine", "entro", "deadline", "termine", "due", "due date", "end", "end date"],
    "update": ["ultimi aggiornamenti", "aggiornamenti", "aggiornamento", "note", "ultimo aggiornamento", "commenti", "notes", "updates", "latest update", "comments"],
}

STATUS_WORDS = {
    Project.Status.DONE: ["complet", "chius", "fatto", "termin", "conclus", "ok", "done", "closed", "finished"],
    Project.Status.CANCELLED: ["annull", "sospes", "cancel", "dropped"],
    Project.Status.ON_HOLD: ["attesa", "bloccat", "hold", "fermo", "blocked", "waiting"],
    Project.Status.ACTIVE: ["corso", "avviat", "lavoraz", "aperto", "attivo", "progress", "started", "ongoing"],
    Project.Status.PLANNED: ["avviare", "pianific", "da fare", "nuovo", "todo", "planned", "not started", "new"],
}


def read_rows(uploaded_name, data):
    """Restituisce (intestazioni, righe) dal primo foglio."""
    if uploaded_name.lower().endswith(".csv"):
        text = data.decode("utf-8-sig", errors="replace")
        dialect = csv.Sniffer().sniff(text[:2048], delimiters=";,\t")
        rows = [r for r in csv.reader(io.StringIO(text), dialect)]
    elif uploaded_name.lower().endswith(".xls"):
        from .crono import read_workbook
        rows = read_workbook(uploaded_name, data)[0][1]
    else:
        from openpyxl import load_workbook

        wb = load_workbook(io.BytesIO(data), data_only=True, read_only=True)
        ws = wb.worksheets[0]
        rows = [list(r) for r in ws.iter_rows(values_only=True)]
    rows = [r for r in rows if any(c not in (None, "") for c in r)]
    if not rows:
        return [], []
    # l'intestazione è la prima riga con almeno 2 celle di testo
    header_idx = 0
    for i, r in enumerate(rows[:10]):
        if sum(1 for c in r if isinstance(c, str) and c.strip()) >= 2:
            header_idx = i
            break
    headers = [str(c).strip() if c is not None else f"Colonna {j+1}" for j, c in enumerate(rows[header_idx])]
    body = rows[header_idx + 1:]
    width = len(headers)
    body = [(list(r) + [None] * width)[:width] for r in body]
    return headers, body


def guess_mapping(headers):
    mapping = []
    used = set()
    for h in headers:
        n = norm(h)
        found = ""
        for field, words in SYNONYMS.items():
            if field in used:
                continue
            if n in words or any(n.startswith(w) for w in words if len(w) > 3):
                found = field
                break
        if found:
            used.add(found)
        mapping.append(found)
    return mapping


def parse_date(v):
    if v in (None, ""):
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    s = str(v).strip()
    for fmt in ("%d/%m/%Y", "%d/%m/%y", "%d-%m-%Y", "%Y-%m-%d", "%d.%m.%Y"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    return None


def parse_status(v):
    n = norm(v)
    if not n:
        return None
    for status, words in STATUS_WORDS.items():
        if any(w in n for w in words):
            return status
    return None


def parse_priority(v):
    n = norm(v)
    if not n:
        return None
    if n.startswith(("alt", "urg", "high", "3")):
        return Project.Priority.HIGH
    if n.startswith(("bass", "low", "1")):
        return Project.Priority.LOW
    return Project.Priority.MEDIUM


def find_user(name):
    """Cerca un utente per username, email, 'Nome Cognome' o cognome."""
    name = (name or "").strip()
    if not name:
        return None
    User = get_user_model()
    qs = User.objects.filter(Q(username__iexact=name) | Q(email__iexact=name))
    if qs.count() == 1:
        return qs.first()
    parts = name.split()
    if len(parts) >= 2:
        qs = User.objects.filter(
            Q(first_name__iexact=parts[0], last_name__iexact=" ".join(parts[1:]))
            | Q(last_name__iexact=parts[0], first_name__iexact=" ".join(parts[1:]))
        )
        if qs.count() == 1:
            return qs.first()
    qs = User.objects.filter(Q(last_name__iexact=name) | Q(first_name__iexact=name))
    if qs.count() == 1:
        return qs.first()
    return None


@transaction.atomic
def import_rows(headers, rows, mapping, by_user, update_existing=True):
    created = updated = skipped = 0
    unmatched = set()
    for row in rows:
        values = {}
        for field, cell in zip(mapping, row):
            if field:
                values[field] = cell
        title = str(values.get("title") or "").strip()
        if not title:
            skipped += 1
            continue
        code = str(values.get("code") or "").strip()
        if code.endswith(".0"):
            code = code[:-2]

        project = None
        if update_existing:
            qs = Project.objects.filter(code=code) if code else Project.objects.filter(title__iexact=title)
            project = qs.first()
        is_new = project is None
        if is_new:
            project = Project(created_by=by_user)

        project.title = title[:200]
        project.code = code[:30]
        if values.get("description"):
            project.description = str(values["description"]).strip()
        if values.get("area"):
            project.area = str(values["area"]).strip()[:100]
        if "start_date" in values:
            project.start_date = parse_date(values["start_date"]) or project.start_date
        if "due_date" in values:
            project.due_date = parse_date(values["due_date"]) or project.due_date
        status = parse_status(values.get("status"))
        if status:
            project.status = status
        elif is_new:
            project.status = Project.Status.ACTIVE
        prio = parse_priority(values.get("priority"))
        if prio:
            project.priority = prio

        owner_name = str(values.get("owner") or "").strip()
        owner = None
        if owner_name:
            # "Mario Rossi, Anna Bianchi" → il primo è il responsabile
            names = [n.strip() for n in re.split(r"[,;/\n]| e ", owner_name) if n.strip()]
            owners = [find_user(n) for n in names]
            owner = next((u for u in owners if u), None)
            for n, u in zip(names, owners):
                if not u:
                    unmatched.add(n)
            if owner:
                project.owner = owner
        project.save()
        if owner_name:
            for u in [find_user(n) for n in re.split(r"[,;/\n]| e ", owner_name)]:
                if u:
                    project.members.add(u)

        if is_new:
            note = gettext("Progetto importato da Excel")
            if owner_name and not owner:
                note += gettext(". Responsabile indicato nel file: {owner_name} (utente non trovato)").format(owner_name=owner_name)
            audit.record(project, by_user, "import", note, data={"riga": {k: str(v) for k, v in values.items() if v not in (None, "")}})
            created += 1
        else:
            audit.record(project, by_user, "import", gettext("Aggiornato da importazione Excel"),
                         data={"riga": {k: str(v) for k, v in values.items() if v not in (None, "")}})
            updated += 1
        upd = str(values.get("update") or "").strip()
        if upd and not project.log_entries.filter(text=upd).exists():
            LogEntry.objects.create(project=project, author=by_user, kind=LogEntry.Kind.UPDATE, text=upd)
            audit.record(project, by_user, "log_added", gettext("Diario (aggiornamento): {upd}").format(upd=upd))
    return {"created": created, "updated": updated, "skipped": skipped, "unmatched": sorted(unmatched)}
