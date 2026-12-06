"""Crea un amministratore locale al primo avvio, se indicato nelle variabili d'ambiente."""
import os

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Crea l'utente ADMIN_USERNAME/ADMIN_PASSWORD se non esiste."

    def handle(self, *args, **opts):
        username = os.environ.get("ADMIN_USERNAME")
        password = os.environ.get("ADMIN_PASSWORD")
        if not username or not password:
            return
        User = get_user_model()
        if User.objects.filter(username=username).exists():
            return
        User.objects.create_superuser(username=username, password=password, email=os.environ.get("ADMIN_EMAIL", ""))
        self.stdout.write(self.style.SUCCESS(f"Creato amministratore locale «{username}»"))
