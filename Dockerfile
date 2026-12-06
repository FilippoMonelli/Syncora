# --- build: compila python-ldap e le altre dipendenze ---
FROM python:3.13-slim AS build
RUN apt-get update && apt-get install -y --no-install-recommends build-essential libldap2-dev libsasl2-dev \
    && rm -rf /var/lib/apt/lists/*
COPY requirements.txt /tmp/
RUN pip wheel --no-cache-dir --wheel-dir /wheels -r /tmp/requirements.txt
# traduzioni: i .po diventano .mo
RUN apt-get update && apt-get install -y --no-install-recommends gettext && rm -rf /var/lib/apt/lists/*
COPY locale /locale
RUN find /locale -name '*.po' -exec sh -c 'msgfmt -o "${1%.po}.mo" "$1"' _ {} \;

# --- runtime ---
FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    MEDIA_ROOT=/data/media STATIC_ROOT=/app/staticfiles BACKUP_DIR=/data/backups
RUN apt-get update && apt-get install -y --no-install-recommends libldap2 libsasl2-2 fonts-dejavu-core postgresql-client \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --uid 1000 --create-home syncora && mkdir -p /data/media /data/backups && chown -R syncora /data
COPY --from=build /wheels /wheels
RUN pip install --no-cache-dir /wheels/* && rm -rf /wheels
WORKDIR /app
COPY --chown=syncora . .
COPY --from=build --chown=syncora /locale /app/locale
RUN SECRET_KEY=build python manage.py collectstatic --noinput
USER syncora
EXPOSE 8000
VOLUME ["/data/media", "/data/backups"]
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz').status==200 else 1)" || exit 1
ENTRYPOINT ["/app/docker/entrypoint.sh"]
# worker a thread: le connessioni aperte in anticipo dal browser non bloccano più i worker
# (si possono cambiare con la variabile GUNICORN_CMD_ARGS, es. "--workers 4 --timeout 300")
CMD ["gunicorn", "config.wsgi:application", "--bind", "0.0.0.0:8000", "--workers", "3", "--worker-class", "gthread", "--threads", "4", "--timeout", "120", "--graceful-timeout", "30", "--keep-alive", "5", "--access-logfile", "-"]
