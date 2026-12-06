from django.core.management.base import BaseCommand

from core.notifications import send_daily_digests


class Command(BaseCommand):
    help = "Invia il riepilogo giornaliero di scadenze e ritardi (adatto a un CronJob)."

    def add_arguments(self, parser):
        parser.add_argument("--force", action="store_true", help="Reinvia anche se già mandato oggi")

    def handle(self, *args, **opts):
        from core.expiry_checks import run_all_due
        self.stdout.write(f"Scadenze controllate (certificati e domini): {run_all_due(force=opts['force'])}")
        n = send_daily_digests(force=opts["force"])
        self.stdout.write(self.style.SUCCESS(f"Riepiloghi inviati: {n}"))
        from core.report import send_previous_month_if_due
        if send_previous_month_if_due():
            self.stdout.write(self.style.SUCCESS("Report mensile inviato"))
