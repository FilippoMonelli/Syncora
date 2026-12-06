"""Markdown sicuro per la base di conoscenza: in HTML per le pagine e in reportlab per i PDF."""
from xml.sax.saxutils import escape

from django.utils.safestring import mark_safe
from markdown_it import MarkdownIt

_md = MarkdownIt("commonmark", {"html": False, "linkify": False, "breaks": True}).enable(["table", "strikethrough"])

# link verso pagine esterne: si aprono in una nuova scheda
_default_link_open = _md.renderer.rules.get("link_open")


def _link_open(tokens, idx, options, env):
    href = tokens[idx].attrGet("href") or ""
    if href.startswith(("http://", "https://")):
        tokens[idx].attrSet("target", "_blank")
        tokens[idx].attrSet("rel", "noopener")
    return _md.renderer.renderToken(tokens, idx, options, env)


_md.renderer.rules["link_open"] = _link_open


def to_html(text):
    """HTML del testo Markdown. L'HTML scritto a mano non viene interpretato (niente script)."""
    html = _md.render(text or "")
    # liste di controllo: - [ ] / - [x]
    html = html.replace("<li>[ ] ", '<li class="chk"><span class="box"></span> ').replace(
        "<li>[x] ", '<li class="chk done"><span class="box">✓</span> ')
    return mark_safe(html)


def tokens(text):
    return _md.parse(text or "")


def inline_markup(tok, safe):
    """Converte i token inline in markup reportlab (b, i, font, link)."""
    out = []
    for c in tok.children or []:
        t = c.type
        if t == "text":
            out.append(safe(c.content))
        elif t == "softbreak" or t == "hardbreak":
            out.append("<br/>")
        elif t == "strong_open":
            out.append("<b>")
        elif t == "strong_close":
            out.append("</b>")
        elif t == "em_open":
            out.append("<i>")
        elif t == "em_close":
            out.append("</i>")
        elif t == "s_open":
            out.append("<strike>")
        elif t == "s_close":
            out.append("</strike>")
        elif t == "code_inline":
            out.append(f'<font face="Courier">{safe(c.content)}</font>')
        elif t == "link_open":
            href = c.attrGet("href") or ""
            out.append(f'<link href="{escape(href, {chr(34): "&quot;"})}" color="#1f5f63"><u>')
        elif t == "link_close":
            out.append("</u></link>")
        elif t == "image":
            src = c.attrGet("src") or ""
            if not src.startswith("/conoscenza/immagini/"):  # le immagini interne sono aggiunte a parte nel PDF
                out.append(safe(f"[immagine: {c.content or src}]"))
    text = "".join(out)
    return text.replace("[ ] ", "☐ ").replace("[x] ", "☑ ") if text.startswith(("[ ] ", "[x] ")) else text
