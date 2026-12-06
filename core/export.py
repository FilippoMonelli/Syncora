"""Export del registro di progetto in PDF, con impronte per verificarne l'integrità."""
import hashlib
import json

from django.utils import timezone
from django.utils.translation import gettext
from reportlab.lib import colors
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import KeepTogether, Paragraph, Spacer, Table, TableStyle

from . import audit
from .models import AuditEvent, ExportRecord, LogEntry, SiteConfig
from .pdf import ACCENT, FRAME_WIDTH, LINE, SOFT, PdfDocument, text
from .utils import display_name, sha256_of

_t = text  # abbreviazione usata in tutto il modulo


def _d(dt, with_time=False):
    if not dt:
        return "—"
    if with_time:
        return timezone.localtime(dt).strftime("%d/%m/%Y %H:%M")
    return dt.strftime("%d/%m/%Y")



def _file_sha256(att):
    try:
        with att.file.open("rb") as f:
            return sha256_of(f)
    except Exception:
        return ""


def collect(project):
    """Tutti i dati del progetto in forma ordinata: è ciò che l'impronta certifica."""
    tasks = list(project.tasks.select_related("assignee").order_by("created_at", "id"))
    log = list(project.log_entries.exclude(kind=LogEntry.Kind.SYSTEM).select_related("author").order_by("created_at", "id"))
    legacy = list(project.log_entries.filter(kind=LogEntry.Kind.SYSTEM).select_related("author").order_by("created_at"))
    events = list(AuditEvent.objects.filter(chain_key=audit.chain_key_for(project)).order_by("id"))
    attachments = list(project.attachments.select_related("uploaded_by").order_by("uploaded_at"))
    ok, n, chain_hash, bad = AuditEvent.verify_chain(audit.chain_key_for(project))

    data = {
        "progetto": {
            "id": project.pk, "codice": project.code, "titolo": project.title, "area": project.area,
            "descrizione": project.description, "responsabile": display_name(project.owner),
            "coinvolti": sorted(display_name(u) for u in project.members.all()),
            "stato": project.get_status_display(), "priorita": project.get_priority_display(),
            "inizio": _d(project.start_date), "scadenza": _d(project.due_date),
            "completato": _d(project.completed_at, True) if project.completed_at else "",
            "ripetizione": project.get_recurrence_display() if project.recurrence else "",
            "dipende_da": [str(x) for x in project.dependencies()],
            "creato": _d(project.created_at, True),
        },
        "attivita": [{
            "titolo": t.title, "assegnato": display_name(t.assignee), "stato": t.get_status_display(),
            "scadenza": _d(t.due_date), "completata": _d(t.completed_at, True) if t.completed_at else "",
            "note": t.description,
        } for t in tasks],
        "diario": [{
            "data": _d(e.created_at, True), "autore": display_name(e.author), "tipo": e.get_kind_display(), "testo": e.text,
        } for e in log],
        "documenti": [{
            "nome": a.filename, "caricato_da": display_name(a.uploaded_by), "data": _d(a.uploaded_at, True),
            "sha256": _file_sha256(a),
        } for a in attachments],
        "timeline": [{"data": _d(e.created_at, True), "utente": e.user_label, "evento": e.message, "hash": e.hash}
                     for e in events],
        "eventi_precedenti": [{"data": _d(e.created_at, True), "utente": display_name(e.author), "evento": e.text} for e in legacy],
        "catena": {"integra": ok, "eventi": len(events), "hash_finale": chain_hash,
                   "primo_evento_alterato": bad.pk if bad else None},
    }
    content_hash = hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return data, content_hash


def build_pdf(project, user):
    """Crea il PDF, lo registra e ritorna (bytes, ExportRecord)."""
    cfg = SiteConfig.get()
    data, content_hash = collect(project)
    record = ExportRecord.objects.create(
        project=project, project_label=str(project)[:250], user=user, user_label=display_name(user),
        content_hash=content_hash, chain_hash=data["catena"]["hash_finale"],
    )
    pr = data["progetto"]
    doc = PdfDocument(gettext("{site_name} · Export n. {pk} · {pr} · impronta {content_hash}…").format(site_name=cfg.site_name, pk=record.pk, pr=pr['titolo'][:60], content_hash=content_hash[:16]),
                      title=gettext("Registro – {pr}").format(pr=pr['titolo']), author=display_name(user),
                      subject=gettext("Export n. {pk}").format(pk=record.pk), creator=cfg.site_name)
    st = {
        "h1": doc.style("h1", 17, 21, bold=True, textColor=colors.black, spaceAfter=2),
        "h2": doc.style("h2", 11.5, 15, bold=True, textColor=ACCENT, spaceBefore=12, spaceAfter=6),
        "body": doc.style("body", 9.2, 12.5),
        "small": doc.small,
        "cell": doc.style("cell", 8.4, 10.8),
        "head": doc.head,
        "mono": ParagraphStyle("mono", fontName="Courier", fontSize=7.4, leading=9.5),
    }
    P = Paragraph
    W = FRAME_WIDTH
    story = doc.story

    def table(header, rows, widths):
        return doc.data_table(header, rows, widths, st["cell"], padding=4, side_padding=4)

    sub = " · ".join(x for x in [pr["codice"], pr["area"]] if x)
    doc.header(gettext("{site_name} · Registro di progetto").format(site_name=cfg.org_name or cfg.site_name), pr["titolo"], sub or None, title_style=st["h1"])

    facts = [
        (gettext("Stato"), pr["stato"]), (gettext("Responsabile"), pr["responsabile"]), (gettext("Priorità"), pr["priorita"]),
        (gettext("Inizio"), pr["inizio"]), (gettext("Scadenza"), pr["scadenza"]),
    ]
    if pr["completato"]:
        facts.append((gettext("Completato"), pr["completato"]))
    if pr["ripetizione"]:
        facts.append((gettext("Ripetizione"), pr["ripetizione"]))
    if pr["dipende_da"]:
        facts.append((gettext("Inizia dopo"), ", ".join(pr["dipende_da"])))
    if pr["coinvolti"]:
        facts.append((gettext("Persone coinvolte"), ", ".join(pr["coinvolti"])))
    facts.append((gettext("Creato il"), pr["creato"]))
    ft = Table([[P(_t(k), st["head"]), P(_t(v), st["cell"])] for k, v in facts], colWidths=[38 * mm, W - 38 * mm])
    ft.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, -1), 0.4, LINE), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                            ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3)]))
    story.append(ft)
    if pr["descrizione"]:
        story.append(Spacer(1, 8))
        story.append(P(_t(pr["descrizione"]), st["body"]))

    def section(title, rows, empty, header, widths):
        story.append(P(title, st["h2"]))
        story.append(table(header, rows, widths) if rows else P(empty, st["small"]))

    section(gettext("Attività"), [[a["titolo"] + (f"\n{a['note']}" if a["note"] else ""), a["assegnato"], a["scadenza"],
                          a["stato"], a["completata"] or "—"] for a in data["attivita"]], gettext("Nessuna attività."),
            [gettext("Attività"), gettext("Assegnata a"), gettext("Scadenza"), gettext("Stato"), gettext("Completata")], [.38, .18, .13, .13, .18])
    section(gettext("Diario di bordo"), [[e["data"], e["autore"], e["tipo"], e["testo"]] for e in data["diario"]], gettext("Nessuna voce."),
            [gettext("Data"), gettext("Autore"), gettext("Tipo"), gettext("Testo")], [.15, .16, .17, .52])
    section(gettext("Documenti allegati"), [[d["nome"], d["caricato_da"], d["data"], P(d["sha256"] or gettext("file non leggibile"), st["mono"])]
                                   for d in data["documenti"]], gettext("Nessun documento."),
            [gettext("Documento"), gettext("Caricato da"), gettext("Data"), "Impronta SHA-256"], [.28, .16, .15, .41])
    rows = [[e["data"], e["utente"], e["evento"] + gettext(" (registro precedente)")] for e in data["eventi_precedenti"]]
    rows += [[e["data"], e["utente"], e["evento"]] for e in data["timeline"]]
    section(gettext("Timeline completa"), rows, gettext("Nessun evento."), [gettext("Data e ora"), gettext("Utente"), gettext("Evento")], [.17, .18, .65])

    c = data["catena"]
    integrity = [
        P(gettext("Integrità del documento"), st["h2"]),
        P(_t(
            gettext("Export n. {pk}, generato il {d} da {display_name}. ").format(pk=record.pk, d=_d(record.created_at, True), display_name=display_name(user))
            + (gettext("La timeline è integra: tutti gli eventi sono concatenati e nessuno risulta modificato.")
               if c["integra"] else
               gettext("ATTENZIONE: la catena della timeline risulta alterata a partire dall'evento {c}.").format(c=c['primo_evento_alterato']))
        ), st["body"]),
        Spacer(1, 5),
        Table([
            [P(gettext("IMPRONTA DEL CONTENUTO (SHA-256)"), st["head"]), P(content_hash, st["mono"])],
            [P(gettext("ULTIMO ANELLO DELLA TIMELINE"), st["head"]), P(c["hash_finale"] or "—", st["mono"])],
            [P("EVENTI REGISTRATI", st["head"]), P(str(c["eventi"]), st["cell"])],
        ], colWidths=[55 * mm, W - 55 * mm], style=TableStyle([
            ("BOX", (0, 0), (-1, -1), 0.6, LINE), ("BACKGROUND", (0, 0), (0, -1), SOFT),
            ("LINEBELOW", (0, 0), (-1, -2), 0.4, LINE), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ])),
        Spacer(1, 5),
        P(_t(gettext("Per verificare che questo PDF non sia stato modificato, caricalo nella pagina «Verifica documento» di {site_name} ({public_url}/verifica/): il file viene confrontato con l'impronta registrata al momento dell'esportazione.").format(site_name=cfg.site_name, public_url=cfg.public_url)), st["small"]),
    ]
    story.append(KeepTogether(integrity))
    pdf = doc.render()
    record.pdf_sha256 = hashlib.sha256(pdf).hexdigest()
    ExportRecord.objects.filter(pk=record.pk).update(pdf_sha256=record.pdf_sha256)
    audit.record(project, user, "export", gettext("Esportato il registro in PDF (export n. {pk})").format(pk=record.pk),
                 data={"export": record.pk, "impronta_contenuto": content_hash, "sha256_pdf": record.pdf_sha256})
    return pdf, record
