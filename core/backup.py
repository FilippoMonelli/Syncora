"""
Backup completo di Syncora: database + allegati in un unico archivio .tar.gz.

Contenuto dell'archivio:
  manifest.json      data, versione dello schema, motore del database, impronte
  database.sql       dump di PostgreSQL (pg_dump)      — oppure —
  database.sqlite3   copia del database SQLite (sviluppo)
  media/...          tutti gli allegati

Il ripristino si fa da riga di comando (manage.py restore), mai da un pulsante.
"""
import io
import json
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import tarfile
import tempfile
from pathlib import Path

from django.conf import settings
from django.db import connection
from django.db.migrations.recorder import MigrationRecorder
from django.utils import timezone
from django.utils.translation import gettext

from .utils import sha256_path

log = logging.getLogger(__name__)
# "faro_" e "it-diary_" sono i nomi degli archivi fatti con i nomi precedenti dell'app: restano ripristinabili
NAME_RE = re.compile(r"^(syncora|faro|it-diary)_\d{8}-\d{6}(_[a-z]+)?\.tar\.gz$")


def backup_dir():
    d = Path(os.environ.get("BACKUP_DIR") or (Path(settings.MEDIA_ROOT).parent / "backups"))
    d.mkdir(parents=True, exist_ok=True)
    return d


def list_backups():
    files = [p for p in backup_dir().iterdir() if p.is_file() and NAME_RE.match(p.name)]
    files.sort(key=lambda p: p.name.split("_", 1)[1], reverse=True)  # per data, qualunque sia il prefisso
    return files


def safe_path(name):
    """Percorso di un backup esistente, solo se il nome è valido (niente ../)."""
    if not NAME_RE.match(name or ""):
        return None
    p = backup_dir() / name
    return p if p.is_file() else None


def _db():
    return settings.DATABASES["default"]


def _pg_env(db):
    env = os.environ.copy()
    if db.get("PASSWORD"):
        env["PGPASSWORD"] = str(db["PASSWORD"])
    return env


def _pg_args(db):
    args = []
    if db.get("HOST"):
        args += ["-h", str(db["HOST"])]
    if db.get("PORT"):
        args += ["-p", str(db["PORT"])]
    if db.get("USER"):
        args += ["-U", str(db["USER"])]
    return args


def _dump_database(workdir):
    db = _db()
    engine = db["ENGINE"]
    if "postgresql" in engine:
        out = workdir / "database.sql"
        cmd = ["pg_dump", "--no-owner", "--no-privileges", "--clean", "--if-exists", "-f", str(out)] + _pg_args(db) + [db["NAME"]]
        res = subprocess.run(cmd, env=_pg_env(db), capture_output=True, text=True, timeout=3600)
        if res.returncode != 0:
            raise RuntimeError(gettext("pg_dump non riuscito: {strip}").format(strip=res.stderr.strip()[:500]))
        return out, "postgresql"
    if "sqlite" in engine:
        out = workdir / "database.sqlite3"
        src = sqlite3.connect(str(db["NAME"]))
        dst = sqlite3.connect(str(out))
        with dst:
            src.backup(dst)  # copia coerente anche con il database in uso
        src.close()
        dst.close()
        return out, "sqlite"
    raise RuntimeError(gettext("Motore di database non supportato: {engine}").format(engine=engine))




def create_backup(user=None, kind="auto"):
    """Crea l'archivio, applica la conservazione e registra l'esito. Ritorna il BackupLog."""
    from .models import BackupLog

    stamp = timezone.localtime().strftime("%Y%m%d-%H%M%S")
    name = f"syncora_{stamp}" + ("" if kind == "auto" else f"_{kind}") + ".tar.gz"
    target = backup_dir() / name
    try:
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            db_file, engine = _dump_database(tmp)
            media = Path(settings.MEDIA_ROOT)
            n_files = sum(1 for p in media.rglob("*") if p.is_file()) if media.exists() else 0
            last = MigrationRecorder.Migration.objects.filter(app="core").order_by("-id").values_list("name", flat=True).first()
            manifest = {
                "app": "Syncora", "created_at": timezone.localtime().isoformat(), "engine": engine,
                "schema": last, "database_file": db_file.name, "database_sha256": sha256_path(db_file),
                "media_files": n_files, "kind": kind, "user": (user.get_username() if user else "automatico"),
            }
            partial = target.with_suffix(".part")
            with tarfile.open(partial, "w:gz") as tar:
                data = json.dumps(manifest, indent=2, ensure_ascii=False).encode()
                info = tarfile.TarInfo("manifest.json")
                info.size, info.mtime = len(data), int(timezone.now().timestamp())
                tar.addfile(info, io.BytesIO(data))
                tar.add(db_file, arcname=db_file.name)
                if media.exists():
                    tar.add(media, arcname="media")
            partial.rename(target)  # il file compare solo quando è completo
        entry = BackupLog.objects.create(filename=name, size=target.stat().st_size, kind=kind, ok=True, user=user,
                                         message=gettext("{engine}, {n_files} allegati").format(engine=engine, n_files=n_files))
        apply_retention()
        log.info("Backup creato: %s", name)
        return entry
    except Exception as e:
        log.exception("Backup non riuscito")
        for p in (target, target.with_suffix(".part")):
            if p.exists():
                p.unlink()
        entry = BackupLog.objects.create(filename=name, kind=kind, ok=False, user=user, message=str(e)[:2000])
        _notify_failure(entry)
        return entry


def apply_retention():
    from .models import SiteConfig

    keep = max(1, SiteConfig.get().backup_keep)
    # si contano solo i backup automatici e manuali; quelli fatti prima di un ripristino restano
    regular = [p for p in list_backups() if not p.name.endswith("_prerestore.tar.gz")]
    for old in regular[keep:]:
        try:
            old.unlink()
            log.info("Backup eliminato per conservazione: %s", old.name)
        except OSError:
            log.warning("Impossibile eliminare %s", old)


def _notify_failure(entry):
    from django.contrib.auth import get_user_model
    from django.core.mail import send_mail

    from .models import SiteConfig

    cfg = SiteConfig.get()
    to = list(get_user_model().objects.filter(is_superuser=True, is_active=True).exclude(email="").values_list("email", flat=True))
    if not to:
        return
    try:
        send_mail(gettext("[{site_name}] Backup NON riuscito").format(site_name=cfg.site_name),
                  gettext("Il backup del {localtime:%d/%m/%Y %H:%M} non è riuscito:\n\n{message}\n\nControlla in {public_url}/impostazioni/backup/").format(localtime=timezone.localtime(entry.created_at), message=entry.message, public_url=cfg.public_url), cfg.email_from or None, to, fail_silently=True)
    except Exception:
        log.exception("Avviso di backup fallito non inviato")


def run_nightly_if_due(now=None):
    """Chiamata dal worker ogni minuto: un backup automatico al giorno, dall'ora impostata."""
    from .models import BackupLog, SiteConfig

    cfg = SiteConfig.get()
    if not cfg.backup_enabled:
        return None
    now = now or timezone.localtime()
    if now.hour < cfg.backup_hour:
        return None
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    done_today = BackupLog.objects.filter(kind="auto", created_at__gte=start)
    if done_today.filter(ok=True).exists() or done_today.count() >= 3:  # massimo 3 tentativi al giorno
        return None
    return create_backup(kind="auto")


# --- Ripristino (solo da riga di comando) -----------------------------------------
def inspect(path):
    with tarfile.open(path, "r:gz") as tar:
        return json.loads(tar.extractfile("manifest.json").read())


def restore(path, log_fn=print):
    """Ripristina database e allegati da un archivio. Prima crea un backup di sicurezza dello stato attuale."""
    path = Path(path)
    manifest = inspect(path)
    engine = "postgresql" if "postgresql" in _db()["ENGINE"] else "sqlite"
    if manifest["engine"] != engine:
        raise RuntimeError(gettext("Il backup è di un database {manifest}, quello attuale è {engine}.").format(manifest=manifest['engine'], engine=engine))

    log_fn(gettext("Creo un backup di sicurezza dello stato attuale…"))
    safety = create_backup(kind="prerestore")
    if not safety.ok:
        raise RuntimeError(gettext("Backup di sicurezza non riuscito, ripristino annullato: {message}").format(message=safety.message))
    log_fn(f"  → {safety.filename}")

    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        with tarfile.open(path, "r:gz") as tar:
            for m in tar.getmembers():
                # niente percorsi assoluti, risalite o link
                if m.name.startswith("/") or ".." in Path(m.name).parts or m.issym() or m.islnk():
                    raise RuntimeError(gettext("Voce non valida nell'archivio: {name}").format(name=m.name))
            tar.extractall(tmp, filter="data")
        db_file = tmp / manifest["database_file"]
        if sha256_path(db_file) != manifest["database_sha256"]:
            raise RuntimeError(gettext("Il file del database nell'archivio è danneggiato (impronta diversa)."))

        connection.close()
        db = _db()
        if engine == "postgresql":
            log_fn(gettext("Ripristino il database PostgreSQL…"))
            cmd = ["psql", "-v", "ON_ERROR_STOP=1", "--single-transaction", "-q", "-f", str(db_file)] + _pg_args(db) + [db["NAME"]]
            res = subprocess.run(cmd, env=_pg_env(db), capture_output=True, text=True, timeout=3600)
            if res.returncode != 0:
                raise RuntimeError(gettext("psql non riuscito: {strip}").format(strip=res.stderr.strip()[:800]))
        else:
            log_fn(gettext("Ripristino il database SQLite…"))
            shutil.copyfile(db_file, db["NAME"])

        media = Path(settings.MEDIA_ROOT)
        src = tmp / "media"
        log_fn(gettext("Ripristino gli allegati…"))
        if media.exists():
            for child in media.iterdir():
                shutil.rmtree(child) if child.is_dir() else child.unlink()
        media.mkdir(parents=True, exist_ok=True)
        if src.exists():
            for child in src.iterdir():
                dest = media / child.name
                shutil.copytree(child, dest) if child.is_dir() else shutil.copy2(child, dest)
    return manifest
