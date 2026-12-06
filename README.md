<p align="center"><img src="core/static/core/syncora-512.png" alt="Logo di Syncora" width="120"></p>

# Syncora – "Know everything, coordinate everyone"

Web app semplice per seguire i progetti dell'ufficio: chi fa cosa, entro quando, a che punto siamo e cosa è successo.

## Cosa fa

### Lavoro tecnico
- **Progetti** con codice, area/ente, responsabile, persone coinvolte, stato, priorità, inizio e scadenza. Responsabile e scadenza sono facoltativi, per le idee ancora da pianificare. I progetti si vedono in elenco o in bacheca.
- **Attività** con assegnatario, scadenza, stima delle ore e una pagina propria con **commenti** e **ore lavorate**.
- **@menzioni** nei commenti e nel diario: chi viene citato riceve una mail.
- **Ricorrenze** (settimana, mese, 3 o 6 mesi, anno) e **dipendenze** («inizia dopo»), con sblocco e avviso automatici.
- **Diario di bordo**, **documenti** allegati, **timeline** non modificabile (con catena di impronte) ed **export PDF certificato**, con la pagina di verifica.
- **Calendario** con progetti, attività, scadenze di contratti e riunioni; si trascina per spostare le date. C'è anche un feed iCal personale per Zimbra, Outlook o il telefono.
- **Modelli di progetto**: liste di attività riutilizzabili, con scadenze relative, assegnatari e sequenze. Un progetto riuscito si può salvare come modello.
- **Importazione da Excel/CSV** dei progetti. Riconosce anche il **cronoprogramma** (.xls/.xlsx con un foglio per periodo): i Comuni diventano enti, i referenti vengono abbinati agli utenti anche per abbreviazione, le date indicative («fine anno», «entro novembre») diventano scadenze e i fogli precedenti ricostruiscono il diario.
- **Selezione multipla** nell'elenco dei progetti e nella base di conoscenza, con «Elimina selezionati».

### Ufficio
- **Riunioni**: l'ordine del giorno viene proposto dallo stato dei progetti e delle scadenze. Si scrive il verbale per punto e si creano le attività decise in riunione. Alla chiusura le decisioni finiscono nel diario dei progetti e il verbale PDF parte ai partecipanti.
- **Base di conoscenza**: procedure, note tecniche e collegamenti ad albero, con testo formattato, etichette, ricerca e versioni precedenti ripristinabili. Si importa dal documento Google esportato in Word e si esporta in PDF (una voce, una sezione o tutto, con indice) da consultare offline.
- **Registro delle modifiche** a server, rete e servizi: cosa, quando, chi, perché, impatto, disservizio, come tornare indietro, esito.
- **Carico di lavoro**: attività di ciascuno per settimana, ritardi e attività senza assegnatario.
- **Registro ore** mensile per persona, progetto e Comune, scaricabile in CSV per Excel.
- **Manutenzioni programmate**: controlli periodici (prova di ripristino dei backup, firmware, UPS…) con checklist. Si registra ogni esecuzione con l'esito, e la scadenza successiva si calcola da sola. Le manutenzioni compaiono in calendario, nel riepilogo giornaliero e nelle riunioni.
- **Statistiche**: progetti nuovi e completati, puntualità, durata media, ore per persona e per Comune, scadenze dei contratti, modifiche per sistema, con filtro per periodo e Comune.

### Inventario
- **Una scheda per ogni apparato**: server, VM, NAS, switch, firewall, access point, UPS, centralino, stampante, PC. Tipo e stato, sede e Comuni, nome host, IP (anche più di uno), MAC, firmware, pagina di gestione, marca, modello, seriale, numero di inventario, acquisto e fine garanzia, fornitore e referente.
- Collegata a contratti e garanzie, manutenzioni programmate, procedure della base di conoscenza e licenze installate. Le modifiche del registro sullo stesso sistema compaiono nella scheda.
- Elenco con filtri (tipo, stato, Comune, garanzie da guardare), ricerca per nome, IP, host, seriale o sede, **esportazione CSV** per Excel e «Duplica» per inserire in fretta apparati simili.
- Le **garanzie in scadenza** (entro 60 giorni) arrivano nel riepilogo giornaliero; ogni modifica della scheda entra nella timeline.

### Amministrazione
- **Licenze e contratti**: scadenzario con preavviso, rinnovo con storico, dismissione e progetto di rinnovo (anche da un modello). Si **importa dal calendario di Zimbra** (file .ics, eventi ricorrenti compresi).
- **Licenze software**: prodotto e tipo (perpetua, abbonamento, volume MAK/KMS, OEM, per utente, per dispositivo). Le **product key sono salvate cifrate** e in pagina si vedono solo le ultime 5 cifre; «Mostra» e «Copia» sono riservati a responsabili e super admin, e ogni visualizzazione finisce nello storico. Le **installazioni** si assegnano a una persona, a un apparato dell'inventario o a una postazione, con la barra «x su y» e un avviso quando si supera il numero acquistato.
- **Scadenze controllate in automatico** per certificati SSL e domini (vedi più sotto).
- **Rubrica fornitori** con referenti, dati di assistenza e codice cliente, collegata ai contratti.
- **Report mensile in PDF**: progetti completati e nuovi, ritardi, attività per persona, ore, modifiche, scadenze e riunioni. Si scarica dalla pagina o parte in automatico il primo del mese.

### Backup
- **Backup completo** (dump del database + tutti gli allegati) in un unico archivio `.tar.gz`, **ogni notte** all'ora scelta. Si conservano gli ultimi N, e i super admin ricevono una mail se un backup non riesce.
- In **Impostazioni → Backup**: elenco dei backup, esito delle ultime esecuzioni, «Esegui backup ora» e download.
- Ripristino da riga di comando, con un backup di sicurezza automatico prima di sovrascrivere (vedi più sotto).

### Più uffici e Comuni
- **Più uffici nella stessa installazione**: ogni ufficio ha i suoi progetti, contratti, procedure, modifiche, riunioni, modelli e manutenzioni. Fornitori, Comuni e utenti sono condivisi. Il ruolo vale per ufficio e chi lavora in più uffici li cambia dal menu.
- **Comuni ed enti** da assegnare a progetti, contratti, modifiche e manutenzioni, per filtrare e ripartire ore e attività per Comune (anche nel report mensile).
- Si gestiscono in **Impostazioni → Uffici e Comuni**. Aggiornando una versione precedente, i dati esistenti finiscono nell'«Ufficio IT».

### Per tutti
- **Ricerca globale** dal menu, in tutte le sezioni consentite dal proprio ruolo.
- **Tema chiaro, scuro o automatico** per ogni utente: si sceglie con i pulsanti *Chiaro / Scuro / Auto* in fondo al menu laterale o dalla pagina Profilo, e resta salvato nel profilo.
- **Notifiche via mail** (qualsiasi SMTP): assegnazioni, menzioni, sblocchi, nuove ricorrenze e riepilogo giornaliero di ritardi, scadenze, contratti e garanzie.
- **Italiano o inglese** per ogni utente, mail comprese (vedi «Lingua / Language»).
- **Doppia autenticazione** (TOTP) per gli utenti locali.

### Ruoli
| Ruolo | Cosa vede e fa |
|---|---|
| **Responsabile** | Tutto: anche le ore di tutti, il report, le statistiche, la modifica di qualsiasi progetto, le product key delle licenze |
| **Tecnico** | Parte tecnica e ufficio; vede tutti i progetti, ma modifica solo quelli in cui è coinvolto o ancora senza responsabile. Modifica l'inventario e registra le installazioni delle licenze, senza vedere le product key. Fornitori e contratti in sola lettura |
| **Amministrativo** | Licenze e contratti, fornitori e report; inventario in sola lettura; registra le installazioni delle licenze, senza vedere le product key |
| **Super admin** | Come il Responsabile, più le Impostazioni (posta, LDAP, utenti e ruoli) |

I ruoli valgono **per ufficio** e si assegnano in **Impostazioni → Utenti e ruoli**, oppure in automatico dai gruppi di Active Directory (Impostazioni → LDAP → «Ruoli dai gruppi»).

## Avvio rapido con Docker

```bash
cp .env.example .env        # poi modifica almeno SECRET_KEY, password e posta
docker compose up -d --build
```

Apri `http://server:8000` e accedi con `ADMIN_USERNAME` / `ADMIN_PASSWORD` del `.env`.

Per vedere l'app già popolata con dati di esempio:

```bash
docker compose exec web python manage.py seed_demo   # utente: demo / demo-pass-1
```

### Provare le mail senza un server vero

```bash
# nel .env: EMAIL_HOST=mailpit  EMAIL_PORT=1025  EMAIL_USE_TLS=0
docker compose --profile test up -d
```

Le mail si leggono su `http://server:8025`. Per mandare subito il riepilogo giornaliero, senza aspettare l'orario impostato:

```bash
docker compose exec web python manage.py send_reminders --force
```

## Servizi

| Container | Ruolo |
|---|---|
| `db` | PostgreSQL 16 |
| `web` | l'app (gunicorn, porta 8000). All'avvio applica le migrazioni |
| `worker` | ogni giorno, dall'ora `REMINDER_HOUR`, manda i riepiloghi. Non manda mai due volte lo stesso giorno |
| `mailpit` | solo con `--profile test`, per catturare le mail |

Gli allegati stanno nel volume `media` (`/data/media`), il database nel volume `pgdata`: sono queste le due cose da includere nei backup.

## Backup e ripristino

I backup finiscono in `/data/backups` dentro i container. Di default quella cartella è un volume Docker; per metterla su una cartella del server, ad esempio una share del Synology montata in NFS, imposta nel `.env`:

```bash
BACKUP_PATH=/mnt/synology/syncora-backup     # la cartella deve appartenere all'utente 1000
```

Così i backup finiscono direttamente sul NAS e possono entrare anche nei job di Veeam.

Per fare un backup subito: dal pulsante in Impostazioni, oppure con `docker compose exec web python manage.py backup`.

**Ripristino** (sostituisce tutti i dati attuali; prima viene salvato un backup di sicurezza `_prerestore`):

```bash
docker compose stop web worker
docker compose run --rm web python manage.py restore                                    # elenco dei backup
docker compose run --rm web python manage.py restore syncora_AAAAMMGG-HHMMSS.tar.gz    # chiede di scrivere RIPRISTINA
docker compose up -d
```

L'archivio si può ripristinare anche su un altro server, con la stessa versione di Syncora o una più recente: le migrazioni aggiornano lo schema all'avvio.

## Configurazione

**Dalla pagina Impostazioni** (menu a sinistra, visibile solo ai super admin):
- **Generale**: nome dell'app, ente/ufficio (compare nei PDF) e indirizzo pubblico usato nei link delle mail.
- **Posta e promemoria**: qualsiasi server SMTP (Zimbra, Exchange, Microsoft 365, Gmail, relay interno), con STARTTLS, SSL o nessuna sicurezza, ora del riepilogo e giorni di preavviso. Il pulsante «Invia mail di prova» usa i valori del modulo prima di salvarli.
- **Utenti e ruoli**: ruoli per ufficio, attivazione e **reimpostazione della password degli utenti locali** (pulsante «Reimposta» su ogni riga o riquadro «Reimposta la password»: conferma, generatore di password, registro di audit). Gli utenti di Active Directory cambiano la password sul dominio.
- **LDAP / Active Directory**: attivazione, server (`ldap://` o `ldaps://`), STARTTLS, utente di servizio, base DN e filtro degli utenti (`(sAMAccountName=%(user)s)` per AD), attributi, gruppi. «Prova connessione» controlla passo per passo server, utente di servizio, OU e, se indichi un utente, che venga trovato e che la sua password funzioni.

**Dal file `.env`** restano il database, `SECRET_KEY`, gli host consentiti e il primo amministratore. Le variabili `EMAIL_*` e `LDAP_*` servono solo a precompilare le Impostazioni al primo avvio.

> `SECRET_KEY` serve anche a cifrare le password salvate nelle Impostazioni: se la cambi, dovrai reinserirle.

**Reverse proxy / HTTPS**: se c'è nginx, traefik o un ingress davanti, imposta `BEHIND_PROXY=1`, `SECURE_COOKIES=1` e `CSRF_TRUSTED_ORIGINS=https://bordo.dominio.it`.

**Diagnosi LDAP**: con `LDAP_LOG_LEVEL=DEBUG` nel `.env` i dettagli finiscono nei log del container `web`.

## Doppia autenticazione

Gli utenti locali possono attivarla da **Profilo → Sicurezza**: si inquadra il codice QR con un'app (Microsoft o Google
Authenticator, FreeOTP, Aegis, Bitwarden…) e da quel momento all'accesso serve anche il codice di 6 cifre.
Si ricevono 10 codici di recupero monouso. Se qualcuno perde telefono e codici, un super admin la toglie da
**Impostazioni → Utenti e ruoli**. Vale anche per `/admin/`. Gli utenti di dominio (LDAP) seguono le regole del dominio.

## Scadenze controllate in automatico

Per i **certificati SSL** e i **domini** in «Licenze e contratti» si può indicare un indirizzo da controllare
(`posta.ente.it`, `10.0.0.5:5001`, oppure il dominio `ente.it`). Ogni giorno, prima del riepilogo, il worker legge la scadenza
vera e aggiorna la voce: quando un certificato viene rinnovato la data cambia da sola e lo si vede nello storico.
Il pulsante «Controlla ora» lo fa subito.

- I certificati si leggono anche se sono interni o autofirmati; Syncora segnala se un browser non li considererebbe attendibili.
- Per i domini serve che il container possa uscire verso internet in HTTPS (RDAP, `rdap.org`) o sulla porta 43 (WHOIS).

## Lingua / Language

Syncora è in **italiano** e in **inglese** (il nome resta Syncora in tutte e due).

- La lingua predefinita dell'installazione si sceglie con `APP_LANGUAGE` nel `.env` (`it` o `en`, di default `it`).
- Ogni utente può sceglierne un'altra in **Profilo → Lingua**; anche le mail che riceve arrivano nella sua lingua.
- Le traduzioni stanno in `locale/<lingua>/LC_MESSAGES/django.po`; l'immagine Docker le compila da sola.

Per aggiungere o correggere testi:

```bash
python manage.py makemessages -l en --no-location --no-wrap --no-obsolete -i 'staticfiles/*'   # aggiorna il .po
# traduci le voci nuove nel .po, poi:
python manage.py compilemessages
```

*Syncora is available in Italian and English. Set `APP_LANGUAGE=en` in `.env` for an English installation; each user can also pick a language in Profile.*

## Aggiornare da una versione precedente

```bash
git pull                     # oppure: git checkout <ramo>
sudo docker compose up -d --build
```

Le migrazioni del database partono da sole all'avvio.

> **Tornare a una versione precedente dopo averne provata una più nuova**: prima riporta indietro il database, poi cambia ramo. Ad esempio, per tornare dalla 0.4 alla 0.3:
> ```bash
> sudo docker compose exec web python manage.py migrate core 0003
> git checkout main && sudo docker compose up -d --build
> ```
> I dati delle funzioni nuove (contratti, base di conoscenza, ecc.) vengono persi.

> **Da Faro a Syncora**: l'app ha cambiato nome e logo. Il progetto docker compose ora si chiama `syncora` (volumi `syncora_pgdata`, `syncora_media`, `syncora_backups`) e i valori predefiniti di database e utente PostgreSQL sono `syncora`. Per non perdere i dati hai due strade:
> - **tenere i volumi di prima**: aggiungi nel `.env` la riga `COMPOSE_PROJECT_NAME=faro` e lascia `POSTGRES_DB=faro` e `POSTGRES_USER=faro`, poi aggiorna come al solito; cambia solo il nome mostrato nell'app;
> - **partire pulito con i nuovi nomi**: sulla vecchia installazione fai un backup (Impostazioni → Backup, oppure `docker compose exec web python manage.py backup`), copia l'archivio `faro_….tar.gz` nella cartella dei backup di Syncora e ripristinalo con `manage.py restore`: gli archivi `faro_…` e `it-diary_…` restano validi.
>
> Il nome «Faro» salvato nelle Impostazioni diventa «Syncora» da solo; se l'avevi cambiato a mano resta il tuo. Nel `.env` aggiorna i valori che contenevano il vecchio nome (`SITE_NAME`, `ALLOWED_HOSTS`, `SITE_URL`, mittente delle mail, gruppi LDAP) solo se vuoi cambiarli anche lì. Su Kubernetes il manifest di esempio ora è `k8s/syncora.yaml`, con namespace e Secret `syncora`/`syncora-env`. Chi ha già attivato la doppia autenticazione continua a usare la voce «Faro» nell'app del telefono finché non la riattiva.

> **Da IT-Diary a Faro**: l'app ha cambiato nome. Il progetto docker compose ora si chiama `faro` (volumi `faro_pgdata`, `faro_media`, `faro_backups`), quindi un'installazione nuova parte vuota. Per portare i dati: sulla vecchia installazione fai un backup (Impostazioni → Backup, oppure `docker compose exec web python manage.py backup`), copia l'archivio `it-diary_….tar.gz` nella cartella dei backup di Faro e ripristinalo con `manage.py restore`: gli archivi con il vecchio nome restano validi. Il nome «IT-Diary» salvato nelle Impostazioni diventa «Faro» da solo; se l'avevi cambiato a mano resta il tuo. Nel `.env` aggiorna i valori che contenevano il vecchio nome (`ALLOWED_HOSTS`, `SITE_URL`, mittente delle mail, gruppi LDAP) solo se vuoi cambiarli anche lì.

> **Dalla 0.2 (Bordo) alla 0.3 (IT-Diary)**: il progetto docker compose ora si chiama `it-diary`, quindi parte con database e allegati nuovi e vuoti. Per tenere i dati della versione precedente, prima di aggiornare esporta il database dal vecchio container (`docker compose exec db pg_dump -U bordo bordo > backup.sql`) e reimportalo nel nuovo.

## Kubernetes

L'immagine è la stessa del compose. In `k8s/syncora.yaml` trovi un esempio completo: namespace, PVC per gli allegati, Job per le migrazioni, Deployment per web e worker, Service e Ingress.

L'app è pensata per girare così:
- è senza stato: sessioni e dati stanno su PostgreSQL, gli allegati sul volume;
- tutta la configurazione arriva da variabili d'ambiente, quindi dal Secret `syncora-env`;
- `/healthz` serve per le sonde readiness e liveness;
- su Kubernetes le migrazioni non partono all'avvio del pod (`RUN_MIGRATIONS=0`) ma dal Job dedicato;
- il worker va tenuto a 1 replica; in alternativa si sostituisce con un CronJob che lancia `python manage.py send_reminders`;
- con più repliche del web, il volume degli allegati deve essere ReadWriteMany (NFS su Synology, Longhorn, ecc.).

## Sviluppo in locale senza Docker

```bash
pip install -r requirements.txt     # python-ldap richiede libldap2-dev e libsasl2-dev
DEBUG=1 python manage.py migrate
DEBUG=1 python manage.py compilemessages      # traduzioni (serve gettext: apt install gettext)
DEBUG=1 python manage.py seed_demo
DEBUG=1 python manage.py runserver
DEBUG=1 python manage.py test core
```

Senza `DATABASE_URL` l'app usa SQLite, che va bene solo per lo sviluppo.

## Segnalare un problema o proporre una funzione

Dalla scheda **Issues** del repository GitHub: ci sono due moduli, in italiano e in inglese, uno per i problemi (passi, risultato atteso e ottenuto, screenshot, log del container, versione, tipo di installazione, browser e ruolo) e uno per le nuove funzioni. I modelli stanno in `.github/ISSUE_TEMPLATE/`.

## Struttura

```
config/settings.py      configurazione da variabili d'ambiente (LDAP, SMTP, DB)
core/models.py          Progetto, Attività, Diario, Documento, Profilo
core/views.py           pagine principali (progetti, attività, diario, impostazioni)
core/views_work.py      pagina attività, commenti, ore, carico di lavoro, report
core/views_contracts.py licenze e contratti, importazione .ics
core/views_suppliers.py rubrica fornitori
core/views_kb.py        base di conoscenza, import .docx, export PDF
core/views_meetings.py  riunioni e verbale
core/views_changes.py   registro delle modifiche
core/views_templates.py modelli di progetto
core/views_search.py    ricerca globale
core/roles.py           ruoli e permessi
core/offices.py         più uffici: ufficio corrente e filtro automatico dei dati
core/views_maintenance.py manutenzioni programmate
core/views_assets.py    inventario degli apparati ed esportazione CSV
core/views_licenses.py  licenze software: product key cifrate e installazioni
core/expiry_checks.py   controllo automatico delle scadenze di certificati SSL e domini
core/twofactor.py       doppia autenticazione (TOTP) e codici di recupero
core/views_users.py     utenti e ruoli, reimpostazione password
core/lang.py            lingua per utente
core/crono.py           importazione del cronoprogramma
core/views_crono.py     pagine dell'importazione del cronoprogramma
core/views_stats.py     statistiche (grafici SVG in core/charts.py)
core/backup.py          backup e ripristino
core/calendar_view.py   calendario, spostamento date e feed iCal
core/notifications.py   mail di assegnazione, sblocco, ricorrenze e riepilogo giornaliero
core/services.py        ricorrenze e dipendenze
core/audit.py           timeline con catena di impronte: audit.record (progetti), audit.log e
                        ChangeTracker (oggetti con AuditTrailMixin: contratti, fornitori, modifiche,
                        conoscenza, manutenzioni)
core/pdf.py             base comune dei PDF: font, palette, PdfDocument (intestazione, tabelle,
                        piè di pagina, margini) e pdf_response per il download
core/export.py          PDF certificato del registro di progetto
core/utils.py           strumenti condivisi: display_name, fmt_hours, MESI, normalize, sha256,
                        safe_next (redirect sicuri), filter_by_entity
core/ldap_backend.py    login LDAP configurato dalle Impostazioni e «Prova connessione»
core/mail.py            invio mail configurato dalle Impostazioni
core/importer.py        importazione Excel/CSV
core/templates/         HTML (pagine e mail)
core/static/core/       CSS (nessuna dipendenza esterna, funziona offline)
k8s/                    manifest Kubernetes di esempio
locale/                 traduzioni (inglese)
.github/ISSUE_TEMPLATE/ moduli per segnalare problemi e proporre funzioni
```

## Possibili passi successivi

- Unificare progetti e attività in un'unica «voce» con sotto-voci.
- Integrazione con GLPI (collegare ticket e progetti).
- Allegati su storage S3 (MinIO, Synology).

## Sostenere il progetto

Syncora è gratuito e lo resterà. Se ti è utile e vuoi contribuire, puoi:

- segnalare problemi e proporre funzioni (vedi «Segnalare un problema o proporre una funzione»);
- correggere o migliorare le traduzioni e il codice con una pull request;
- lasciare una ⭐ al repository, così altri uffici lo trovano più facilmente.

<!-- Qui andranno i link per le donazioni, quando saranno attivi. -->

## Licenza

Copyright © 2026 Filippo Monelli

Syncora è software libero: puoi usarlo, studiarlo, modificarlo e ridistribuirlo secondo i termini della **GNU Affero General Public License, versione 3** (AGPL-3.0), anche in ambito commerciale. Se distribuisci una versione modificata, o la offri ad altri come servizio in rete, devi rendere disponibile il codice sorgente delle tue modifiche con la stessa licenza.

Syncora è distribuito nella speranza che sia utile, ma SENZA ALCUNA GARANZIA. Il testo completo della licenza è nel file [`LICENSE`](LICENSE).

*Syncora is free software released under the GNU Affero General Public License v3.0 (AGPL-3.0).*
