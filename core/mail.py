"""Backend di posta che legge server, porta e credenziali dalle Impostazioni."""
import logging

from django.core.mail.backends.smtp import EmailBackend as SMTPBackend

log = logging.getLogger(__name__)


class ConfigEmailBackend(SMTPBackend):
    def __init__(self, fail_silently=False, **kwargs):
        from .models import SiteConfig

        cfg = SiteConfig.get()
        self.enabled = cfg.email_enabled and bool(cfg.email_host)
        kwargs.setdefault("host", cfg.email_host or "localhost")
        kwargs.setdefault("port", cfg.email_port)
        kwargs.setdefault("username", cfg.email_user or None)
        kwargs.setdefault("password", cfg.email_password or None)
        kwargs.setdefault("use_tls", cfg.email_security == "starttls")
        kwargs.setdefault("use_ssl", cfg.email_security == "ssl")
        kwargs.setdefault("timeout", 20)
        super().__init__(fail_silently=fail_silently, **kwargs)

    def send_messages(self, email_messages):
        if not self.enabled:
            log.info("Invio mail disattivato nelle impostazioni: %s messaggi non inviati", len(email_messages or []))
            return 0
        return super().send_messages(email_messages)
