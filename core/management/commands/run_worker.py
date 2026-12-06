"""
Worker dei promemoria: resta acceso e ogni giorno, dall'ora REMINDER_HOUR,
manda i riepiloghi. È idempotente (non manda due volte lo stesso giorno),
quindi si può riavviare quando si vuole.

In Kubernetes si può usare questo come Deployment con 1 replica,
oppure sostituirlo con un CronJob che lancia `send_reminders`.
"""
import logging
import signal
import time

from django.core.management.base import BaseCommand
from django.db import close_old_connections
from django.utils import timezone

from core.models import SiteConfig
from core.notifications import send_daily_digests

log = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "Avvia il worker che invia i promemoria giornalieri."

    def handle(self, *args, **opts):
        running = {"on": True}

        def stop(*_):
            running["on"] = False

        signal.signal(signal.SIGTERM, stop)
        signal.signal(signal.SIGINT, stop)

        self.stdout.write("Worker avviato (l'ora del riepilogo si imposta da Impostazioni)")
        last_day = None
        while running["on"]:
            now = timezone.localtime()
            close_old_connections()
            try:
                hour = SiteConfig.get().reminder_hour
            except Exception:
                hour = 8
            try:
                from core.backup import run_nightly_if_due
                run_nightly_if_due(now)
            except Exception:
                log.exception("Errore nel backup automatico")
            if now.hour >= hour and last_day != now.date():
                try:
                    from core.expiry_checks import run_all_due
                    log.info("Scadenze controllate (certificati e domini): %s", run_all_due())
                except Exception:
                    log.exception("Errore nel controllo automatico delle scadenze")
                try:
                    n = send_daily_digests()
                    log.info("Riepiloghi inviati: %s", n)
                    from core.report import send_previous_month_if_due
                    if send_previous_month_if_due():
                        log.info("Report mensile inviato")
                    last_day = now.date()
                except Exception:
                    log.exception("Errore nel giro dei promemoria, riprovo tra poco")
            for _ in range(60):
                if not running["on"]:
                    break
                time.sleep(1)
        self.stdout.write("Worker fermato")
