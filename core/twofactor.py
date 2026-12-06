"""
Doppia autenticazione (TOTP, RFC 6238) per gli utenti locali.

Il codice a 6 cifre lo genera un'app sul telefono (Microsoft o Google Authenticator, FreeOTP, Aegis,
Bitwarden…). Il segreto è salvato cifrato; ogni codice vale una sola volta; ci sono 10 codici di
recupero monouso per quando il telefono non c'è. Gli utenti di dominio (LDAP) usano le regole del dominio.
"""
import base64
import hashlib
import hmac
import secrets
import struct
import time

from django.contrib import messages
from django.contrib.auth import get_user_model, login as auth_login
from django.contrib.auth.decorators import login_required
from django.contrib.auth.hashers import check_password, make_password
from django.contrib.auth.views import LoginView
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext
from django.views.decorators.http import require_POST

from . import audit
from .roles import superuser_required

STEP = 30
DIGITS = 6
PENDING_SECONDS = 300
MAX_ATTEMPTS = 5


# --- TOTP ------------------------------------------------------------------------------
def new_secret():
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def _key(secret):
    return base64.b32decode(secret + "=" * (-len(secret) % 8), casefold=True)


def totp(secret, step):
    digest = hmac.new(_key(secret), struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code = (struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF) % 10 ** DIGITS
    return f"{code:0{DIGITS}d}"


def match_step(secret, code, now=None, window=1):
    """Il passo di 30 secondi a cui corrisponde il codice (tollera un passo prima e dopo), oppure None."""
    code = "".join(ch for ch in str(code) if ch.isdigit())
    if len(code) != DIGITS:
        return None
    current = int((now if now is not None else time.time()) // STEP)
    for step in range(current - window, current + window + 1):
        if hmac.compare_digest(totp(secret, step), code):
            return step
    return None


def otpauth_uri(secret, user, issuer):
    from urllib.parse import quote
    label = quote(f"{issuer}:{user.username}")
    return f"otpauth://totp/{label}?secret={secret}&issuer={quote(issuer)}&digits={DIGITS}&period={STEP}"


def qr_svg(uri):
    import segno
    return segno.make(uri, error="m").svg_inline(scale=5, border=2, dark="#1f2422", light="#ffffff")


def new_recovery_codes(n=10):
    """Codici leggibili tipo 'k7mq-2xwp' (niente 0/o/1/l per non confondersi)."""
    alphabet = "abcdefghjkmnpqrstuvwxyz23456789"
    return ["".join(secrets.choice(alphabet) for _ in range(4)) + "-" + "".join(secrets.choice(alphabet) for _ in range(4))
            for _ in range(n)]


# --- profilo ---------------------------------------------------------------------------
def is_enabled(user):
    prof = getattr(user, "profile", None)
    return bool(prof and prof.totp_enabled and prof.totp_secret)


def verify(user, code):
    """Codice dell'app o codice di recupero. Aggiorna lo stato (anti-riuso). Restituisce 'totp', 'recovery' o None."""
    prof = user.profile
    step = match_step(prof.totp_secret, code)
    if step is not None and step > prof.totp_last_step:
        prof.totp_last_step = step
        prof.save(update_fields=["totp_last_step"])
        return "totp"
    clean = str(code).strip().lower().replace(" ", "")
    if "-" not in clean and len(clean) == 8:
        clean = clean[:4] + "-" + clean[4:]
    for i, h in enumerate(prof.totp_recovery or []):
        if check_password(clean, h):
            prof.totp_recovery = prof.totp_recovery[:i] + prof.totp_recovery[i + 1:]
            prof.save(update_fields=["totp_recovery"])
            return "recovery"
    return None


def _set_recovery(prof):
    codes = new_recovery_codes()
    prof.totp_recovery = [make_password(c) for c in codes]
    return codes


# --- accesso in due passi ------------------------------------------------------------
class SyncoraLoginView(LoginView):
    """Login normale; se l'utente ha la doppia autenticazione, prima di entrare chiede il codice."""
    redirect_authenticated_user = True

    def form_valid(self, form):
        user = form.get_user()
        if is_enabled(user):
            s = self.request.session
            s["2fa_user"] = user.pk
            s["2fa_backend"] = getattr(user, "backend", "django.contrib.auth.backends.ModelBackend")
            s["2fa_next"] = self.get_success_url()
            s["2fa_at"] = time.time()
            s["2fa_tries"] = 0
            return redirect("login_2fa")
        return super().form_valid(form)


def _clear(session):
    for k in ("2fa_user", "2fa_backend", "2fa_next", "2fa_at", "2fa_tries"):
        session.pop(k, None)


def login_2fa(request):
    s = request.session
    uid = s.get("2fa_user")
    if not uid or time.time() - s.get("2fa_at", 0) > PENDING_SECONDS:
        _clear(s)
        if uid:
            messages.info(request, gettext("Tempo scaduto: inserisci di nuovo nome utente e password."))
        return redirect("login")
    user = get_object_or_404(get_user_model(), pk=uid, is_active=True)
    error = ""
    if request.method == "POST":
        kind = verify(user, request.POST.get("code", ""))
        if kind:
            nxt = s.get("2fa_next") or reverse("dashboard")
            backend = s.get("2fa_backend")
            _clear(s)
            auth_login(request, user, backend=backend)
            if kind == "recovery":
                left = len(user.profile.totp_recovery or [])
                audit.record(None, user, "2fa_recovery", gettext("Accesso con un codice di recupero (ne restano {n})").format(n=left))
                messages.warning(request, gettext("Hai usato un codice di recupero: ne restano {n}. Se hai perso il telefono, "
                                                  "disattiva e riattiva la doppia autenticazione dal profilo.").format(n=left))
            if not url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
                nxt = reverse("dashboard")
            return redirect(nxt)
        s["2fa_tries"] = s.get("2fa_tries", 0) + 1
        if s["2fa_tries"] >= MAX_ATTEMPTS:
            _clear(s)
            messages.error(request, gettext("Troppi codici sbagliati: ricomincia dall'accesso."))
            return redirect("login")
        error = gettext("Codice non valido. Controlla che l'ora del telefono sia giusta.")
    return render(request, "registration/login_2fa.html", {"error": error})


# --- gestione dal profilo -------------------------------------------------------------
@login_required
def setup(request):
    user = request.user
    prof = user.profile
    local = user.has_usable_password()
    from .models import SiteConfig
    issuer = SiteConfig.get().site_name or "Syncora"
    ctx = {"enabled": is_enabled(user), "local": local, "left": len(prof.totp_recovery or [])}
    if not local:
        return render(request, "core/profile_2fa.html", ctx)

    if request.method == "POST":
        action = request.POST.get("action")
        if action == "enable" and not ctx["enabled"]:
            secret = request.session.get("2fa_setup")
            step = match_step(secret, request.POST.get("code", "")) if secret else None
            if step is None:
                messages.error(request, gettext("Il codice non corrisponde: riprova con quello che vedi adesso nell'app."))
                return redirect("profile_2fa")
            prof.totp_secret = secret
            prof.totp_enabled = True
            prof.totp_last_step = step
            codes = _set_recovery(prof)
            prof.save(update_fields=["totp_secret_enc", "totp_enabled", "totp_last_step", "totp_recovery"])
            request.session.pop("2fa_setup", None)
            audit.record(None, user, "2fa_on", gettext("Attivata la doppia autenticazione"))
            return render(request, "core/profile_2fa.html", {**ctx, "enabled": True, "codes": codes, "left": len(codes)})
        if action in ("disable", "codes") and ctx["enabled"]:
            if not (check_password(request.POST.get("password", ""), user.password) and verify(user, request.POST.get("code", ""))):
                messages.error(request, gettext("Password o codice non corretti."))
                return redirect("profile_2fa")
            if action == "disable":
                prof.totp_enabled = False
                prof.totp_secret = ""
                prof.totp_recovery = []
                prof.save(update_fields=["totp_enabled", "totp_secret_enc", "totp_recovery"])
                audit.record(None, user, "2fa_off", gettext("Disattivata la doppia autenticazione"))
                messages.success(request, gettext("Doppia autenticazione disattivata."))
                return redirect("profile_2fa")
            codes = _set_recovery(prof)
            prof.save(update_fields=["totp_recovery"])
            audit.record(None, user, "2fa_codes", gettext("Rigenerati i codici di recupero"))
            return render(request, "core/profile_2fa.html", {**ctx, "codes": codes, "left": len(codes)})
        return redirect("profile_2fa")

    if not ctx["enabled"]:
        secret = request.session.get("2fa_setup") or new_secret()
        request.session["2fa_setup"] = secret
        uri = otpauth_uri(secret, user, issuer)
        ctx.update({"secret": " ".join(secret[i:i + 4] for i in range(0, len(secret), 4)), "qr": qr_svg(uri)})
    return render(request, "core/profile_2fa.html", ctx)


@superuser_required
@require_POST
def admin_reset(request, pk):
    """Il super admin toglie la doppia autenticazione a chi ha perso telefono e codici."""
    u = get_object_or_404(get_user_model(), pk=pk)
    prof = u.profile
    prof.totp_enabled = False
    prof.totp_secret = ""
    prof.totp_recovery = []
    prof.save(update_fields=["totp_enabled", "totp_secret_enc", "totp_recovery"])
    audit.record(None, request.user, "2fa_reset", gettext("Tolta la doppia autenticazione a {username}").format(username=u.username))
    messages.success(request, gettext("Doppia autenticazione tolta a {username}: al prossimo accesso basterà la password.").format(
        username=u.username))
    return redirect(reverse("users_admin"))
