#!/bin/sh
set -e
# In docker compose le migrazioni partono all'avvio del web.
# Su Kubernetes impostare RUN_MIGRATIONS=0 e usare il Job dedicato.
if [ "${RUN_MIGRATIONS:-1}" = "1" ]; then
  python manage.py migrate --noinput
  python manage.py ensure_admin
fi
exec "$@"
