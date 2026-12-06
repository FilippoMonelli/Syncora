"""Base di conoscenza: procedure, note tecniche e collegamenti organizzati ad albero."""
import io

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.translation import gettext
from django.views.decorators.http import require_POST

from . import audit
from .kb_render import to_html
from .models import Article, ArticleImage, ArticleRevision, Project, SiteConfig
from .pdf import pdf_response
from .utils import display_name, safe_next

KIND_ICON = {"procedure": "☰", "note": "✎", "link": "↗", "section": "▸"}


def descendants_ids(article):
    ids, stack = set(), [article.pk]
    while stack:
        cur = stack.pop()
        for c in Article.objects.filter(parent_id=cur).values_list("pk", flat=True):
            if c not in ids:
                ids.add(c)
                stack.append(c)
    return ids


def build_tree(qs=None):
    items = list((qs or Article.objects.all()).order_by("order", "title").only("id", "title", "kind", "parent_id", "url"))
    by_parent = {}
    ids = {a.pk for a in items}
    for a in items:
        by_parent.setdefault(a.parent_id if a.parent_id in ids else None, []).append(a)

    def walk(parent, depth, seen):
        out = []
        for a in by_parent.get(parent, []):
            if a.pk in seen:
                continue
            seen.add(a.pk)
            a.depth = depth
            a.icon = KIND_ICON.get(a.kind, "•")
            a.kids = walk(a.pk, depth + 1, seen)
            out.append(a)
        return out

    return walk(None, 0, set())


def flatten(tree):
    for a in tree:
        yield a
        yield from flatten(a.kids)


class ArticleForm(forms.ModelForm):
    class Meta:
        model = Article
        fields = ["title", "kind", "parent", "url", "body", "tags", "area", "order", "projects"]
        widgets = {
            "body": forms.Textarea(attrs={"rows": 18, "class": "md-editor", "data-mentions": ""}),
            "projects": forms.SelectMultiple(attrs={"size": 5}),
            "area": forms.TextInput(attrs={"list": "aree"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        choices = [("", "— in cima —")]
        excluded = {self.instance.pk, *descendants_ids(self.instance)} if self.instance.pk else set()
        for a in flatten(build_tree()):
            if a.pk not in excluded:
                choices.append((a.pk, "   " * a.depth + a.title))
        self.fields["parent"] = forms.TypedChoiceField(label=gettext("Si trova sotto"), choices=choices, required=False,
                                                       coerce=int, empty_value=None)
        self.initial["parent"] = self.instance.parent_id
        self.fields["projects"].queryset = Project.objects.exclude(status=Project.Status.CANCELLED).order_by("title")
        self.fields["projects"].required = False
        self.fields["body"].help_text = (gettext("Formattazione semplice: **grassetto**, *corsivo*, # Titolo, - elenco, 1. passi numerati, "
                                         "- [ ] casella da spuntare, [testo](https://indirizzo), `comando` e blocchi ``` per il codice."))

    def clean_parent(self):
        pk = self.cleaned_data.get("parent")
        return Article.objects.filter(pk=pk).first() if pk else None

    def clean(self):
        d = super().clean()
        if d.get("kind") == Article.Kind.LINK and not d.get("url"):
            self.add_error("url", gettext("Per un collegamento serve l'indirizzo."))
        return d



@login_required
def kb_index(request):
    q = request.GET.get("q", "").strip()
    tag = request.GET.get("tag", "").strip()
    results = None
    if q or tag:
        qs = Article.objects.all()
        if q:
            qs = qs.filter(Q(title__icontains=q) | Q(body__icontains=q) | Q(tags__icontains=q) | Q(url__icontains=q))
        if tag:
            qs = qs.filter(tags__icontains=tag)
        results = qs.select_related("parent")[:100]
    tags = sorted({t for a in Article.objects.exclude(tags="").values_list("tags", flat=True) for t in
                   [x.strip() for x in a.split(",")] if t}, key=str.lower)
    recent = Article.objects.exclude(kind=Article.Kind.SECTION).select_related("updated_by").order_by("-updated_at")[:8]
    return render(request, "core/kb_index.html", {
        "tree": build_tree(), "results": results, "q": q, "tag": tag, "tags": tags, "recent": recent,
        "count": Article.objects.count()})


@login_required
def article_detail(request, pk):
    a = get_object_or_404(Article.objects.select_related("parent", "updated_by", "created_by"), pk=pk)
    children = a.children.order_by("order", "title")
    for c in children:
        c.icon = KIND_ICON.get(c.kind, "•")
    return render(request, "core/kb_article.html", {
        "a": a, "html": to_html(a.body), "children": children, "ancestors": a.ancestors(),
        "n_revisions": a.revisions.count(), "n_descendants": len(descendants_ids(a)), "projects": a.projects.all(), "icon": KIND_ICON.get(a.kind)})


@login_required
def article_edit(request, pk=None):
    a = get_object_or_404(Article, pk=pk) if pk else Article()
    old = (a.title, a.body, a.url) if pk else None
    initial = {}
    if not pk:
        if request.GET.get("sotto"):
            initial["parent"] = int(request.GET["sotto"]) if request.GET["sotto"].isdigit() else None
        if request.GET.get("tipo") in Article.Kind.values:
            initial["kind"] = request.GET["tipo"]
        if request.GET.get("progetto", "").isdigit():
            initial["projects"] = [int(request.GET["progetto"])]
    form = ArticleForm(request.POST or None, instance=a, initial=initial)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            if pk and old != (form.cleaned_data["title"], form.cleaned_data["body"], form.cleaned_data["url"]):
                ArticleRevision.objects.create(article=a, title=old[0], body=old[1], url=old[2],
                                               edited_by=a.updated_by, edited_at=a.updated_at)
            a = form.save(commit=False)
            if not pk:
                a.created_by = request.user
            a.updated_by = request.user
            a.save()
            form.save_m2m()
            audit.log(a, request.user, "updated" if pk else "created",
                      (gettext("Aggiornata") if pk else gettext("Creata")) + gettext(" la voce «{title}»").format(title=a.title))
        messages.success(request, gettext("Salvato."))
        return redirect(a)
    return render(request, "core/kb_form.html", {"form": form, "a": a, "areas": Project.known_areas()})


@login_required
def article_history(request, pk):
    a = get_object_or_404(Article, pk=pk)
    rev = None
    if request.GET.get("v", "").isdigit():
        rev = a.revisions.filter(pk=int(request.GET["v"])).first()
    return render(request, "core/kb_history.html", {
        "a": a, "revisions": a.revisions.select_related("edited_by"), "rev": rev,
        "rev_html": to_html(rev.body) if rev else None,
        "events": a.audit_events()[:30]})


@login_required
@require_POST
def article_restore(request, pk, rev):
    a = get_object_or_404(Article, pk=pk)
    r = get_object_or_404(ArticleRevision, pk=rev, article=a)
    with transaction.atomic():
        ArticleRevision.objects.create(article=a, title=a.title, body=a.body, url=a.url,
                                       edited_by=a.updated_by, edited_at=a.updated_at)
        a.title, a.body, a.url, a.updated_by = r.title, r.body, r.url, request.user
        a.save()
        audit.log(a, request.user, "restored", gettext("Ripristinata la versione del {localtime:%d/%m/%Y %H:%M}").format(localtime=timezone.localtime(r.edited_at)))
    messages.success(request, gettext("Versione ripristinata."))
    return redirect(a)


@login_required
@require_POST
def article_delete(request, pk):
    a = get_object_or_404(Article, pk=pk)
    parent = a.parent
    if request.POST.get("with_children") == "1":
        ids = descendants_ids(a)
        _delete_articles({a.pk} | ids, request.user, note=gettext("insieme a «{title}»").format(title=a.title), root=a.pk)
        msg = gettext("Eliminata «{title}» con {ids} voci contenute.").format(title=a.title, ids=len(ids)) if ids else gettext("Voce eliminata.")
    else:
        _delete_articles({a.pk}, request.user)
        msg = gettext("Voce eliminata; le voci contenute sono state spostate un livello sopra.")
    messages.success(request, msg)
    return redirect(parent or "kb_index")


@login_required
@require_POST
def kb_bulk_delete(request):
    ids = {int(x) for x in request.POST.getlist("ids") if x.isdigit()}
    n = _delete_articles(ids, request.user, note=gettext("eliminazione multipla")) if ids else 0
    if n:
        messages.success(request, gettext("Eliminate {n} voci.").format(n=n) if n > 1 else gettext("Voce eliminata."))
    else:
        messages.info(request, gettext("Nessuna voce selezionata."))
    return redirect(safe_next(request, "kb_index"))


def _delete_articles(ids, user, note="", root=None):
    """Elimina le voci indicate. Quelle contenute ma non selezionate salgono fino al primo antenato che resta."""
    from django.core.files.storage import default_storage
    arts = {a.pk: a for a in Article.objects.filter(pk__in=ids)}
    if not arts:
        return 0
    with transaction.atomic():
        parent_of = dict(Article.objects.values_list("pk", "parent_id"))
        for child in Article.objects.filter(parent_id__in=arts).exclude(pk__in=arts):
            p, seen = child.parent_id, set()
            while p in arts and p not in seen:
                seen.add(p)
                p = parent_of.get(p)
            Article.objects.filter(pk=child.pk).update(parent_id=p)
        files = [img.file.name for img in ArticleImage.objects.filter(article__in=arts.values()) if img.file]
        for x in arts.values():
            extra = f" ({note})" if note and x.pk != root else ""
            audit.log(x, user, "deleted", gettext("Eliminata la voce «{title}»{extra}").format(title=x.title, extra=extra), {"testo": x.body[:5000], "url": x.url})
        Article.objects.filter(pk__in=arts).delete()
        transaction.on_commit(lambda: [default_storage.delete(f) for f in files])
    return len(arts)


# --- Export PDF ------------------------------------------------------------------
def build_kb_pdf(root, user):
    from reportlab.lib import colors
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import (
        KeepTogether, PageBreak, Paragraph, Preformatted, SimpleDocTemplate, Spacer, Table, TableStyle,
    )
    from reportlab.platypus.tableofcontents import TableOfContents

    from .kb_render import inline_markup, tokens
    from .pdf import ACCENT, FRAME_WIDTH, LINE, SOFT, PdfDocument, plain
    from .pdf import text as _t

    cfg = SiteConfig.get()

    if root:
        tree = build_tree(Article.objects.filter(pk__in={root.pk, *descendants_ids(root)}))
        title = root.title
    else:
        tree = build_tree()
        title = gettext("Base di conoscenza")
    items = list(flatten(tree))
    full = {a.pk: a for a in Article.objects.filter(pk__in=[a.pk for a in items]).select_related("updated_by")}

    def safe(s):
        return _t(s).replace("<br/>", " ")

    class Doc(SimpleDocTemplate):
        """Aggiunge segnalibri e voci d'indice per i titoli delle voci."""
        def afterFlowable(self, f):
            if isinstance(f, Paragraph) and getattr(f, "_toc_level", None) is not None:
                key = f"a{id(f)}"
                self.canv.bookmarkPage(key)
                self.canv.addOutlineEntry(f.getPlainText()[:80], key, level=min(f._toc_level, 3), closed=f._toc_level > 0)
                self.notify("TOCEntry", (f._toc_level, f.getPlainText(), self.page, key))

    doc = PdfDocument(f"{cfg.site_name} · {title[:70]}", doc_class=Doc, title=title, author=display_name(user),
                      creator=cfg.site_name)
    regular, bold = doc.regular, doc.bold
    body = doc.style("b", 9.6, 13.2, spaceAfter=5)
    hs = [doc.style(f"h{i}", s, s * 1.25, bold=True, textColor=ACCENT if i < 2 else colors.black,
                    spaceBefore=10 if i else 0, spaceAfter=5) for i, s in enumerate([16, 13.5, 12, 11, 10.5])]
    small = doc.small
    code = ParagraphStyle("c", fontName="Courier", fontSize=8, leading=10, backColor=SOFT,
                          borderPadding=5, spaceBefore=3, spaceAfter=7)
    story = doc.story
    doc.header(cfg.org_name or cfg.site_name, title,
               gettext("Esportata il {localtime:%d/%m/%Y %H:%M} da {display_name} · {items} voci").format(localtime=timezone.localtime(), display_name=display_name(user), items=len(items)),
               title_style=doc.style("t", 22, 27, bold=True), gap=4, after=14)
    if len(items) > 1:
        toc = TableOfContents()
        toc.levelStyles = [ParagraphStyle(f"toc{i}", fontName=bold if i == 0 else regular, fontSize=10 - i * .5,
                                          leading=14, leftIndent=12 * i) for i in range(4)]
        story += [Paragraph(gettext("Indice"), hs[1]), toc, PageBreak()]

    from reportlab.platypus import Image as RLImage
    frame_w = FRAME_WIDTH
    img_re = __import__("re").compile(r"^/conoscenza/immagini/(\d+)/$")
    imgs = {}

    def image_flowables(inl, indent):
        out = []
        for c in inl.children or []:
            m = img_re.match(c.attrGet("src") or "") if c.type == "image" else None
            if not m:
                continue
            pk = int(m.group(1))
            if pk not in imgs:
                imgs[pk] = ArticleImage.objects.filter(pk=pk).first()
            img = imgs[pk]
            try:
                from reportlab.lib.utils import ImageReader
                with img.file.open("rb") as fh:
                    data = io.BytesIO(fh.read())
                iw, ih = ImageReader(data).getSize()
                data.seek(0)
                w = min(frame_w - indent, iw * .75)
                h = ih * w / iw
                if h > 160 * mm:
                    w, h = w * 160 * mm / h, 160 * mm
                f = RLImage(data, width=w, height=h)
                f.hAlign = "LEFT"
                out += [Spacer(1, 3), f, Spacer(1, 5)]
            except Exception:
                continue
        return out

    def md_flowables(text, base_level):
        out, list_stack = [], []
        toks = tokens(text)
        i = 0
        while i < len(toks):
            t = toks[i]
            if t.type == "heading_open":
                lvl = min(4, base_level + int(t.tag[1]))
                out.append(Paragraph(inline_markup(toks[i + 1], safe), hs[lvl]))
                i += 3
                continue
            if t.type in ("bullet_list_open", "ordered_list_open"):
                list_stack.append([t.type == "ordered_list_open", int(t.attrGet("start") or 1)])
            elif t.type in ("bullet_list_close", "ordered_list_close"):
                list_stack.pop()
            elif t.type == "paragraph_open":
                inl = toks[i + 1]
                txt = inline_markup(inl, safe)
                pics = image_flowables(inl, 14 * len(list_stack))
                if not __import__("re").sub(r"<[^>]+>|\s", "", txt):
                    out += pics
                    i += 3
                    continue
                if list_stack and toks[i - 1].type == "list_item_open":
                    ordered, n = list_stack[-1]
                    bullet = f"{n}." if ordered else "•"
                    if ordered:
                        list_stack[-1][1] += 1
                    out.append(Paragraph(txt, ParagraphStyle("li", parent=body, leftIndent=14 * len(list_stack),
                                                             bulletIndent=14 * len(list_stack) - 10, spaceAfter=2),
                                         bulletText=bullet))
                else:
                    out.append(Paragraph(txt, body if not list_stack else ParagraphStyle(
                        "lip", parent=body, leftIndent=14 * len(list_stack))))
                out += pics
                i += 3
                continue
            elif t.type in ("fence", "code_block"):
                content = t.content.rstrip("\n")
                out.append(Preformatted(plain(content), code))
            elif t.type == "hr":
                out.append(Spacer(1, 6))
            elif t.type == "table_open":
                rows, j = [], i + 1
                while toks[j].type != "table_close":
                    if toks[j].type == "tr_open":
                        rows.append([])
                    elif toks[j].type == "inline":
                        rows[-1].append(Paragraph(inline_markup(toks[j], safe), ParagraphStyle("td", parent=body, fontSize=8.5, leading=11, spaceAfter=0)))
                    j += 1
                if rows:
                    tb = Table(rows, repeatRows=1)
                    tb.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), .4, LINE),
                                            ("BACKGROUND", (0, 0), (-1, 0), SOFT),
                                            ("VALIGN", (0, 0), (-1, -1), "TOP")]))
                    out.append(tb)
                    out.append(Spacer(1, 6))
                i = j
            i += 1
        return out

    for a in items:
        art = full[a.pk]
        lvl = min(a.depth, 3)
        h = Paragraph(safe(art.title), hs[min(lvl, 3) if lvl else 0] if len(items) > 1 else hs[0])
        h._toc_level = lvl
        head = [h]
        meta = [art.get_kind_display()]
        if art.tags:
            meta.append(art.tags)
        meta.append(gettext("aggiornata il {localtime:%d/%m/%Y}").format(localtime=timezone.localtime(art.updated_at))
                    + (gettext(" da {display_name}").format(display_name=display_name(art.updated_by)) if art.updated_by else ""))
        head.append(Paragraph(safe(" · ".join(meta)), small))
        if art.url:
            head.append(Paragraph(f'Collegamento: <link href="{_t(art.url)}" color="#1f5f63"><u>{_t(art.url)}</u></link>', body))
        head.append(Spacer(1, 4))
        story.append(KeepTogether(head))
        story += md_flowables(art.body, lvl + 1)
        story.append(Spacer(1, 10))

    return doc.render(multi_pass=len(items) > 1), title


@login_required
def kb_export(request, pk=None):
    root = get_object_or_404(Article, pk=pk) if pk else None
    pdf, title = build_kb_pdf(root, request.user)
    return pdf_response(pdf, f"{title[:60]}.pdf")


# --- Importazione da documento Google (esportato in .docx) ------------------------
IMPORT_DIR = "import_tmp"


def _import_path(request):
    """Il documento caricato resta in un file temporaneo (può essere grande: nella sessione c'è solo il nome)."""
    from django.conf import settings
    info = request.session.get("kb_docx") or {}
    token = info.get("token", "")
    if not token or not token.isalnum():
        return None, info
    return settings.MEDIA_ROOT / IMPORT_DIR / f"{token}.docx", info


def _count(nodes):
    return sum(1 + _count(n["children"]) for n in nodes)


@login_required
def kb_import(request):
    import secrets

    from django.conf import settings

    from . import kb_docx

    ctx = {"step": "upload"}
    if request.method == "POST" and (request.FILES.get("file") or request.POST.get("replan")):
        if request.FILES.get("file"):
            f = request.FILES["file"]
            if not f.name.lower().endswith(".docx"):
                messages.error(request, gettext("Serve un file .docx (da Google Documenti: File → Scarica → Microsoft Word)."))
                return redirect("kb_import")
            folder = settings.MEDIA_ROOT / IMPORT_DIR
            folder.mkdir(parents=True, exist_ok=True)
            import time
            for stale in folder.glob("*.docx"):  # importazioni lasciate a metà
                if stale.stat().st_mtime < time.time() - 86400:
                    stale.unlink(missing_ok=True)
            old, _ = _import_path(request)
            if old and old.exists():
                old.unlink()
            token = secrets.token_hex(16)
            with open(folder / f"{token}.docx", "wb") as out:
                for chunk in f.chunks():
                    out.write(chunk)
            request.session["kb_docx"] = {"name": f.name, "token": token}
        path, stored = _import_path(request)
        if not path or not path.exists():
            return redirect("kb_import")
        split = request.POST.get("split")
        try:
            plan = kb_docx.build_plan(path.read_bytes(), int(split) if split else None)
        except Exception as e:
            messages.error(request, gettext("Non riesco a leggere il documento: {e}").format(e=e))
            return redirect("kb_import")
        links_items = request.POST.get("links_items", "1" if not request.POST.get("replan") else "") == "1"
        nodes = kb_docx.materialize(plan, links_items)
        index = plan["index"]
        matched = [n for n in kb_docx.walk(kb_docx.Node("", children=plan["nodes"])) if n.match and n.match != "fuori indice"]
        ctx = {"step": "preview", "plan": nodes, "levels": plan["levels"], "split": plan["split"], "links_items": links_items,
               "filename": stored["name"], "n": _count(nodes), "doc_title": plan["title"] or stored["name"].rsplit(".", 1)[0],
               "index_entries": len(index["entries"]) if index else 0, "matched": len(matched),
               "warnings": plan["warnings"], "n_images": plan["n_images"],
               "parents": [(a.pk, "  " * a.depth + a.title) for a in flatten(build_tree())]}
    elif request.method == "POST" and request.POST.get("confirm"):
        path, stored = _import_path(request)
        request.session.pop("kb_docx", None)
        if not path or not path.exists():
            return redirect("kb_import")
        data = path.read_bytes()
        path.unlink()
        plan = kb_docx.build_plan(data, int(request.POST.get("split") or 0) or None)
        links_items = request.POST.get("links_items") == "1"
        parent = Article.objects.filter(pk=request.POST.get("parent") or 0).first()
        created = {}  # nodo -> voce

        with transaction.atomic():
            container = Article.objects.create(
                title=request.POST.get("container_title") or plan["title"] or stored["name"].rsplit(".", 1)[0],
                kind=Article.Kind.SECTION, parent=parent, created_by=request.user, updated_by=request.user)
            audit.log(container, request.user, "import", gettext("Importato il documento «{stored}»").format(stored=stored['name']))

            # 1) le voci, per avere gli indirizzi a cui puntano i collegamenti interni
            def create(nodes, parent_obj):
                for i, n in enumerate(nodes):
                    a = Article.objects.create(title=n["title"][:250], kind=n["kind"], url=n.get("url", "")[:1000],
                                               parent=parent_obj, order=i, created_by=request.user, updated_by=request.user)
                    n["article"] = a
                    if n["node"] is not None:
                        created[id(n["node"])] = a
                    create(n["children"], a)

            tree = kb_docx.materialize(plan, links_items)
            create(tree, container)

            # 2) le immagini, salvate una volta e collegate alla voce che le usa
            saved = {}

            def image_url(rid, owner):
                if rid not in plan["images"]:
                    return None
                if rid not in saved:
                    from django.core.files.base import ContentFile
                    blob, ctype, name = plan["images"][rid]
                    img = ArticleImage(article=owner, content_type=ctype[:60])
                    img.file.save(name, ContentFile(blob), save=True)
                    saved[rid] = img
                return saved[rid].get_absolute_url()

            # 3) i testi, con immagini e collegamenti tra le voci
            def ref_url(node):
                a = created.get(id(node))
                return a.get_absolute_url() if a else None

            def fill(nodes):
                for n in nodes:
                    a = n["article"]
                    if n["node"] is not None:
                        body = kb_docx.materialize({**plan, "nodes": [n["node"]], "all_nodes": plan["nodes"]}, links_items,
                                                   image_url=lambda rid, a=a: image_url(rid, a), ref_url=ref_url)[0]["body"]
                        if body:
                            a.body = body
                            a.save(update_fields=["body"])
                    fill(n["children"])

            fill(tree)
        n = Article.objects.filter(pk__in=descendants_ids(container)).count()
        messages.success(request, gettext("Importate {n} voci in «{title}»").format(n=n, title=container.title)
                         + (gettext(", con {saved} immagini.").format(saved=len(saved)) if saved else "."))
        for w in plan["warnings"]:
            messages.warning(request, w)
        return redirect(container)
    return render(request, "core/kb_import.html", ctx)


@login_required
def kb_image(request, pk):
    from django.http import FileResponse, Http404
    img = get_object_or_404(ArticleImage, pk=pk)
    try:
        resp = FileResponse(img.file.open("rb"), content_type=img.content_type)
    except FileNotFoundError:
        raise Http404
    resp["Cache-Control"] = "private, max-age=86400"
    return resp


@login_required
@require_POST
def kb_preview(request):
    return HttpResponse(to_html(request.POST.get("text", "")))
