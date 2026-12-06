from django.core.management.base import BaseCommand, CommandError

from core.backup import backup_dir, create_backup


class Command(BaseCommand):
    help = "Crea subito un backup completo (database + allegati)."

    def handle(self, *args, **opts):
        entry = create_backup(kind="manual")
        if not entry.ok:
            raise CommandError(f"Backup non riuscito: {entry.message}")
        self.stdout.write(self.style.SUCCESS(f"Backup creato: {backup_dir() / entry.filename} ({entry.size // 1024} KB)"))
