"""
Ripristino da backup. Da eseguire con l'applicazione ferma:

    docker compose stop web worker
    docker compose run --rm web python manage.py restore syncora_AAAAMMGG-HHMMSS.tar.gz
    docker compose up -d
"""
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from core.backup import backup_dir, inspect, list_backups, restore


class Command(BaseCommand):
    help = "Ripristina database e allegati da un backup. Senza argomenti mostra i backup disponibili."

    def add_arguments(self, parser):
        parser.add_argument("file", nargs="?", help="Nome del file in BACKUP_DIR oppure percorso completo")
        parser.add_argument("--yes", action="store_true", help="Non chiedere conferma")

    def handle(self, *args, **opts):
        if not opts["file"]:
            files = list_backups()
            if not files:
                self.stdout.write(f"Nessun backup in {backup_dir()}")
            for f in files:
                self.stdout.write(f"{f.name}  ({f.stat().st_size // 1024} KB)")
            return
        path = Path(opts["file"])
        if not path.is_file():
            path = backup_dir() / opts["file"]
        if not path.is_file():
            raise CommandError(f"File non trovato: {opts['file']}")
        try:
            m = inspect(path)
        except Exception as e:
            raise CommandError(f"Non è un backup valido di Syncora: {e}")
        self.stdout.write(f"Backup del {m['created_at']} ({m['engine']}, schema {m['schema']}, {m['media_files']} allegati)")
        self.stdout.write(self.style.WARNING("Tutti i dati attuali verranno sostituiti (prima viene fatto un backup di sicurezza)."))
        if not opts["yes"] and input("Scrivi RIPRISTINA per continuare: ").strip() != "RIPRISTINA":
            raise CommandError("Annullato.")
        try:
            restore(path, log_fn=self.stdout.write)
        except Exception as e:
            raise CommandError(f"Ripristino non riuscito: {e}")
        self.stdout.write(self.style.SUCCESS("Ripristino completato. Se lo schema del backup è più vecchio, "
                                             "all'avvio le migrazioni lo aggiorneranno."))
