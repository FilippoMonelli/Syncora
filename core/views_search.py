"""Ricerca globale: una sola casella per progetti, attività, diario, commenti, contratti, fornitori, procedure, modifiche, riunioni."""
import re

from django.contrib.auth.decorators import login_required
from django.db.models import Q
from django.shortcuts import render
from django.utils.html import escape
from django.utils.safestring import mark_safe
from django.utils.translation import gettext

from .models import (
    Article, Asset, ChangeRecord, Comment, Contract, LogEntry, Meeting, MeetingItem, Project, Supplier, Task,
)
from .roles import can

LIMIT = 25


def snippet(text, terms, width=160):
    """Estratto del testo attorno alla prima parola trovata, con le parole evidenziate."""
    text = re.sub(r"\s+", " ", text or "").strip()
    if not text:
        return ""
    low = text.lower()
    pos = min([low.find(t) for t in terms if low.find(t) >= 0] or [0])
    start = max(0, pos - width // 3)
    part = text[start:start + width]
    out = escape(("…" if start else "") + part + ("…" if start + width < len(text) else ""))
    for t in sorted(terms, key=len, reverse=True):
        out = re.sub(f"({re.escape(escape(t))})", r"<mark>\1</mark>", out, flags=re.I)
    return mark_safe(out)


def _all_terms(fields, terms):
    """Ogni parola deve comparire in almeno uno dei campi."""
    q = Q()
    for t in terms:
        sub = Q()
        for f in fields:
            sub |= Q(**{f"{f}__icontains": t})
        q &= sub
    return q


@login_required
def search(request):
    raw = request.GET.get("q", "").strip()
    terms = [t.lower() for t in raw.split() if len(t) >= 2][:6]
    groups = []
    if terms:
        u = request.user

        def add(label, icon, items):
            if items:
                groups.append({"label": label, "icon": icon, "items": items})

        if can(u, "technical"):
            add(gettext("Progetti"), "▣", [{
                "title": p.title, "url": p.get_absolute_url(), "meta": " · ".join(x for x in [p.code, p.area, p.get_status_display()] if x),
                "snip": snippet(p.description, terms)} for p in Project.objects.filter(
                    _all_terms(["title", "code", "description", "area"], terms)).order_by("-updated_at")[:LIMIT]])
            add(gettext("Attività"), "☐", [{
                "title": t.title, "url": t.get_absolute_url(), "meta": f"{t.project.title} · {t.get_status_display()}",
                "snip": snippet(t.description, terms)} for t in Task.objects.filter(
                    _all_terms(["title", "description"], terms)).select_related("project").order_by("-updated_at")[:LIMIT]])
            add(gettext("Diario di bordo"), "✍", [{
                "title": e.project.title, "url": e.project.get_absolute_url() + "#diario",
                "meta": f"{e.get_kind_display()} · {e.created_at:%d/%m/%Y}", "snip": snippet(e.text, terms)}
                for e in LogEntry.objects.exclude(kind=LogEntry.Kind.SYSTEM).filter(_all_terms(["text"], terms))
                .select_related("project").order_by("-created_at")[:LIMIT]])
            add(gettext("Commenti"), "💬", [{
                "title": c.task.title, "url": c.task.get_absolute_url() + "#commenti",
                "meta": f"{c.task.project.title} · {c.created_at:%d/%m/%Y}", "snip": snippet(c.text, terms)}
                for c in Comment.objects.filter(_all_terms(["text"], terms)).select_related("task__project")
                .order_by("-created_at")[:LIMIT]])
        if can(u, "kb"):
            add(gettext("Base di conoscenza"), "☰", [{
                "title": a.title, "url": a.get_absolute_url(), "meta": a.get_kind_display() + (f" · {a.tags}" if a.tags else ""),
                "snip": snippet(a.body or a.url, terms), "ext": a.url} for a in Article.objects.filter(
                    _all_terms(["title", "body", "tags", "url"], terms)).order_by("-updated_at")[:LIMIT]])
        if can(u, "changes"):
            add(gettext("Registro modifiche"), "✎", [{
                "title": f"{c.system}: {c.title}", "url": c.get_absolute_url(),
                "meta": f"{c.performed_at:%d/%m/%Y} · {c.get_outcome_display()}",
                "snip": snippet(" ".join([c.description, c.reason, c.rollback]), terms)}
                for c in ChangeRecord.objects.filter(_all_terms(["system", "title", "description", "reason", "rollback"], terms))[:LIMIT]])
        if can(u, "changes"):
            from .models import MaintenancePlan
            add(gettext("Manutenzioni"), "🔧", [{
                "title": m.name, "url": m.get_absolute_url(), "meta": gettext("{every} · prossima {next_due:%d/%m/%Y}").format(every=m.get_recurrence_display(), next_due=m.next_due),
                "snip": snippet(m.checklist, terms)} for m in MaintenancePlan.objects.filter(
                    _all_terms(["name", "system", "checklist"], terms))[:LIMIT]])
        if can(u, "meetings"):
            ids = set(MeetingItem.objects.filter(_all_terms(["title", "notes", "context"], terms)).values_list("meeting_id", flat=True))
            ms = Meeting.objects.filter(Q(pk__in=ids) | _all_terms(["title", "notes", "location"], terms)).order_by("-starts_at")[:LIMIT]
            add(gettext("Riunioni"), "👥", [{
                "title": str(m), "url": m.get_absolute_url(), "meta": m.get_status_display(),
                "snip": snippet(m.notes + " " + " ".join(i.notes for i in m.items.all()), terms)} for m in ms])
        if can(u, "contracts.view"):
            add(gettext("Licenze e contratti"), "⌛", [{
                "title": c.name, "url": c.get_absolute_url(),
                "meta": (gettext("{kind} · scadenza {end_date:%d/%m/%Y} · {state}").format(kind=c.get_kind_display(), end_date=c.end_date, state=c.state_label)
                         if c.end_date else f"{c.get_kind_display()} · {c.state_label}"),
                "snip": snippet(c.notes or c.reference, terms)} for c in Contract.objects.filter(
                    _all_terms(["name", "vendor", "reference", "notes", "area", "supplier__name"], terms))
                .select_related("supplier").order_by("end_date")[:LIMIT]])
        if can(u, "assets.view"):
            add(gettext("Inventario"), "▭", [{
                "title": a.name, "url": a.get_absolute_url(),
                "meta": " · ".join(str(x) for x in [a.get_kind_display(), a.location, a.ip_address] if x),
                "snip": snippet(a.notes or " ".join(x for x in [a.manufacturer, a.model, a.serial] if x), terms)}
                for a in Asset.objects.filter(_all_terms(["name", "hostname", "ip_address", "serial", "asset_tag", "model",
                                                          "manufacturer", "location", "mac_address", "notes"], terms))[:LIMIT]])
        if can(u, "suppliers.view"):
            add(gettext("Fornitori"), "▤", [{
                "title": s.name, "url": s.get_absolute_url(), "meta": " · ".join(x for x in [s.category, s.support_phone or s.phone] if x),
                "snip": snippet(s.notes, terms)} for s in Supplier.objects.filter(
                    _all_terms(["name", "category", "notes", "customer_code", "contacts__name", "contacts__email"], terms)
                ).distinct()[:LIMIT]])
    total = sum(len(g["items"]) for g in groups)
    return render(request, "core/search.html", {"q": raw, "groups": groups, "total": total, "terms": terms})
