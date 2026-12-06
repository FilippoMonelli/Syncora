"""
Ruoli e permessi.

- Responsabile: vede e modifica tutto (ore di tutti, report, carico di lavoro).
- Tecnico: parte tecnica (progetti, attività, calendario, base di conoscenza, modifiche, riunioni);
  vede tutti i progetti ma modifica solo quelli in cui è coinvolto (e quelli ancora senza responsabile);
  fornitori e contratti in sola lettura; inventario degli apparati.
- Amministrativo: solo la parte amministrativa (licenze e contratti, fornitori, report) e l'inventario in lettura.
- Il super amministratore (impostazioni, LDAP, posta) ha in più tutti i permessi del Responsabile.
"""
from functools import wraps

from django.contrib.auth.decorators import login_required, user_passes_test
from django.db.models import Q
from django.shortcuts import render
from django.utils.translation import gettext

MANAGER, TECHNICIAN, ADMIN_STAFF = "manager", "technician", "admin_staff"

PERMS = {
    MANAGER: {"technical", "projects.edit_all", "contracts.view", "contracts.edit", "suppliers.view", "suppliers.edit",
              "report", "hours.all", "workload", "meetings", "kb", "changes", "stats", "assets.view", "assets.edit", "licenses.keys", "licenses.assign"},
    TECHNICIAN: {"technical", "contracts.view", "suppliers.view", "workload", "meetings", "kb", "changes",
                 "assets.view", "assets.edit", "licenses.assign"},
    ADMIN_STAFF: {"contracts.view", "contracts.edit", "suppliers.view", "suppliers.edit", "report", "assets.view",
                  "licenses.assign"},
}

# pagine → permesso richiesto (nome della url)
URL_PERMS = {
    "technical": [
        "dashboard", "project_list", "project_create", "project_detail", "project_edit", "project_delete", "project_bulk_delete",
        "project_set_status", "project_timeline", "project_export", "task_add", "log_add", "attachment_add",
        "attachment_download", "attachment_delete", "my_tasks", "task_detail", "task_edit", "task_toggle", "task_delete",
        "comment_add", "comment_delete", "time_add", "time_delete", "hours", "log_delete", "import_projects", "import_crono",
        "template_list", "template_create", "template_edit", "template_use", "template_delete", "template_from_project",
        "calendar_move",
    ],
    "kb": ["kb_index", "article_create", "kb_import", "kb_preview", "kb_export_all", "article_detail", "article_edit",
           "article_history", "article_restore", "article_delete", "kb_export", "kb_image", "kb_bulk_delete"],
    "changes": ["change_list", "change_create", "change_detail", "change_edit",
                "maintenance_list", "maintenance_create", "maintenance_detail", "maintenance_edit", "maintenance_skip"],
    "meetings": ["meeting_list", "meeting_create", "meeting_detail", "meeting_action", "meeting_close", "meeting_reopen",
                 "meeting_delete", "meeting_pdf"],
    "workload": ["workload"],
    "report": ["monthly_report"],
    "stats": ["stats"],
    "contracts.view": ["contract_list", "contract_detail", "contract_document"],
    "contracts.edit": ["contract_create", "contract_edit", "contract_import", "contract_renew", "contract_dismiss",
                       "contract_project", "contract_check"],
    "suppliers.view": ["supplier_list", "supplier_detail"],
    "suppliers.edit": ["supplier_create", "supplier_edit", "supplier_link_vendors"],
    "assets.view": ["asset_list", "asset_detail", "asset_export"],
    "assets.edit": ["asset_create", "asset_edit"],
    # product key: solo responsabili e super admin le vedono, aggiungono ed eliminano
    "licenses.keys": ["license_key_add", "license_key_reveal", "license_key_delete"],
    "licenses.assign": ["license_assign", "license_unassign"],
}
URL_TO_PERM = {name: perm for perm, names in URL_PERMS.items() for name in names}


def role(user, office=None):
    """Ruolo nell'ufficio indicato o in quello corrente."""
    if not user or not user.is_authenticated:
        return None
    if user.is_superuser:
        return MANAGER
    from .offices import default_office, get_current_office, user_role_in
    office = office or getattr(user, "_office", None) or get_current_office() or default_office()
    cache = user.__dict__.setdefault("_role_cache", {})
    if office.pk not in cache:
        cache[office.pk] = user_role_in(user, office)
    return cache[office.pk]


def perms(user):
    r = role(user)
    return PERMS.get(r, set()) if r else set()


def can(user, perm):
    return perm in perms(user)


def home_url_name(user):
    return "dashboard" if can(user, "technical") else "contract_list"


def involved_q(user):
    """Progetti in cui l'utente è coinvolto."""
    return Q(owner=user) | Q(members=user) | Q(tasks__assignee=user)


def can_edit_project(user, project):
    if can(user, "projects.edit_all"):
        return True
    if not can(user, "technical"):
        return False
    # un progetto ancora senza responsabile lo può prendere in mano qualsiasi tecnico
    if project.owner_id is None or project.owner_id == user.pk or project.created_by_id == user.pk:
        return True
    return project.members.filter(pk=user.pk).exists() or project.tasks.filter(assignee=user).exists()


def can_edit_task(user, task):
    return task.assignee_id == user.pk or can_edit_project(user, task.project)


class RoleMiddleware:
    """Blocca le pagine non previste dal ruolo dell'utente."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        if not request.user.is_authenticated or request.resolver_match is None:
            return None
        perm = URL_TO_PERM.get(request.resolver_match.url_name)
        if perm and not can(request.user, perm):
            if request.resolver_match.url_name == "dashboard":
                from django.shortcuts import redirect
                return redirect(home_url_name(request.user))
            return render(request, "core/forbidden.html", status=403)
        return None


def superuser_required(view):
    """Pagina riservata ai super amministratori (impostazioni, utenti, backup, uffici)."""
    @login_required
    @user_passes_test(lambda u: u.is_active and u.is_superuser)
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        return view(request, *args, **kwargs)
    return wrapper


def forbid(request, text=gettext("Non hai i permessi per modificare questo elemento.")):
    return render(request, "core/forbidden.html", {"text": text}, status=403)
