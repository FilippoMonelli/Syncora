"""
Importazione di un documento Word (tipicamente esportato da Google Documenti) nella base di conoscenza.

Gestisce due tipi di documento:

1. Documento con INDICE: all'inizio un elenco di voci che sono collegamenti interni (segnalibri) alle
   procedure scritte più avanti. Ogni voce viene abbinata alla sua procedura:
     - per segnalibro, se il nome coincide;
     - altrimenti per titolo (i segnalibri esportati da Google spesso non coincidono con i collegamenti);
     - anche quando la procedura inizia con una riga in grassetto invece che con un titolo.
   L'indice non viene importato come testo: diventa la struttura delle voci.

2. Documento SENZA indice: i titoli diventano sezioni e procedure.

In entrambi i casi vengono mantenuti elenchi (anche annidati), grassetto/corsivo, collegamenti esterni,
immagini e i collegamenti interni tra procedure (che diventano link tra le voci).
"""
import difflib
import io
import re
import unicodedata
from dataclasses import dataclass, field

from docx import Document
from docx.oxml.ns import qn
from docx.text.hyperlink import Hyperlink
from docx.text.run import Run
from django.utils.translation import gettext

IMG = "\x00IMG:{}\x00"
IMG_RE = re.compile(r"\x00IMG:([^\x00]+)\x00")
REF_RE = re.compile(r"\]\(kb-ref:([^)]*)\)")


def norm(s):
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


@dataclass
class Block:
    i: int
    kind: str  # heading / para / title
    level: int = 0
    md: str = ""
    plain: str = ""
    bookmarks: list = field(default_factory=list)
    links: list = field(default_factory=list)  # (testo, frammento) dei collegamenti interni
    list_fmt: str = ""  # "bullet" / "decimal" / ""
    list_level: int = 0
    bold_title: bool = False
    internal_ratio: float = 0.0


def _numbering_formats(doc):
    fmts = {}
    try:
        numbering = doc.part.numbering_part.numbering_definitions._numbering
    except Exception:
        return fmts
    abstract = {}
    for an in numbering.findall(qn("w:abstractNum")):
        lv = {}
        for lvl in an.findall(qn("w:lvl")):
            f = lvl.find(qn("w:numFmt"))
            lv[lvl.get(qn("w:ilvl"))] = f.get(qn("w:val")) if f is not None else "bullet"
        abstract[an.get(qn("w:abstractNumId"))] = lv
    for num in numbering.findall(qn("w:num")):
        a = num.find(qn("w:abstractNumId"))
        if a is not None:
            fmts[num.get(qn("w:numId"))] = abstract.get(a.get(qn("w:val")), {})
    return fmts


def _run_md(run):
    out = []
    for rid in run._r.xpath(".//a:blip/@r:embed"):
        out.append(IMG.format(rid))
    text = run.text
    if text:
        core = text.strip()
        if core and run.bold and run.italic:
            text = text.replace(core, f"***{core}***")
        elif core and run.bold:
            text = text.replace(core, f"**{core}**")
        elif core and run.italic:
            text = text.replace(core, f"*{core}*")
        out.append(text)
    return "".join(out)


def _sentence_like(plain, md):
    first = plain.split("\n")[0].strip()
    return (len(first) > 100 or first.endswith((".", ":", ";")) or "](http" in md)


def parse(data):
    """Legge il documento e restituisce (titolo, blocchi, immagini {rId: (bytes, tipo, nome)})."""
    doc = Document(io.BytesIO(data))
    fmts = _numbering_formats(doc)
    images = {}
    for rid, part in doc.part.related_parts.items():
        ct = getattr(part, "content_type", "")
        if ct.startswith("image/"):
            images[rid] = (part.blob, ct, part.partname.split("/")[-1])
    title, blocks = "", []
    for i, p in enumerate(doc.paragraphs):
        style = (p.style.name if p.style is not None else "") or ""
        bookmarks = p._p.xpath(".//w:bookmarkStart/@w:name")
        parts, links, link_chars, total_chars = [], [], 0, 0
        bold_chars = 0
        for item in p.iter_inner_content():
            if isinstance(item, Hyperlink):
                text = item.text
                total_chars += len(text.strip())
                if item.fragment and not item.address:
                    link_chars += len(text.strip())
                    if links and links[-1][1] == item.fragment:  # stessa voce spezzata in più pezzi
                        links[-1] = (links[-1][0] + text, item.fragment)
                    else:
                        links.append((text, item.fragment))
                    parts.append(f"[{text.strip()}](kb-ref:{item.fragment})" if text.strip() else text)
                elif item.url or item.address:
                    url = item.url or item.address
                    parts.append(f"[{text.strip()}]({url})" if text.strip() else "")
                else:
                    parts.append(text)
                bold_chars += sum(len(r.text.strip()) for r in item.runs if r.bold)
            elif isinstance(item, Run):
                total_chars += len(item.text.strip())
                if item.bold:
                    bold_chars += len(item.text.strip())
                parts.append(_run_md(item))
        md = "".join(parts).replace("\t", " ").strip()
        md = re.sub(r"\*\*\s*\*\*", "", md)
        plain = p.text.strip()
        if not md and not bookmarks:
            continue
        b = Block(i=i, kind="para", md=md, plain=plain, bookmarks=bookmarks, links=links,
                  internal_ratio=(link_chars / total_chars) if total_chars else 0)
        if style == "Title":
            title = title or plain
            b.kind = "title"
        elif style.startswith("Heading"):
            b.kind = "heading"
            try:
                b.level = int(style.split()[-1])
            except ValueError:
                b.level = 1
        pPr = p._p.pPr
        if b.kind == "para" and pPr is not None and pPr.numPr is not None and pPr.numPr.numId is not None:
            nid = str(pPr.numPr.numId.val)
            il = str(pPr.numPr.ilvl.val if pPr.numPr.ilvl is not None else 0)
            b.list_fmt = "decimal" if fmts.get(nid, {}).get(il, "bullet") in ("decimal", "lowerLetter", "upperLetter",
                                                                              "lowerRoman", "upperRoman") else "bullet"
            b.list_level = int(il)
        if b.kind == "heading" and b.level >= 2 and _sentence_like(plain, md):
            b.kind = "para"  # Google esporta a volte come "titolo" righe che sono testo normale
        if b.kind == "para" and not b.list_fmt and style.startswith("List"):
            b.list_fmt = "decimal" if "Number" in style else "bullet"
            tail = style.split()[-1]
            b.list_level = int(tail) - 1 if tail.isdigit() else 0
        b.bold_title = (b.kind == "para" and 0 < len(plain) <= 90 and total_chars > 0
                        and bold_chars >= 0.9 * total_chars and "\n" not in plain)
        blocks.append(b)
    return title, blocks, images


# --- Piano di importazione -------------------------------------------------------------
@dataclass
class Node:
    title: str
    kind: str = "procedure"
    blocks: list = field(default_factory=list)
    children: list = field(default_factory=list)
    url: str = ""
    bookmarks: set = field(default_factory=set)
    match: str = ""  # come è stata trovata la procedura: segnalibro / titolo / grassetto / simile / fuori indice
    source_title: str = ""
    pos: int = None

    def count(self):
        return 1 + sum(c.count() for c in self.children)

    def image_count(self):
        return sum(len(IMG_RE.findall(b.md)) for b in self.blocks)


def find_index(blocks):
    """Paragrafi dell'indice: quelli fatti quasi solo di collegamenti interni, consecutivi all'inizio."""
    idx = [k for k, b in enumerate(blocks) if b.links and b.internal_ratio >= 0.8]
    if len(idx) < 5:
        return None
    end, prev = idx[0], idx[0]
    for k in idx[1:]:
        gap = [b for b in blocks[prev + 1:k] if not (b.kind in ("heading", "title") or not b.plain)]
        if len(gap) > 2:
            break
        end = prev = k
    entries, section = [], ""
    for b in blocks[:end + 1]:
        if b.kind == "heading" and not b.links and b.plain:
            section = b.plain
        single = len(b.links) == 1 and "\n" not in b.plain
        for text, frag in b.links:
            if single:
                text = b.plain  # voce con una lettera fuori dal collegamento (es. "W" + "ince")
            if text.strip():
                entries.append({"title": " ".join(text.split()), "fragment": frag, "section": section})
    return {"end": end, "entries": entries} if len(entries) >= 5 else None


def _first_line(text):
    return (text or "").split("\n")[0].strip()


def build_plan(data, split_level=None):
    title, blocks, images = parse(data)
    index = find_index(blocks)
    levels = sorted({b.level for b in blocks if b.kind == "heading" and b.plain})
    warnings = []
    body_start = index["end"] + 1 if index else 0
    body = blocks[body_start:]
    if split_level is None:
        split_level = 2 if 2 in levels else (levels[0] if levels else 1)

    boundaries = {}  # posizione in body -> {"title", "level", "match"}
    for k, b in enumerate(body):
        if b.kind == "heading" and b.level <= split_level and _first_line(b.plain):
            boundaries[k] = {"title": _first_line(b.plain), "level": b.level, "match": ""}

    if index:
        heads = [(k, norm(_first_line(b.plain))) for k, b in enumerate(body) if b.kind == "heading" and b.plain]
        bolds = [(k, norm(b.plain)) for k, b in enumerate(body) if b.bold_title]
        bm = {}
        for k, b in enumerate(body):
            for name in b.bookmarks:
                bm.setdefault(name, k)
        used = set()
        for e in index["entries"]:
            n = norm(e["title"])
            k, how = None, ""
            if e["fragment"] in bm:
                k, how = bm[e["fragment"]], "segnalibro"
                # il segnalibro a volte è sulla riga vuota prima del titolo
                while k < len(body) - 1 and not body[k].plain:
                    k += 1
            if k is None:
                k = next((h for h, t in heads if t == n and h not in used), None) or next((h for h, t in heads if t == n), None)
                how = "titolo" if k is not None else ""
            if k is None:
                k = next((h for h, t in bolds if t == n), None)
                how = "riga in grassetto" if k is not None else ""
            if k is None and len(n) >= 4:
                for h, t in heads + bolds:
                    if t and (t.startswith(n) or n.startswith(t)) and min(len(t), len(n)) >= 4:
                        k, how = h, "titolo simile"
                        break
            if k is None:
                cands = {t: h for h, t in heads + bolds if t}
                close = difflib.get_close_matches(n, list(cands), n=1, cutoff=0.8)
                if close:
                    k, how = cands[close[0]], "titolo simile"
            if k is None:
                warnings.append(gettext("Voce dell'indice non trovata nel testo: «{title}»").format(title=e["title"]))
                continue
            used.add(k)
            e["pos"] = k
            if k in boundaries:
                boundaries[k]["match"] = how
                if how != "titolo" or len(e["title"]) < len(boundaries[k]["title"]):
                    boundaries[k].setdefault("entry_title", e["title"])
            else:
                boundaries[k] = {"title": e["title"], "level": split_level, "match": how, "promoted": True}

    # sezioni (titoli di livello superiore) e procedure
    root = Node(title="", kind="section")
    stack = [(0, root)]
    order = sorted(boundaries)
    intro = body[:order[0]] if order else body
    for pos_i, k in enumerate(order):
        info = boundaries[k]
        nxt = order[pos_i + 1] if pos_i + 1 < len(order) else len(body)
        content = body[k + 1:nxt]
        head = body[k]
        extra = head.plain.split("\n")[1:] if head.kind == "heading" else []
        level = info["level"]
        while stack[-1][0] >= level:
            stack.pop()
        is_section = level < split_level
        node = Node(title=(info.get("entry_title") or info["title"])[:250], kind="section" if is_section else "procedure",
                    blocks=([Block(i=head.i, kind="para", md="\n".join(extra), plain="\n".join(extra))] if extra else []) + content,
                    match=info.get("match") or ("" if not index else "fuori indice"),
                    source_title=info["title"])
        node.pos = k
        node.bookmarks = set(head.bookmarks)
        for b in content:
            node.bookmarks.update(b.bookmarks)
        if is_section and any(b.plain for b in content):
            node.kind = "section"
        stack[-1][1].children.append(node)
        if is_section:
            stack.append((level, node))
    if any(b.plain for b in intro if b.kind != "title"):
        root.children.insert(0, Node(title="Introduzione", kind="note", blocks=[b for b in intro if b.kind != "title"]))
    for n in walk(root):
        if n is not root and n.kind == "section" and not n.children and n.blocks:
            n.kind = "note"
    # collegamenti interni: frammento -> voce
    by_pos = {n.pos: n for n in walk(root) if n is not root and n.pos is not None}
    refs = {}
    for e in (index["entries"] if index else []):
        if e.get("pos") in by_pos:
            refs.setdefault(e["fragment"], by_pos[e["pos"]])
    for n in walk(root):
        if n is not root:
            for name in n.bookmarks:
                refs.setdefault(name, n)
    return {"title": title, "nodes": root.children, "refs": refs, "images": images, "warnings": warnings, "levels": levels,
            "split": split_level, "index": index, "n_images": len(images)}


def walk(node):
    yield node
    for c in node.children:
        yield from walk(c)


def to_markdown(blocks, split_level=1):
    """Blocchi → Markdown, con elenchi annidati (livello relativo al minimo della procedura)."""
    list_levels = [b.list_level for b in blocks if b.list_fmt]
    base = min(list_levels) if list_levels else 0
    out, prev_list = [], False
    for b in blocks:
        if not b.md:
            prev_list = False
            continue
        if b.kind == "heading":
            out += ["", "#" * min(6, max(2, b.level - split_level + 1)) + " " + b.md.replace("\n", " "), ""]
            prev_list = False
        elif b.list_fmt:
            indent = "   " * max(0, b.list_level - base)
            marker = "1." if b.list_fmt == "decimal" else "-"
            if not prev_list:
                out.append("")
            text = b.md.replace("\n", "  \n" + indent + "   ")
            out.append(f"{indent}{marker} {text}")
            prev_list = True
        else:
            out += ["", b.md.replace("\n", "  \n")]
            prev_list = False
    md = "\n".join(out).strip()
    return re.sub(r"\n{3,}", "\n\n", md)


LINK_ONLY = re.compile(r"^\[([^\]]+)\]\((https?://[^)\s]+)\)$")


def materialize(plan, links_as_items=True, image_url=None, ref_url=None):
    """Trasforma il piano in un albero di dizionari {title, kind, body, url, children, ...}.

    image_url(rId) -> url dell'immagine salvata (o None per toglierla);
    ref_url(nodo) -> url della voce collegata (o None: resta solo il testo)."""
    refs = plan["refs"]
    titles, words = {}, {}
    for n in walk(Node("", children=plan.get("all_nodes", plan["nodes"]))):
        titles.setdefault(norm(n.title), n)
        words.setdefault(frozenset(norm(n.title).split()), n)

    def fix_refs(md):
        out, pos = [], 0
        for m in re.finditer(r"\[([^\]]*)\]\(kb-ref:([^)]*)\)", md):
            out.append(md[pos:m.start()])
            text, frag = m.group(1), m.group(2)
            target = refs.get(frag) or titles.get(norm(text)) or words.get(frozenset(norm(text).split()))
            url = ref_url(target) if (ref_url and target) else None
            out.append(f"[{text}]({url})" if url else text)
            pos = m.end()
        out.append(md[pos:])
        md = "".join(out)
        if image_url:
            md = IMG_RE.sub(lambda m: f"![]({image_url(m.group(1))})" if image_url(m.group(1)) else "", md)
        else:
            md = IMG_RE.sub("", md)
        return md

    def conv(n):
        d = {"title": n.title or "Senza titolo", "kind": n.kind, "url": n.url, "children": [], "node": n,
             "match": n.match, "images": n.image_count()}
        blocks, links = [], []
        for b in n.blocks:
            m = LINK_ONLY.match(b.md) if links_as_items and not b.list_fmt else None
            if m:
                links.append({"title": m.group(1)[:250], "kind": "link", "url": m.group(2), "children": [], "body": "",
                              "node": None, "match": "", "images": 0})
            else:
                blocks.append(b)
        d["body"] = fix_refs(to_markdown(blocks, plan["split"]))
        if d["kind"] == "note" and not d["body"].strip() and links:
            d["kind"] = "section"
        d["children"] = [conv(c) for c in n.children] + links
        return d

    return [conv(n) for n in plan["nodes"]]
