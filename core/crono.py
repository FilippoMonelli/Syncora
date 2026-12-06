"""
Importazione di un "cronoprogramma": un file Excel con un foglio per periodo (es. "Ottobre", "Gennaio 2026"),
ognuno con la fotografia dei progetti in quel momento:

    Area / Comune | Progetto | Referente | Data | NOTE (su più righe)

- I progetti vengono presi dal foglio più recente (o da quello scelto).
- La prima colonna è l'area o il Comune: i Comuni vengono collegati agli enti dell'applicazione.
- Il referente diventa il responsabile (riconosciuto anche solo dal nome, es. "Alle" → Alessandra).
- La data indicativa ("fine anno", "entro novembre", "2027", "31/12/2026") diventa la scadenza.
- Le note dei fogli precedenti ricostruiscono il diario di bordo: per ogni periodo vengono riportate
  solo le righe nuove rispetto al foglio prima.
"""
import calendar
import difflib
import io
import re
from dataclasses import dataclass, field
from datetime import date, datetime, time

from django.utils.translation import gettext

from .utils import MESI as MONTHS
from .utils import normalize as norm

MONTH_ABBR = {m[:3]: i + 1 for i, m in enumerate(MONTHS)}


def _clean(v):
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return re.sub(r"[ \t]+", " ", str(v)).strip()


# --- Lettura del file ------------------------------------------------------------------
def read_workbook(name, data):
    """Restituisce [(nome foglio, righe)] con le date già convertite."""
    sheets = []
    if name.lower().endswith(".xls"):
        import xlrd

        wb = xlrd.open_workbook(file_contents=data)
        for sh in wb.sheets():
            rows = []
            for r in range(sh.nrows):
                row = []
                for c in range(sh.ncols):
                    cell = sh.cell(r, c)
                    if cell.ctype == xlrd.XL_CELL_DATE:
                        try:
                            row.append(xlrd.xldate_as_datetime(cell.value, wb.datemode))
                        except Exception:
                            row.append(cell.value)
                    else:
                        row.append(cell.value)
                rows.append(row)
            sheets.append((sh.name, rows))
    else:
        from openpyxl import load_workbook

        wb = load_workbook(io.BytesIO(data), data_only=True, read_only=True)
        for ws in wb.worksheets:
            sheets.append((ws.title, [list(r) for r in ws.iter_rows(values_only=True)]))
    return sheets


def sheet_period(name, prev_year):
    """("Feb marz 2026", 2025) -> date(2026, 2, 1); None se il nome non indica un periodo."""
    n = norm(name)
    months = [MONTH_ABBR[w[:3]] for w in n.split() if w[:3] in MONTH_ABBR and (w in MONTHS or len(w) <= 5)]
    if not months:
        return None
    y = re.search(r"\b(20\d\d)\b", n)
    return months[0], int(y.group(1)) if y else None


def find_header(rows):
    for i, r in enumerate(rows[:8]):
        vals = [norm(_clean(v)) for v in r]
        if any(v.startswith("note") for v in vals):
            return i, vals
    return None, None


@dataclass
class Item:
    title: str
    area_label: str
    owner: str = ""
    when: list = field(default_factory=list)  # valori grezzi della colonna data
    notes: list = field(default_factory=list)
    row: int = 0


@dataclass
class Sheet:
    name: str
    index: int
    period: date = None
    items: list = field(default_factory=list)


def parse_sheet(name, rows, index):
    hi, hdr = find_header(rows)
    if hi is None:
        return None
    width = max(len(r) for r in rows) if rows else 0
    hdr = (hdr + [""] * width)[:width]
    owner_cols = [c for c, h in enumerate(hdr) if h.startswith(("referent", "in carico", "responsabil"))]
    date_cols = [c for c, h in enumerate(hdr) if "data" in h.split() or h.startswith(("data", "scadenz"))]
    note_cols = [c for c, h in enumerate(hdr) if h.startswith("note")]
    mixed = set(owner_cols) & set(date_cols)  # "In carico/data": nome o data nella stessa colonna
    first_note = note_cols[0] if note_cols else width
    # colonne senza intestazione dopo il titolo: date se sembrano date, altrimenti note
    extra = [c for c in range(2, width) if c not in owner_cols + date_cols + note_cols]
    sh = Sheet(name=name, index=index)
    # etichette di area scritte su più righe consecutive ("SICUREZZA", "GDPR", "GENERALE") = un'unica area
    labels, r = {}, hi + 1
    while r < len(rows):
        a = _clean(rows[r][0]) if rows[r] else ""
        if a:
            run, k = [a], r + 1
            while k < len(rows) and rows[k] and _clean(rows[k][0]):
                run.append(_clean(rows[k][0]))
                k += 1
            labels[r] = " / ".join(run)
            r = k
        else:
            r += 1
    label, cur = "", None
    for r in range(hi + 1, len(rows)):
        row = ([_clean(v) if not isinstance(v, (datetime, date)) else v for v in rows[r]] + [""] * width)[:width]
        t = row[1] if width > 1 else ""
        label = labels.get(r, label)
        if not any(x not in ("", None) for x in row):
            continue
        if t:
            cur = Item(title=t[:200], area_label=label, row=r + 1)
            sh.items.append(cur)
        elif cur is None:
            continue
        for c in owner_cols:
            v = row[c]
            if not v:
                continue
            if c in mixed and looks_like_when(v):
                cur.when.append(v)
            elif not cur.owner:
                cur.owner = str(v)
        for c in date_cols:
            v = row[c]
            if c in mixed or not v:
                continue
            if not cur.owner and isinstance(v, str) and re.fullmatch(r"[A-Z][a-zà-ù]+", v) and not looks_like_when(v):
                cur.owner = v  # nome scritto nella colonna sbagliata
            else:
                cur.when.append(v)
        for c in note_cols + extra:
            v = row[c]
            if not v:
                continue
            if c in extra and c < first_note and looks_like_when(v):
                cur.when.append(v)
            else:
                cur.notes.append(str(v))
    # stesso titolo ripetuto nello stesso foglio: un solo progetto
    merged = {}
    for it in sh.items:
        k = norm(it.title)
        if k in merged:
            m = merged[k]
            m.notes += it.notes
            m.when += it.when
            m.owner = m.owner or it.owner
        else:
            merged[k] = it
    sh.items = list(merged.values())
    return sh


def looks_like_when(v):
    if isinstance(v, (datetime, date)):
        return True
    return parse_when(v, 2000) is not None or norm(v) in ("sospeso", "in corso")


def parse_when(v, year, month=1):
    """Data indicativa -> data. year/month: periodo del foglio, per "fine anno", "novembre"…"""
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    s = norm(v)
    if not s:
        return None
    m = re.fullmatch(r"(20\d\d)", s)
    if m:
        return date(int(m.group(1)), 12, 31)
    m = re.search(r"\b(\d{1,2})[/.-](\d{1,2})(?:[/.-](\d{2,4}))?\b", str(v))
    if m:
        d, mo, y = int(m.group(1)), int(m.group(2)), m.group(3)
        y = (int(y) + 2000 if len(y) == 2 else int(y)) if y else year
        try:
            return date(y, mo, d)
        except ValueError:
            return None
    ym = re.search(r"\b(20\d\d)\b", s)
    y = int(ym.group(1)) if ym else year
    if "anno" in s.split() or re.search(r"\bsem", s):
        return date(y, 12, 31)
    found = [MONTH_ABBR[w[:3]] for w in s.split()
             if w[:3] in MONTH_ABBR and (w in MONTHS or w[:4] in [x[:4] for x in MONTHS])]
    if found:
        mo = found[-1]  # "settembre/ottobre" -> fine ottobre
        yy = y if ym or mo >= month - 1 else y + 1  # "gennaio" in un foglio di dicembre = anno dopo
        return date(yy, mo, calendar.monthrange(yy, mo)[1])
    return None


# --- Piano ----------------------------------------------------------------------------
def parse_workbook(name, data):
    raw = read_workbook(name, data)
    found, skipped = [], []
    for i, (n, rows) in enumerate(raw):
        per = sheet_period(n, None)
        sh = parse_sheet(n, rows, i) if per else None
        if not per or not sh or not sh.items:
            skipped.append(n)
            continue
        found.append((sh, per[0], per[1]))
    if not found:
        return [], skipped
    # anni: dove non sono scritti si deducono dall'ordine dei fogli, avanti e indietro dal primo indicato
    first = next((k for k, (_, _, y) in enumerate(found) if y), None)
    years = [None] * len(found)
    if first is None:
        first, years[0] = 0, date.today().year
    else:
        years[first] = found[first][2]
    for k in range(first + 1, len(found)):
        y, prev_m = found[k][2], found[k - 1][1]
        years[k] = y or (years[k - 1] + 1 if found[k][1] < prev_m - 1 else years[k - 1])
    for k in range(first - 1, -1, -1):
        y, next_m = found[k][2], found[k + 1][1]
        years[k] = y or (years[k + 1] - 1 if found[k][1] > next_m + 1 else years[k + 1])
    sheets = []
    for (sh, month, _), y in zip(found, years):
        sh.period = date(y, month, 1)
        sheets.append(sh)
    return sheets, skipped


def match_titles(items_a, items_b, cutoff=0.86):
    """Abbina i progetti di due fogli per titolo (esatto o molto simile). Ritorna {id(a): b}."""
    out, by_norm = {}, {}
    for b in items_b:
        by_norm.setdefault(norm(b.title), b)
    rest = []
    for a in items_a:
        b = by_norm.get(norm(a.title))
        if b:
            out[id(a)] = b
        else:
            rest.append(a)
    used = {id(b) for b in out.values()}
    cands = {norm(b.title): b for b in items_b if id(b) not in used}
    for a in rest:
        close = difflib.get_close_matches(norm(a.title), list(cands), n=1, cutoff=cutoff)
        if close:
            out[id(a)] = cands.pop(close[0])
    return out


@dataclass
class PlanProject:
    item: Item
    sheet: Sheet
    history: list = field(default_factory=list)  # [(data, foglio, righe nuove)]
    first_seen: date = None
    due: date = None
    when_text: str = ""
    closed_on: date = None  # per i progetti usciti dal cronoprogramma


def build(sheets, current_index=None, include_closed=False):
    """current_index: indice (in sheets) del foglio da cui prendere i progetti; di default l'ultimo."""
    if not sheets:
        return {"projects": [], "closed": []}
    ci = len(sheets) - 1 if current_index is None else current_index
    cur = sheets[ci]
    chains = {id(it): [(cur, it)] for it in cur.items}
    # risale i fogli precedenti, abbinando ogni progetto al foglio prima
    tip = {id(it): it for it in cur.items}
    misses = {k: 0 for k in tip}
    for s in reversed(sheets[:ci]):
        live = [tip[k] for k in tip if misses[k] < 3]
        m = match_titles(live, s.items)
        for k, it in list(tip.items()):
            if misses[k] >= 3:
                continue  # assente da 3 fogli: la storia più vecchia è di un altro progetto
            prev = m.get(id(it))
            if prev:
                chains[k].insert(0, (s, prev))
                tip[k], misses[k] = prev, 0
            else:
                misses[k] += 1
    projects = [_plan(chains[id(it)], cur) for it in cur.items]

    closed = []
    if include_closed:
        # progetti presenti in fogli precedenti ma non più nel corrente
        seen = {id(it) for ch in chains.values() for _, it in ch}
        groups = []  # catene dei progetti spariti
        for si, s in enumerate(sheets[:ci]):
            for it in s.items:
                if id(it) in seen:
                    continue
                chain = [(s, it)]
                seen.add(id(it))
                k, x = si, it
                while k + 1 < ci:
                    m = match_titles([x], sheets[k + 1].items)
                    y = m.get(id(x))
                    if not y or id(y) in seen:
                        break
                    seen.add(id(y))
                    chain.append((sheets[k + 1], y))
                    k, x = k + 1, y
                groups.append(chain)
        for chain in groups:
            p = _plan(chain, chain[-1][0])
            last_idx = sheets.index(chain[-1][0])
            p.closed_on = sheets[last_idx + 1].period if last_idx + 1 < len(sheets) else None
            closed.append(p)
    return {"projects": projects, "closed": closed, "current": cur}


def _plan(chain, cur_sheet):
    s_last, it = chain[-1]
    p = PlanProject(item=it, sheet=s_last, first_seen=chain[0][0].period)
    prev_lines = set()
    for s, x in chain:
        lines = [ln for ln in x.notes if ln.strip()]
        new = [ln for ln in lines if norm(ln) not in prev_lines]
        if new:
            p.history.append((s.period, s.name, new))
        prev_lines = {norm(ln) for ln in lines}
    for v in it.when:
        d = parse_when(v, s_last.period.year, s_last.period.month)
        if d and not p.due:
            p.due = d
        if not isinstance(v, (date, datetime)):
            p.when_text = (p.when_text + "; " if p.when_text else "") + str(v)
    return p


# --- Persone ed enti --------------------------------------------------------------------
def match_people(names):
    """{nome nel file: utente o None}. Accetta 'Filippo/Alle', 'Alle' (Alessandra), piccoli refusi."""
    from django.contrib.auth import get_user_model

    users = list(get_user_model().objects.filter(is_active=True))
    out = {}
    for raw in names:
        for n in split_names(raw):
            if n in out:
                continue
            k = norm(n)
            u = None
            for test in (
                lambda x: norm(x.username) == k or norm(x.get_full_name()) == k,
                lambda x: norm(x.first_name) == k,
                lambda x: norm(x.last_name) == k,
                lambda x: len(k) >= 3 and norm(x.first_name).startswith(k),
                # "Alle" -> Alessandra, "Fillippo" -> Filippo: senza doppie
                lambda x: len(k) >= 3 and _single(norm(x.first_name)).startswith(_single(k)),
            ):
                found = [x for x in users if test(x)]
                if len(found) == 1:
                    u = found[0]
                    break
            if u is None:
                firsts = {norm(x.first_name): x for x in users if x.first_name}
                close = difflib.get_close_matches(k, list(firsts), n=1, cutoff=0.8)
                if close and len([x for x in users if norm(x.first_name) == close[0]]) == 1:
                    u = firsts[close[0]]
            out[n] = u
    return out


def _single(s):
    return re.sub(r"(.)\1+", r"\1", s)


def split_names(raw):
    return [n.strip() for n in re.split(r"[,;/+&\n]|\be\b", raw or "") if n.strip() and not looks_like_when(n.strip())]


def match_entity(label, entities):
    """'S.ANNA' -> Sant'Anna, 'VALVERDE' -> Valverde Alta, 'PL (polizia locale)' -> Polizia Locale."""
    k = norm(label).replace("s ", "sant ", 1) if norm(label).startswith("s ") else norm(label)
    k = re.sub(r"\b(comune di|comune)\b", "", k).strip()
    if not k:
        return None
    for e in entities:
        names = [norm(e.name), norm(e.short)] if e.short else [norm(e.name)]
        for n in names:
            if n and (n == k or n.startswith(k + " ") or k.startswith(n + " ") or k == n.replace("'", "")):
                return e
    inner = re.search(r"\(([^)]+)\)", label or "")
    if inner:
        return match_entity(inner.group(1), entities)
    return None


def import_plan(plan, by_user, people, entity_for, update_existing=True):
    """Crea/aggiorna i progetti. people: {nome: utente}; entity_for: {etichetta area: ente o None}."""
    from django.db import transaction
    from django.utils import timezone

    from . import audit
    from .models import LogEntry, Project

    res = {"created": 0, "updated": 0, "log": 0, "closed": 0}
    tz = timezone.get_current_timezone()

    with transaction.atomic():
        for p, closed in [(p, False) for p in plan["projects"]] + [(p, True) for p in plan.get("closed", [])]:
            it = p.item
            project = Project.objects.filter(title__iexact=it.title).first() if update_existing else None
            is_new = project is None
            if is_new:
                project = Project(created_by=by_user, title=it.title, status=Project.Status.ACTIVE)
            ent = entity_for.get(it.area_label)
            if not ent and it.area_label:
                project.area = it.area_label[:100]
            elif ent and is_new:
                project.area = ""
            owners = [people.get(n) for n in split_names(it.owner)]
            owner = next((u for u in owners if u), None)
            if owner:
                project.owner = owner
            if p.due:
                project.due_date = p.due
            if p.first_seen and (is_new or not project.start_date):
                project.start_date = p.first_seen
            if norm(p.when_text) == "sospeso" and not closed:
                project.status = Project.Status.ON_HOLD
            if closed:
                project.status = Project.Status.DONE
                if p.closed_on:
                    project.completed_at = timezone.make_aware(datetime.combine(p.closed_on, time(9)), tz)
            desc = []
            if p.when_text:
                desc.append(gettext("Tempistica indicata nel cronoprogramma: {when}").format(when=p.when_text))
            unmatched = [n for n, u in zip(split_names(it.owner), owners) if not u]
            if unmatched:
                desc.append(gettext("Referente indicato nel cronoprogramma: {names}").format(names=", ".join(unmatched)))
            if desc and (is_new or not project.description):
                project.description = "\n".join(desc)
            project.save()
            if ent:
                project.entities.add(ent)
            for u in owners:
                if u:
                    project.members.add(u)
            added = 0
            for when, sheet_name, lines in p.history:
                text = gettext("Cronoprogramma «{sheet}»:").format(sheet=sheet_name) + "\n" + "\n".join(f"- {ln}" for ln in lines)
                if project.log_entries.filter(text=text).exists():
                    continue
                LogEntry.objects.create(project=project, author=by_user, kind=LogEntry.Kind.UPDATE, text=text,
                                        created_at=timezone.make_aware(datetime.combine(when, time(9)), tz)
                                        if when else timezone.now())
                added += 1
            res["log"] += added
            msg = (gettext("Progetto importato dal cronoprogramma (foglio «{sheet}»)") if is_new
                   else gettext("Aggiornato dal cronoprogramma (foglio «{sheet}»)")).format(sheet=p.sheet.name)
            if added:
                msg += gettext(", ricostruiti {n} aggiornamenti nel diario").format(n=added)
            if closed:
                msg += gettext("; non più presente nel cronoprogramma, segnato come concluso")
                res["closed"] += 1
            audit.record(project, by_user, "import", msg,
                         data={"area": it.area_label, "referente": it.owner, "data": p.when_text, "riga": it.row})
            res["created" if is_new else "updated"] += 1
    return res
