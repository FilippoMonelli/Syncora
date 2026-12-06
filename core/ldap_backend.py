"""
Autenticazione LDAP / Active Directory configurata dalle Impostazioni (non dal .env).
Se LDAP è disattivato, questo backend non fa nulla e restano gli utenti locali.
"""
import logging

from django.contrib.auth.backends import ModelBackend
from django.utils.translation import gettext

log = logging.getLogger(__name__)


def ldap_available():
    try:
        import ldap  # noqa: F401
        import django_auth_ldap  # noqa: F401
        return True
    except ImportError:
        return False


def _connection_options(cfg):
    import ldap
    opts = {ldap.OPT_REFERRALS: 0, ldap.OPT_NETWORK_TIMEOUT: 8, ldap.OPT_TIMEOUT: 15}
    if cfg.ldap_ignore_cert:
        opts[ldap.OPT_X_TLS_REQUIRE_CERT] = ldap.OPT_X_TLS_NEVER
        opts[ldap.OPT_X_TLS_NEWCTX] = 0  # deve restare l'ultima opzione TLS
    return opts


def build_settings(cfg):
    import ldap
    from django_auth_ldap.config import (
        ActiveDirectoryGroupType, GroupOfNamesType, LDAPSearch, LDAPSettings,
    )

    values = {
        "SERVER_URI": cfg.ldap_server_uri,
        "BIND_DN": cfg.ldap_bind_dn,
        "BIND_PASSWORD": cfg.ldap_bind_password,
        "START_TLS": cfg.ldap_start_tls,
        "CONNECTION_OPTIONS": _connection_options(cfg),
        "USER_SEARCH": LDAPSearch(cfg.ldap_user_base_dn, ldap.SCOPE_SUBTREE, cfg.ldap_user_filter),
        "USER_ATTR_MAP": {
            "first_name": cfg.ldap_attr_first_name,
            "last_name": cfg.ldap_attr_last_name,
            "email": cfg.ldap_attr_email,
        },
        "ALWAYS_UPDATE_USER": True,
        "CACHE_TIMEOUT": 0,
    }
    if cfg.ldap_group_base_dn:
        is_ad = cfg.ldap_group_type == "ad"
        values["GROUP_SEARCH"] = LDAPSearch(
            cfg.ldap_group_base_dn, ldap.SCOPE_SUBTREE,
            "(objectClass=group)" if is_ad else "(objectClass=groupOfNames)",
        )
        values["GROUP_TYPE"] = ActiveDirectoryGroupType() if is_ad else GroupOfNamesType()
        values["MIRROR_GROUPS"] = True
        if cfg.ldap_require_group:
            values["REQUIRE_GROUP"] = cfg.ldap_require_group
        if cfg.ldap_admin_group:
            values["USER_FLAGS_BY_GROUP"] = {"is_staff": cfg.ldap_admin_group, "is_superuser": cfg.ldap_admin_group}
    # prefisso inesistente: tutti i valori arrivano dai default qui sopra, non dal settings.py
    return LDAPSettings(prefix="BORDO_LDAP_UNUSED_", defaults=values)


class ConfigLDAPBackend(ModelBackend):
    """Delega a django-auth-ldap con le impostazioni lette dal database a ogni login."""

    def authenticate(self, request, username=None, password=None, **kwargs):
        from .models import SiteConfig

        cfg = SiteConfig.get()
        if not cfg.ldap_enabled or not cfg.ldap_server_uri or not username or not password:
            return None
        if not ldap_available():
            log.error("LDAP attivo ma la libreria python-ldap non è installata")
            return None
        from django_auth_ldap.backend import LDAPBackend

        backend = LDAPBackend()
        backend.settings = build_settings(cfg)
        user = backend.authenticate(request, username=username, password=password)
        if user is not None:
            sync_role(user, cfg)
            # la sessione userà questo backend; get_user() è quello standard
            user.backend = f"{self.__module__}.{self.__class__.__name__}"
        return user


def test_connection(cfg, username="", password=""):
    """
    Prova la configurazione passo per passo. Ritorna una lista di (ok, messaggio).
    Se username/password sono indicati, prova anche il login completo di quell'utente.
    """
    steps = []
    if not ldap_available():
        return [(False, gettext("La libreria python-ldap non è installata in questo container."))]
    import ldap
    from ldap.filter import filter_format

    if not cfg.ldap_server_uri:
        return [(False, gettext("Indica l'indirizzo del server."))]
    try:
        conn = ldap.initialize(cfg.ldap_server_uri)
        for k, v in _connection_options(cfg).items():
            conn.set_option(k, v)
        conn.protocol_version = 3
        if cfg.ldap_start_tls:
            conn.start_tls_s()
            steps.append((True, "STARTTLS negoziato"))
        if cfg.ldap_bind_dn:
            conn.simple_bind_s(cfg.ldap_bind_dn, cfg.ldap_bind_password)
            steps.append((True, gettext("Accesso con l'utente di servizio riuscito ({ldap_bind_dn})").format(ldap_bind_dn=cfg.ldap_bind_dn)))
        else:
            conn.simple_bind_s("", "")
            steps.append((True, gettext("Connessione anonima riuscita")))
    except ldap.SERVER_DOWN as e:
        return steps + [(False, gettext("Server non raggiungibile: {err}").format(err=_err(e)))]
    except ldap.INVALID_CREDENTIALS:
        return steps + [(False, gettext("Credenziali dell'utente di servizio non valide"))]
    except ldap.LDAPError as e:
        return steps + [(False, gettext("Errore di connessione: {err}").format(err=_err(e)))]

    try:
        if cfg.ldap_user_base_dn:
            res = conn.search_ext_s(cfg.ldap_user_base_dn, ldap.SCOPE_BASE, "(objectClass=*)", ["dn"], sizelimit=1)
            steps.append((True, gettext("Base DN utenti trovata: {ldap_user_base_dn}").format(ldap_user_base_dn=cfg.ldap_user_base_dn)))
        else:
            steps.append((False, gettext("Manca la base DN degli utenti")))
        if cfg.ldap_group_base_dn:
            conn.search_ext_s(cfg.ldap_group_base_dn, ldap.SCOPE_BASE, "(objectClass=*)", ["dn"], sizelimit=1)
            steps.append((True, gettext("Base DN gruppi trovata: {ldap_group_base_dn}").format(ldap_group_base_dn=cfg.ldap_group_base_dn)))
    except ldap.NO_SUCH_OBJECT:
        steps.append((False, gettext("Una delle base DN non esiste: controlla OU e DC")))
    except ldap.LDAPError as e:
        steps.append((False, gettext("Errore nella ricerca: {err}").format(err=_err(e))))

    if username and cfg.ldap_user_base_dn:
        try:
            flt = cfg.ldap_user_filter.replace("%(user)s", filter_format("%s", [username]))
            res = [r for r in conn.search_s(cfg.ldap_user_base_dn, ldap.SCOPE_SUBTREE, flt,
                                            [cfg.ldap_attr_first_name, cfg.ldap_attr_last_name, cfg.ldap_attr_email, "memberOf"])
                   if r[0]]
            if not res:
                steps.append((False, gettext("Utente «{username}» non trovato con il filtro {ldap_user_filter}").format(username=username, ldap_user_filter=cfg.ldap_user_filter)))
            else:
                dn, attrs = res[0]
                mail = (attrs.get(cfg.ldap_attr_email) or [b""])[0].decode(errors="replace")
                steps.append((True, gettext("Utente trovato: {dn}").format(dn=dn) + (f" ({mail})" if mail else gettext(" (senza email)"))))
                groups = [g.decode(errors="replace") for g in attrs.get("memberOf", [])]
                if cfg.ldap_require_group:
                    member = any(g.lower() == cfg.ldap_require_group.lower() for g in groups) if groups else None
                    if member is False:
                        steps.append((False, gettext("L'utente non risulta nel gruppo richiesto per accedere")))
                    elif member:
                        steps.append((True, gettext("L'utente è nel gruppo richiesto")))
                if password:
                    try:
                        uc = ldap.initialize(cfg.ldap_server_uri)
                        for k, v in _connection_options(cfg).items():
                            uc.set_option(k, v)
                        if cfg.ldap_start_tls:
                            uc.start_tls_s()
                        uc.simple_bind_s(dn, password)
                        uc.unbind_s()
                        steps.append((True, gettext("Password dell'utente verificata: il login funzionerà")))
                    except ldap.INVALID_CREDENTIALS:
                        steps.append((False, gettext("Password dell'utente non corretta")))
        except ldap.LDAPError as e:
            steps.append((False, gettext("Errore nella ricerca dell'utente: {err}").format(err=_err(e))))
    try:
        conn.unbind_s()
    except Exception:
        pass
    return steps


def _err(e):
    try:
        info = e.args[0]
        return info.get("desc", "") + (f" – {info['info']}" if info.get("info") else "")
    except Exception:
        return str(e)


def sync_role(user, cfg):
    """Imposta il ruolo dal gruppo AD, se configurato."""
    from .models import Profile

    ldap_user = getattr(user, "ldap_user", None)
    if ldap_user is None or not cfg.ldap_group_base_dn:
        return
    try:
        groups = {g.lower() for g in ldap_user.group_dns}
    except Exception:
        log.exception("Lettura dei gruppi LDAP non riuscita")
        return
    for dn, role in ((cfg.ldap_group_manager, Profile.Role.MANAGER), (cfg.ldap_group_technician, Profile.Role.TECHNICIAN),
                     (cfg.ldap_group_admin_staff, Profile.Role.ADMIN_STAFF)):
        if dn and dn.lower() in groups:
            Profile.objects.update_or_create(user=user, defaults={"role": role})
            # il ruolo dai gruppi vale per l'ufficio principale; gli altri uffici si gestiscono da Utenti e ruoli
            from .models import Membership
            from .offices import default_office
            Membership.objects.update_or_create(user=user, office=default_office(), defaults={"role": role})
            return
