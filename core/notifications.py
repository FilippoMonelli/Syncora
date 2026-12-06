"""Invio delle notifiche via mail (SMTP generico)."""
import logging
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.mail import EmailMultiAlternatives
from django.db.models import Q
from django.template.loader import render_to_string
from django.utils import timezone
from django.utils.translation import gettext

from .lang import language_of
from .models import Asset, Contract, MaintenancePlan, NotificationLog, Profile, Project, SiteConfig, Task

log = logging.getLogger(__name__)


def _wants_mail(user, digest=False):
    if not user or not user.is_active or not user.email:
        return False
    profile, _ = Profile.objects.get_or_create(user=user)
    return profile.notify_email and (profile.daily_digest if digest else True)


def _send(user, subject, template, context):
    cfg = SiteConfig.get()
    context = {**context, "user": user, "site_url": cfg.public_url, "site_name": cfg.site_name}
    with language_of(user):  # la mail parte nella lingua di chi la riceve
        html = render_to_string(f"core/email/{template}.html", context)
        text = render_to_string(f"core/email/{template}.txt", context)
        subject = str(subject)
    msg = EmailMultiAlternatives(
        subject=f"[{cfg.site_name}] {subject}",
        body=text,
        from_email=cfg.email_from or settings.DEFAULT_FROM_EMAIL,
        to=[user.email],
    )
    msg.attach_alternative(html, "text/html")
    try:
        msg.send()
        return True
    except Exception:  # il server di posta non deve mai bloccare l'app
        log.exception("Invio mail fallito a %s (%s)", user.email, subject)
        return False


def notify_task_assigned(task, by_user=None):
    user = task.assignee
    if not user or user == by_user or not _wants_mail(user):
        return False
    with language_of(user):
        subject = gettext("Nuova attività: {title}").format(title=task.title)
    return _send(
        user,
        subject,
        "task_assigned",
        {"task": task, "project": task.project, "by_user": by_user},
    )


def notify_project_owner(project, by_user=None):
    user = project.owner
    if not user or user == by_user or not _wants_mail(user):
        return False
    with language_of(user):
        subject = gettext("Sei responsabile del progetto: {title}").format(title=project.title)
    return _send(
        user,
        subject,
        "project_assigned",
        {"project": project, "by_user": by_user},
    )


def notify_generic(user, subject, text, url, by_user=None):
    if not user or user == by_user or not _wants_mail(user):
        return False
    return _send(user, subject, "generic", {"subject": subject, "text": text, "url": url})


def build_digest(user, today=None):
    """Raccoglie cosa scade o è in ritardo per un utente."""
    today = today or timezone.localdate()
    horizon = today + timedelta(days=SiteConfig.get().reminder_days)

    open_tasks = (
        Task.objects.filter(assignee=user, due_date__isnull=False, project__status__in=Project.OPEN_STATUSES)
        .exclude(status=Task.Status.DONE)
        .select_related("project")
    )
    overdue_tasks = list(open_tasks.filter(due_date__lt=today).order_by("due_date"))
    upcoming_tasks = list(open_tasks.filter(due_date__gte=today, due_date__lte=horizon).order_by("due_date"))

    projects = Project.objects.filter(owner=user, status__in=Project.OPEN_STATUSES, due_date__isnull=False)
    overdue_projects = list(projects.filter(due_date__lt=today).order_by("due_date"))
    upcoming_projects = list(projects.filter(due_date__gte=today, due_date__lte=horizon).order_by("due_date"))
    starting_projects = list(Project.objects.filter(
        owner=user, status=Project.Status.PLANNED, start_date=today).order_by("title"))

    contracts = Contract.objects.filter(status=Contract.Status.ACTIVE)
    contracts = contracts.filter(owner=user) if not user.is_superuser else contracts.filter(Q(owner=user) | Q(owner__isnull=True))
    contracts = [c for c in contracts.order_by("end_date") if c.state in ("expired", "expiring")]
    maint = [m for m in MaintenancePlan.objects.filter(owner=user, active=True).order_by("next_due") if m.state in ("late", "soon")]
    # garanzie: avvisa finché mancano meno di 60 giorni e per i 30 giorni dopo la scadenza, poi smette
    assets = Asset.objects.exclude(status=Asset.Status.RETIRED).filter(
        warranty_end__gte=today - timedelta(days=30), warranty_end__lte=today + timedelta(days=Asset.WARRANTY_NOTICE_DAYS))
    assets = assets.filter(owner=user) if not user.is_superuser else assets.filter(Q(owner=user) | Q(owner__isnull=True))
    warranties = list(assets.order_by("warranty_end"))
    return {
        "today": today,
        "contracts": contracts,
        "maintenances": maint,
        "warranties": warranties,
        "overdue_tasks": overdue_tasks,
        "upcoming_tasks": upcoming_tasks,
        "overdue_projects": overdue_projects,
        "upcoming_projects": upcoming_projects,
        "starting_projects": starting_projects,
        "empty": not (overdue_tasks or upcoming_tasks or overdue_projects or upcoming_projects or starting_projects
                      or contracts or maint or warranties),
    }


def send_daily_digests(today=None, force=False):
    """Manda a ogni utente il riepilogo del giorno, una volta sola al giorno."""
    today = today or timezone.localdate()
    key = f"digest-{today.isoformat()}"
    sent = 0
    User = get_user_model()
    users = User.objects.filter(is_active=True).exclude(email="").filter(
        Q(tasks__isnull=False) | Q(owned_projects__isnull=False) | Q(contracts__isnull=False) | Q(assets__isnull=False)
        | Q(is_superuser=True)
    ).distinct()
    for user in users:
        if not _wants_mail(user, digest=True):
            continue
        if not force and NotificationLog.already_sent(user, key):
            continue
        digest = build_digest(user, today)
        if digest["empty"]:
            continue
        n_late = len(digest["overdue_tasks"]) + len(digest["overdue_projects"]) + sum(
            1 for c in digest["contracts"] if c.state == "expired")
        with language_of(user):
            subject = (gettext("Scadenze: {n} in ritardo").format(n=n_late) if n_late
                       else gettext("Scadenze dei prossimi giorni"))
        if _send(user, subject, "digest", digest):
            NotificationLog.objects.get_or_create(user=user, key=key)
            sent += 1
    NotificationLog.cleanup()
    return sent
