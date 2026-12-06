"""
Grafici SVG generati sul server (nessuna libreria esterna: funzionano offline in intranet).
Colori dai token CSS (--chart-1, --chart-2, --accent), testo nei colori del testo, griglia leggera.
Ogni barra ha un tooltip (<title>) e ogni grafico ha la sua tabella dati.
"""
from django.utils.html import escape
from django.utils.safestring import mark_safe
from django.utils.translation import gettext


def _fmt(v):
    if isinstance(v, float) and not v.is_integer():
        return f"{v:.1f}".replace(".", ",")
    return f"{int(v)}"


def _nice_max(v):
    """Massimo dell'asse "tondo", divisibile in 4 tacche."""
    import math
    if v <= 0:
        return 4
    mag = 10 ** math.floor(math.log10(v / 4)) if v >= 4 else 1
    for m in (1, 2, 2.5, 5, 10):
        step = m * mag
        if step * 4 >= v and (step >= 1 or v < 4):
            return step * 4 if step * 4 == int(step * 4) else round(step * 4, 1)
    return v


def columns(labels, series, height=200, unit=""):
    """Barre verticali (una o più serie affiancate). series = [{"name", "values", "var"}]."""
    n = len(labels)
    if not n:
        return mark_safe(gettext('<div class="chart-empty">Nessun dato nel periodo.</div>'))
    k = len(series)
    vmax = _nice_max(max([max(s["values"] or [0]) for s in series] + [0]))
    W, H, left, bottom, top = 640, height, 34, 26, 12
    plot_w, plot_h = W - left - 6, H - bottom - top
    slot = plot_w / n
    gap = 2
    bar_w = max(3.0, min(26.0, (slot * 0.7 - gap * (k - 1)) / k))
    out = [f'<svg class="chart" viewBox="0 0 {W} {H}" role="img" preserveAspectRatio="xMidYMid meet">']
    for i in range(5):  # griglia e asse
        y = top + plot_h - plot_h * i / 4
        out.append(f'<line x1="{left}" x2="{W - 6}" y1="{y:.1f}" y2="{y:.1f}" class="grid"/>')
        out.append(f'<text x="{left - 6}" y="{y + 3:.1f}" class="tick" text-anchor="end">{_fmt(vmax * i / 4)}</text>')
    every = max(1, round(n / 12))
    for i, lab in enumerate(labels):
        cx = left + slot * i + slot / 2
        if i % every == 0:
            out.append(f'<text x="{cx:.1f}" y="{H - 8}" class="tick" text-anchor="middle">{escape(lab)}</text>')
        group_w = bar_w * k + gap * (k - 1)
        for j, s in enumerate(series):
            v = s["values"][i]
            h = plot_h * v / vmax if vmax else 0
            x = cx - group_w / 2 + j * (bar_w + gap)
            y = top + plot_h - h
            r = min(4, bar_w / 2, h)
            tip = f'{escape(lab)} · {escape(s["name"])}: {_fmt(v)}{unit}'
            # barra con angoli arrotondati solo in alto, ancorata alla base
            if h > 0:
                path = (f"M{x:.1f},{top + plot_h:.1f} V{y + r:.1f} Q{x:.1f},{y:.1f} {x + r:.1f},{y:.1f} "
                        f"H{x + bar_w - r:.1f} Q{x + bar_w:.1f},{y:.1f} {x + bar_w:.1f},{y + r:.1f} V{top + plot_h:.1f} Z")
                out.append(f'<path d="{path}" style="fill:var({s["var"]})" class="bar"><title>{tip}</title></path>')
            # area di hover più grande della barra
            out.append(f'<rect x="{x - 1:.1f}" y="{top}" width="{bar_w + 2:.1f}" height="{plot_h}" class="hit"><title>{tip}</title></rect>')
    out.append(f'<line x1="{left}" x2="{W - 6}" y1="{top + plot_h}" y2="{top + plot_h}" class="axis"/>')
    out.append("</svg>")
    return mark_safe("".join(out))


def bars(items, unit="", var="--accent", limit=12):
    """Barre orizzontali con etichetta e valore: items = [(etichetta, valore)]."""
    items = [(l, v) for l, v in items if v][:limit]
    if not items:
        return mark_safe(gettext('<div class="chart-empty">Nessun dato nel periodo.</div>'))
    vmax = max(v for _, v in items) or 1
    rows = []
    for label, v in items:
        pct = 100 * v / vmax
        rows.append(f'<div class="hb-row" title="{escape(label)}: {_fmt(v)}{unit}"><span class="hb-label">{escape(label)}</span>'
                    f'<span class="hb-track"><span class="hb-bar" style="width:{pct:.1f}%;background:var({var})"></span></span>'
                    f'<span class="hb-val">{_fmt(v)}{unit}</span></div>')
    return mark_safe('<div class="hbars">' + "".join(rows) + "</div>")
