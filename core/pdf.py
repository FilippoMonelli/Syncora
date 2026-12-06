"""Base comune dei PDF dell'app: registro di progetto, report mensile, base di conoscenza, verbali.

Prima ogni generatore ridefiniva font, colori, stili, tabelle, piè di pagina e margini.
Qui c'è un solo `PdfDocument` (schema "template method"): il generatore aggiunge i contenuti
a `doc.story` e `doc.render()` si occupa di impaginazione e piè di pagina, uguali per tutti.

    doc = PdfDocument(footer="Syncora · Verbale del 10/11/2026", title="Verbale", author=...)
    doc.header("Ufficio IT", "Verbale · Riunione", "10/11/2026, ore 9:30")
    doc.story.append(doc.data_table(["Data", "Testo"], rows, [.2, .8]))
    pdf_bytes = doc.render()
"""
import io
import os
import re
from xml.sax.saxutils import escape

from django.http import HttpResponse
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

# Palette (la stessa dell'interfaccia in tema chiaro)
ACCENT = colors.HexColor("#1f5f63")
MUTED = colors.HexColor("#6b706b")
LINE = colors.HexColor("#d9d5ca")
SOFT = colors.HexColor("#f3f1ec")

MARGINS = {"leftMargin": 18 * mm, "rightMargin": 18 * mm, "topMargin": 16 * mm, "bottomMargin": 18 * mm}
FRAME_WIDTH = A4[0] - 36 * mm  # larghezza utile della pagina

_FONTS = None


def fonts():
    """(normale, grassetto, unicode): DejaVu Sans se presente (copre tutti i caratteri), altrimenti Helvetica."""
    global _FONTS
    if _FONTS:
        return _FONTS
    candidates = [
        ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
        ("/usr/share/fonts/dejavu/DejaVuSans.ttf", "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf"),
    ]
    for regular, bold in candidates:
        if os.path.exists(regular) and os.path.exists(bold):
            pdfmetrics.registerFont(TTFont("Syncora", regular))
            pdfmetrics.registerFont(TTFont("Syncora-Bold", bold))
            _FONTS = ("Syncora", "Syncora-Bold", True)
            return _FONTS
    _FONTS = ("Helvetica", "Helvetica-Bold", False)
    return _FONTS


def plain(text):
    """Senza DejaVu restano solo i caratteri latin-1: sostituisce frecce e trattini tipografici."""
    text = "" if text is None else str(text)
    if not fonts()[2]:
        text = text.replace("→", "->").replace("—", "-").replace("–", "-").replace("…", "...")
        text = text.encode("latin-1", "replace").decode("latin-1")
    return text


def text(value):
    """Testo sicuro per un Paragraph: caratteri stampabili, XML escapato, a capo come <br/>."""
    return escape(plain(value)).replace("\n", "<br/>")


def pdf_response(pdf, filename):
    """Risposta HTTP che scarica il PDF con un nome di file pulito."""
    stem, _, ext = filename.rpartition(".")
    stem = re.sub(r"[^\w-]", "_", stem, flags=re.ASCII)
    resp = HttpResponse(pdf, content_type="application/pdf")
    resp["Content-Disposition"] = f'attachment; filename="{stem}.{ext or "pdf"}"'
    return resp


class PdfDocument:
    """Un PDF A4 con i margini, i font e il piè di pagina («<testo> … Pagina N») comuni all'app."""

    def __init__(self, footer, doc_class=SimpleDocTemplate, **meta):
        self.regular, self.bold, self.unicode = fonts()
        self.footer = footer
        self.doc_class = doc_class
        self.meta = meta  # title, author, subject, creator…
        self.story = []
        self.small = self.style("small", 7.8, 10, textColor=MUTED)
        self.head = self.style("head", 7.6, 9.5, bold=True, textColor=MUTED)

    # --- stili -----------------------------------------------------------------------
    def style(self, name, size, leading, bold=False, **kw):
        return ParagraphStyle(name, fontName=self.bold if bold else self.regular, fontSize=size, leading=leading, **kw)

    # --- blocchi ricorrenti -------------------------------------------------------------
    def header(self, kicker, title, subtitle=None, title_style=None, kicker_style=None, gap=3, after=8):
        """Riga piccola (ente/ufficio), titolo grande, sottotitolo facoltativo."""
        small = kicker_style or self.small
        self.story += [Paragraph(text(kicker), small), Spacer(1, gap),
                       Paragraph(text(title), title_style or self.style("h1", 18, 22, bold=True))]
        if subtitle:
            self.story.append(Paragraph(text(subtitle), small))
        if after:
            self.story.append(Spacer(1, after))

    def data_table(self, header, rows, widths, cell_style, empty=None, padding=3, side_padding=None):
        """Tabella con intestazione grigia e righe separate. `widths` in frazioni della pagina o in punti.

        Le celle stringa diventano Paragraph; quelle già "flowable" restano come sono."""
        if not rows and empty is not None:
            return Paragraph(text(empty), self.small)
        widths = [w * FRAME_WIDTH if w <= 1 else w for w in widths]
        data = [[Paragraph(text(h).upper(), self.head) for h in header]]
        data += [[c if hasattr(c, "wrapOn") else Paragraph(text(c), cell_style) for c in r] for r in rows]
        t = Table(data, colWidths=widths, repeatRows=1)
        style = [("BACKGROUND", (0, 0), (-1, 0), SOFT), ("LINEBELOW", (0, 0), (-1, -1), .4, LINE),
                 ("VALIGN", (0, 0), (-1, -1), "TOP"),
                 ("TOPPADDING", (0, 0), (-1, -1), padding), ("BOTTOMPADDING", (0, 0), (-1, -1), padding)]
        if side_padding is not None:
            style += [("LEFTPADDING", (0, 0), (-1, -1), side_padding), ("RIGHTPADDING", (0, 0), (-1, -1), side_padding)]
        t.setStyle(TableStyle(style))
        return t

    # --- impaginazione ---------------------------------------------------------------
    def _on_page(self, canvas, doc):
        canvas.saveState()
        canvas.setFont(self.regular, 7.5)
        canvas.setFillColor(MUTED)
        canvas.drawString(18 * mm, 10 * mm, plain(self.footer))
        canvas.drawRightString(A4[0] - 18 * mm, 10 * mm, f"Pagina {doc.page}")
        canvas.restoreState()

    def render(self, multi_pass=False):
        """Impagina e ritorna i byte del PDF. `multi_pass` serve per l'indice (TableOfContents)."""
        buf = io.BytesIO()
        doc = self.doc_class(buf, pagesize=A4, **MARGINS, **self.meta)
        build = doc.multiBuild if multi_pass else doc.build
        build(self.story, onFirstPage=self._on_page, onLaterPages=self._on_page)
        return buf.getvalue()
