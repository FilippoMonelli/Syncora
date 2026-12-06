from .models import SiteConfig


def site(request):
    cfg = SiteConfig.get()
    alert = maint = 0
    if getattr(request, "user", None) is not None and request.user.is_authenticated:
        from .models import Contract
        alert = sum(1 for c in Contract.objects.filter(status=Contract.Status.ACTIVE).only("end_date", "notice_days", "status")
                    if c.state in ("expired", "expiring"))
        from .models import MaintenancePlan
        from django.utils import timezone
        maint = MaintenancePlan.objects.filter(active=True, next_due__lt=timezone.localdate()).count()
    from .roles import perms, role
    user = getattr(request, "user", None)
    theme = "auto"
    if user is not None and user.is_authenticated:
        theme = getattr(getattr(user, "profile", None), "theme", None) or "auto"
    return {"USER_THEME": theme, "P": perms(user) if user else set(), "ROLE": role(user) if user else None, "SITE_NAME": cfg.site_name, "LDAP_ENABLED": cfg.ldap_enabled, "SITE_CONFIG": cfg, "nav_contracts_alert": alert, "nav_maint_alert": maint}
