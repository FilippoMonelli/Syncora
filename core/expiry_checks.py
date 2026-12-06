"""
Controllo automatico delle scadenze di certificati SSL e domini.

- Certificati: ci si collega all'host (anche su porte diverse da 443, es. 3CX o Synology su 5001)
  e si legge la data di scadenza del certificato presentato, anche se è interno o autofirmato.
- Domini: si chiede la scadenza al registro con RDAP e, se non risponde, con WHOIS.

La data trovata aggiorna la scadenza della voce in «Licenze e contratti», così gli avvisi
(riepilogo via mail, calendario, contatore nel menu) funzionano come per tutto il resto.
"""
import json
import logging
import re
import socket
import ssl
import urllib.request
from datetime import date, datetime, timedelta

from cryptography import x509
from cryptography.x509.oid import ExtensionOID, NameOID
from django.utils import timezone
from django.utils.translation import gettext

log = logging.getLogger(__name__)
TIMEOUT = 10


class CheckError(Exception):
    pass


def parse_target(value, default_port=443):
    """'posta.ente.it', 'https://posta.ente.it/', '10.0.0.5:5001' → (host, porta)."""
    v = (value or "").strip()
    v = re.sub(r"^[a-z]+://", "", v, flags=re.I).split("/")[0]
    if v.startswith("["):  # IPv6 tra parentesi
        host, _, rest = v[1:].partition("]")
        port = rest.lstrip(":")
    elif v.count(":") == 1:
        host, port = v.split(":")
    else:
        host, port = v, ""
    if not host:
        raise CheckError(gettext("Indirizzo da controllare mancante."))
    return host.lower(), int(port) if port.isdigit() else default_port


def _name(n):
    try:
        return n.get_attributes_for_oid(NameOID.COMMON_NAME)[0].value
    except (IndexError, ValueError):
        return n.rfc4514_string()


def check_certificate(target, timeout=TIMEOUT):
    host, port = parse_target(target)
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE  # vogliamo leggere anche i certificati interni o autofirmati
    try:
        with socket.create_connection((host, port), timeout=timeout) as sock:
            with ctx.wrap_socket(sock, server_hostname=host) as tls:
                der = tls.getpeercert(binary_form=True)
    except (OSError, ssl.SSLError) as e:
        raise CheckError(gettext("Collegamento a {host}:{port} non riuscito: {e}").format(host=host, port=port, e=e))
    if not der:
        raise CheckError(gettext("Il server non ha presentato un certificato."))
    cert = x509.load_der_x509_certificate(der)
    try:
        sans = cert.extensions.get_extension_for_oid(ExtensionOID.SUBJECT_ALTERNATIVE_NAME).value.get_values_for_type(x509.DNSName)
    except x509.ExtensionNotFound:
        sans = []
    not_after = getattr(cert, "not_valid_after_utc", None) or cert.not_valid_after.replace(tzinfo=None)
    trusted, why = _is_trusted(host, port, timeout)
    return {
        "expires": not_after.date(), "subject": _name(cert.subject), "issuer": _name(cert.issuer),
        "names": sans[:20], "trusted": trusted, "trust_error": why, "host": host, "port": port,
    }


def _is_trusted(host, port, timeout):
    """Seconda connessione con la verifica normale: dice se un browser si fiderebbe del certificato."""
    ctx = ssl.create_default_context()
    try:
        with socket.create_connection((host, port), timeout=timeout) as sock:
            with ctx.wrap_socket(sock, server_hostname=host):
                return True, ""
    except ssl.SSLCertVerificationError as e:
        return False, e.verify_message or str(e)
    except (OSError, ssl.SSLError) as e:
        return False, str(e)


# --- domini ---------------------------------------------------------------------------
DATE_RE = re.compile(r"(?im)^\s*(?:registry expiry date|registrar registration expiration date|expir\w*(?: date| on)?|"
                     r"paid-till|valid until|renewal date)\s*[:.]\s*(.+?)\s*$")


def _parse_date(s):
    s = (s or "").strip()
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", s)  # ISO, anche con l'ora (RDAP e la maggior parte dei WHOIS)
    if m:
        return date(*map(int, m.groups()))
    token = s.split()[0] if s else ""
    for fmt in ("%d-%b-%Y", "%d/%m/%Y", "%Y/%m/%d", "%Y.%m.%d", "%d.%m.%Y"):
        try:
            return datetime.strptime(token, fmt).date()
        except ValueError:
            continue
    return None


def _rdap(domain, timeout):
    req = urllib.request.Request(f"https://rdap.org/domain/{domain}", headers={"Accept": "application/rdap+json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:  # rdap.org rimanda al registro giusto
        data = json.loads(r.read().decode())
    for ev in data.get("events", []):
        if ev.get("eventAction") == "expiration":
            d = _parse_date(ev.get("eventDate", ""))
            if d:
                return d
    return None


def _whois(server, query, timeout):
    with socket.create_connection((server, 43), timeout=timeout) as s:
        s.sendall((query + "\r\n").encode())
        chunks = []
        while True:
            b = s.recv(4096)
            if not b:
                break
            chunks.append(b)
    return b"".join(chunks).decode("utf-8", "replace")


def _whois_expiry(domain, timeout):
    tld = domain.rsplit(".", 1)[-1]
    refer = re.search(r"(?im)^(?:refer|whois):\s*(\S+)", _whois("whois.iana.org", tld, timeout))
    if not refer:
        return None
    text = _whois(refer.group(1), domain, timeout)
    for m in DATE_RE.finditer(text):
        d = _parse_date(m.group(1))
        if d:
            return d
    return None


def check_domain(target, timeout=TIMEOUT):
    domain = parse_target(target)[0].removeprefix("www.")
    if "." not in domain:
        raise CheckError(gettext("«{d}» non sembra un dominio.").format(d=domain))
    errors = []
    for source, fn in (("RDAP", _rdap), ("WHOIS", _whois_expiry)):
        try:
            d = fn(domain, timeout)
            if d:
                return {"expires": d, "source": source, "domain": domain}
        except Exception as e:  # registro che non risponde, formato sconosciuto…
            errors.append(f"{source}: {e}")
    raise CheckError(gettext("Scadenza del dominio {d} non trovata ({why}).").format(
        d=domain, why="; ".join(errors) or gettext("il registro non la pubblica")))


# --- aggiornamento delle voci ---------------------------------------------------------
def run_check(contract, user=None):
    """Controlla una voce e ne aggiorna la scadenza. Restituisce (riuscito, messaggio)."""
    from . import audit
    from .models import Contract

    kind = contract.kind
    try:
        if kind == Contract.Kind.DOMAIN:
            info = check_domain(contract.check_host)
        else:
            info = check_certificate(contract.check_host)
    except CheckError as e:
        contract.check_error = str(e)
        contract.checked_at = timezone.now()
        contract.save(update_fields=["check_error", "checked_at"])
        return False, str(e)

    new = info["expires"]
    old = contract.end_date
    contract.check_info = {k: (v.isoformat() if isinstance(v, date) else v) for k, v in info.items()}
    contract.check_error = ""
    contract.checked_at = timezone.now()
    fields = ["check_info", "check_error", "checked_at"]
    if new != old:
        contract.end_date = new
        fields.append("end_date")
        if old and new > old:
            msg = gettext("Rinnovo rilevato dal controllo automatico: scadenza dal {old:%d/%m/%Y} al {new:%d/%m/%Y}").format(old=old, new=new)
        elif old:
            msg = gettext("Scadenza cambiata dal controllo automatico: dal {old:%d/%m/%Y} al {new:%d/%m/%Y}").format(old=old, new=new)
        else:
            msg = gettext("Scadenza letta dal controllo automatico: {new:%d/%m/%Y}").format(new=new)
        audit.log(contract, user, "checked", msg)
    contract.save(update_fields=fields + ["updated_at"])
    if not info.get("trusted", True):
        return True, gettext("Scadenza {new:%d/%m/%Y}. Attenzione: il certificato non è considerato attendibile ({why}).").format(
            new=new, why=info.get("trust_error"))
    return True, gettext("Scadenza {new:%d/%m/%Y}.").format(new=new)


def run_all_due(force=False):
    """Una volta al giorno controlla tutte le voci attive con il controllo automatico (di tutti gli uffici)."""
    from .models import Contract

    limit = timezone.now() - timedelta(hours=20)
    qs = Contract.all_objects.filter(status=Contract.Status.ACTIVE).exclude(check_host="")
    if not force:
        qs = qs.filter(checked_at__isnull=True) | qs.filter(checked_at__lt=limit)
    n = 0
    for c in qs:
        try:
            run_check(c)
            n += 1
        except Exception:
            log.exception("Controllo automatico non riuscito per %s", c)
    return n
