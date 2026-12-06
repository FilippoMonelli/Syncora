import base64
import io
import re
import time
from datetime import timedelta
from unittest import skipUnless

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core import mail
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from openpyxl import Workbook

from .models import AuditEvent, ExportRecord, LogEntry, Project, SiteConfig, Task
from .notifications import send_daily_digests

User = get_user_model()


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class SyncoraTests(TestCase):
    def setUp(self):
        self.me = User.objects.create_user("filippo", "f@example.it", "pw-test-123", first_name="Filippo", last_name="Monelli")
        self.other = User.objects.create_user("mrossi", "m@example.it", "pw-test-123", first_name="Mario", last_name="Rossi")
        self.client.login(username="filippo", password="pw-test-123")
        self.today = timezone.localdate()

    def test_login_required(self):
        self.client.logout()
        r = self.client.get(reverse("dashboard"))
        self.assertEqual(r.status_code, 302)
        self.assertIn(reverse("login"), r["Location"])

    def test_healthz(self):
        self.client.logout()
        r = self.client.get("/healthz")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["status"], "ok")

    def test_create_project_notifies_owner(self):
        with self.captureOnCommitCallbacks(execute=True):
            r = self.client.post(reverse("project_create"), {
                "title": "Rinnovo firewall", "owner": self.other.pk, "status": "active", "priority": 2,
                "due_date": (self.today + timedelta(days=10)).isoformat(),
            })
        p = Project.objects.get(title="Rinnovo firewall")
        self.assertRedirects(r, p.get_absolute_url())
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("responsabile", mail.outbox[0].subject.lower())
        self.assertEqual(mail.outbox[0].to, ["m@example.it"])

    def test_task_assignment_mail_and_toggle(self):
        p = Project.objects.create(title="Migrazione AD", owner=self.me)
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse("task_add", args=[p.pk]), {"title": "Esportare GPO", "assignee": self.other.pk})
        t = Task.objects.get(title="Esportare GPO")
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("Esportare GPO", mail.outbox[0].subject)
        self.assertIn(self.other, p.members.all())
        # assegnarlo a se stessi non manda mail
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse("task_add", args=[p.pk]), {"title": "Mio", "assignee": self.me.pk})
        self.assertEqual(len(mail.outbox), 1)
        self.client.post(reverse("task_toggle", args=[t.pk]))
        t.refresh_from_db()
        self.assertEqual(t.status, Task.Status.DONE)
        self.assertIsNotNone(t.completed_at)

    def test_pages_render(self):
        p = Project.objects.create(title="Rete Borgonuovo", owner=self.me, area="Rete", due_date=self.today - timedelta(days=2), status="active")
        Task.objects.create(project=p, title="Cablaggio", assignee=self.me, due_date=self.today)
        LogEntry.objects.create(project=p, author=self.me, text="Sopralluogo fatto")
        for url in [reverse("dashboard"), reverse("project_list"), reverse("project_list") + "?view=board",
                    reverse("project_list") + "?status=overdue", p.get_absolute_url(), reverse("my_tasks"),
                    reverse("project_create"), reverse("project_edit", args=[p.pk]), reverse("import_projects"),
                    reverse("profile")]:
            r = self.client.get(url)
            self.assertEqual(r.status_code, 200, url)
        self.assertContains(self.client.get(reverse("dashboard")), "Rete Borgonuovo")

    def test_status_change_via_board(self):
        p = Project.objects.create(title="X", status="planned")
        r = self.client.post(reverse("project_set_status", args=[p.pk]), {"status": "active"}, HTTP_X_REQUESTED_WITH="fetch")
        self.assertEqual(r.json()["ok"], True)
        p.refresh_from_db()
        self.assertEqual(p.status, "active")
        self.assertTrue(p.events.filter(action="status").exists())

    def test_daily_digest_once_per_day(self):
        p = Project.objects.create(title="Backup Veeam", owner=self.other, due_date=self.today + timedelta(days=1), status="active")
        Task.objects.create(project=p, title="Rinnovo licenze", assignee=self.me, due_date=self.today - timedelta(days=1))
        self.assertEqual(send_daily_digests(), 2)
        self.assertEqual(send_daily_digests(), 0)  # già inviato oggi
        bodies = {m.to[0]: m.body for m in mail.outbox}
        self.assertIn("IN RITARDO", bodies["f@example.it"])
        self.assertIn("Backup Veeam", bodies["m@example.it"])

    def test_digest_respects_preferences(self):
        self.me.profile.daily_digest = False
        self.me.profile.save()
        p = Project.objects.create(title="P", status="active")
        Task.objects.create(project=p, title="T", assignee=self.me, due_date=self.today)
        self.assertEqual(send_daily_digests(), 0)

    def _xlsx(self, rows):
        wb = Workbook()
        ws = wb.active
        for r in rows:
            ws.append(r)
        buf = io.BytesIO()
        wb.save(buf)
        buf.seek(0)
        buf.name = "progetti.xlsx"
        return buf

    def test_import_excel(self):
        f = self._xlsx([
            ["Elenco progetti ufficio IT"],
            ["N.", "Progetto", "Assegnato a", "Scadenza", "Stato", "Ultimi aggiornamenti"],
            [1, "Migrazione file server", "Mario Rossi", "15/12/2026", "In corso", "Copiati 2 TB"],
            [2, "Certificati SSL", "Sconosciuto Tizio", None, "Completato", ""],
            [None, None, None, None, None, None],
        ])
        r = self.client.post(reverse("import_projects"), {"file": f})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Abbina le colonne")
        mapping = [h[2] for h in r.context["headers"]]
        self.assertEqual(mapping, ["code", "title", "owner", "due_date", "status", "update"])
        data = {"confirm": "1", "update_existing": "1"}
        data.update({f"col_{i}": m for i, m in enumerate(mapping)})
        r = self.client.post(reverse("import_projects"), data)
        self.assertEqual(r.context["result"]["created"], 2)
        self.assertEqual(r.context["result"]["unmatched"], ["Sconosciuto Tizio"])
        p = Project.objects.get(title="Migrazione file server")
        self.assertEqual(p.owner, self.other)
        self.assertEqual(p.due_date.isoformat(), "2026-12-15")
        self.assertEqual(p.status, "active")
        self.assertTrue(p.log_entries.filter(text="Copiati 2 TB").exists())
        self.assertTrue(p.events.filter(action="import").exists())
        self.assertEqual(Project.objects.get(title="Certificati SSL").status, "done")
        # reimportando non si duplica
        r = self.client.post(reverse("import_projects"), {"file": self._xlsx([
            ["N.", "Progetto", "Assegnato a"], [1, "Migrazione file server", "Mario Rossi"]])})
        data = {"confirm": "1", "update_existing": "1", "col_0": "code", "col_1": "title", "col_2": "owner"}
        r = self.client.post(reverse("import_projects"), data)
        self.assertEqual(r.context["result"]["updated"], 1)
        self.assertEqual(Project.objects.filter(title="Migrazione file server").count(), 1)

    def test_attachment_upload_and_download(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        import tempfile
        with self.settings(MEDIA_ROOT=tempfile.mkdtemp()):
            p = Project.objects.create(title="Doc")
            self.client.post(reverse("attachment_add", args=[p.pk]), {"file": SimpleUploadedFile("verbale.pdf", b"%PDF-1.4 test")})
            a = p.attachments.get()
            self.assertEqual(a.extension, "pdf")
            r = self.client.get(reverse("attachment_download", args=[a.pk]))
            self.assertEqual(r.status_code, 200)
            self.client.logout()
            self.assertEqual(self.client.get(reverse("attachment_download", args=[a.pk])).status_code, 302)


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class PlanningTests(TestCase):
    def setUp(self):
        self.me = User.objects.create_superuser("filippo", "f@example.it", "pw-test-123", first_name="Filippo")
        self.other = User.objects.create_user("mrossi", "m@example.it", "pw-test-123", first_name="Mario", last_name="Rossi")
        self.client.login(username="filippo", password="pw-test-123")
        self.today = timezone.localdate()

    def test_yearly_task_recurs_once(self):
        p = Project.objects.create(title="Licenze")
        t = Task.objects.create(project=p, title="Rinnovo antivirus", assignee=self.other,
                                due_date=self.today.replace(month=1, day=31), recurrence="yearly")
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse("task_toggle", args=[t.pk]))
        nxt = Task.objects.exclude(pk=t.pk).get(title="Rinnovo antivirus")
        self.assertEqual(nxt.due_date, t.due_date.replace(year=t.due_date.year + 1))
        self.assertEqual(nxt.status, "todo")
        self.assertEqual(nxt.recurrence, "yearly")
        self.assertTrue(any("Nuova scadenza" in m.subject for m in mail.outbox))
        # riaprire e richiudere non crea doppioni
        self.client.post(reverse("task_toggle", args=[t.pk]))
        self.client.post(reverse("task_toggle", args=[t.pk]))
        self.assertEqual(Task.objects.filter(title="Rinnovo antivirus").count(), 2)

    def test_monthly_end_of_month(self):
        from .models import add_months
        from datetime import date
        self.assertEqual(add_months(date(2026, 1, 31), 1), date(2026, 2, 28))
        self.assertEqual(add_months(date(2026, 11, 30), 3), date(2027, 2, 28))

    def test_recurring_project_copies_tasks(self):
        p = Project.objects.create(title="Verifica backup trimestrale", owner=self.me, status="active",
                                   start_date=self.today, due_date=self.today + timedelta(days=10), recurrence="quarterly")
        Task.objects.create(project=p, title="Test ripristino", due_date=self.today + timedelta(days=5), status="done")
        self.client.post(reverse("project_set_status", args=[p.pk]), {"status": "done"})
        new = Project.objects.exclude(pk=p.pk).get(title=p.title)
        self.assertEqual(new.status, "planned")
        self.assertEqual(new.tasks.get().status, "todo")
        self.assertEqual(new.previous_occurrence_id, p.pk)

    def test_dependency_waits_and_unblocks(self):
        a = Project.objects.create(title="Acquisto switch", owner=self.me, status="active")
        t = Task.objects.create(project=a, title="Ordine", assignee=self.me)
        r = self.client.post(reverse("project_create"), {
            "title": "Installazione switch", "owner": self.other.pk, "status": "planned", "priority": 2,
            "depends_on": [f"p:{a.pk}", f"t:{t.pk}"],
        })
        b = Project.objects.get(title="Installazione switch")
        self.assertEqual(b.status, "on_hold")
        self.assertTrue(b.waiting_dependencies)
        self.assertEqual(len(b.blockers()), 2)
        self.assertContains(self.client.get(b.get_absolute_url()), "In attesa di")
        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse("task_toggle", args=[t.pk]))
        b.refresh_from_db()
        self.assertEqual(b.status, "on_hold")  # manca ancora il progetto
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse("project_set_status", args=[a.pk]), {"status": "done"})
        b.refresh_from_db()
        self.assertEqual(b.status, "planned")
        self.assertFalse(b.waiting_dependencies)
        self.assertTrue(any(m.to == ["m@example.it"] and "Può partire" in m.subject for m in mail.outbox))
        self.assertTrue(b.events.filter(action="unblocked").exists())

    def test_dependency_cycle_rejected(self):
        a = Project.objects.create(title="A")
        b = Project.objects.create(title="B")
        b.depends_on_projects.add(a)
        r = self.client.post(reverse("project_edit", args=[a.pk]), {
            "title": "A", "status": "planned", "priority": 2, "depends_on": [f"p:{b.pk}"]})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "giro chiuso")

    def test_project_without_owner_or_due(self):
        r = self.client.post(reverse("project_create"), {"title": "Idea futura", "status": "planned", "priority": 1})
        p = Project.objects.get(title="Idea futura")
        self.assertIsNone(p.owner)
        self.assertIsNone(p.due_date)
        self.assertContains(self.client.get(reverse("project_list") + "?owner=none"), "Idea futura")


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class TimelineExportTests(TestCase):
    def setUp(self):
        self.me = User.objects.create_superuser("filippo", "f@example.it", "pw-test-123", first_name="Filippo", last_name="Monelli")
        self.client.login(username="filippo", password="pw-test-123")

    def _project(self):
        self.client.post(reverse("project_create"), {"title": "Firewall Comune", "status": "active", "priority": 3,
                                                       "owner": self.me.pk})
        p = Project.objects.get(title="Firewall Comune")
        self.client.post(reverse("task_add", args=[p.pk]), {"title": "Regole NAT"})
        self.client.post(reverse("log_add", args=[p.pk]), {"kind": "decision", "text": "Scelto OPNsense"})
        self.client.post(reverse("project_edit", args=[p.pk]), {"title": "Firewall Comune", "status": "active",
                                                                "priority": 2, "owner": self.me.pk})
        return p

    def test_events_chain_and_diff(self):
        p = self._project()
        actions = list(p.events.values_list("action", flat=True))
        self.assertEqual(actions, ["created", "task_created", "log_added", "updated"])
        upd = p.events.get(action="updated")
        self.assertEqual(upd.data["modifiche"][0]["campo"], "Priorità")
        ok, n, _, _ = AuditEvent.verify_chain(f"p{p.pk}")
        self.assertTrue(ok)
        self.assertEqual(n, 4)
        r = self.client.get(reverse("project_timeline", args=[p.pk]))
        self.assertContains(r, "Timeline integra")
        self.assertContains(r, "Scelto OPNsense")

    def test_events_immutable_and_tamper_detected(self):
        p = self._project()
        ev = p.events.first()
        with self.assertRaises(ValueError):
            ev.save()
        with self.assertRaises(ValueError):
            ev.delete()
        AuditEvent.objects.filter(pk=ev.pk).update(message="testo alterato")  # come una modifica diretta al DB
        ok, _, _, bad = AuditEvent.verify_chain(f"p{p.pk}")
        self.assertFalse(ok)
        self.assertEqual(bad.pk, ev.pk)
        self.assertContains(self.client.get(reverse("project_timeline", args=[p.pk])), "Timeline alterata")

    def test_deleted_diary_entry_stays_in_timeline(self):
        p = self._project()
        entry = p.log_entries.get()
        self.client.post(reverse("log_delete", args=[entry.pk]))
        self.assertFalse(p.log_entries.exists())
        self.assertTrue(p.events.filter(action="log_deleted", message__contains="Scelto OPNsense").exists())

    def test_export_pdf_and_verify(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        p = self._project()
        r = self.client.get(reverse("project_export", args=[p.pk]))
        self.assertEqual(r["Content-Type"], "application/pdf")
        pdf = r.content
        self.assertTrue(pdf.startswith(b"%PDF"))
        rec = ExportRecord.objects.get()
        self.assertEqual(len(rec.pdf_sha256), 64)
        self.assertTrue(p.events.filter(action="export").exists())
        r = self.client.post(reverse("verify_document"), {"file": SimpleUploadedFile("x.pdf", pdf)})
        self.assertContains(r, "Documento autentico")
        r = self.client.post(reverse("verify_document"), {"file": SimpleUploadedFile("x.pdf", pdf + b" ")})
        self.assertContains(r, "Nessuna corrispondenza")

    def test_deleted_project_keeps_events(self):
        p = self._project()
        pk = p.pk
        self.client.post(reverse("project_delete", args=[pk]))
        evs = AuditEvent.objects.filter(chain_key=f"p{pk}")
        self.assertEqual(evs.last().action, "deleted")
        self.assertTrue(AuditEvent.verify_chain(f"p{pk}")[0])


class SettingsTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser("admin", "a@example.it", "pw-test-123")
        self.user = User.objects.create_user("utente", "u@example.it", "pw-test-123")

    def test_only_superuser(self):
        self.client.login(username="utente", password="pw-test-123")
        self.assertEqual(self.client.get(reverse("site_settings")).status_code, 302)
        self.client.login(username="admin", password="pw-test-123")
        for s in ("generale", "posta", "ldap"):
            self.assertEqual(self.client.get(reverse("site_settings") + f"?sezione={s}").status_code, 200)

    def test_save_mail_settings_encrypts_password(self):
        self.client.login(username="admin", password="pw-test-123")
        r = self.client.post(reverse("site_settings"), {
            "section": "posta", "action": "save", "m-email_enabled": "on", "m-email_host": "smtp.ente.it",
            "m-email_port": 587, "m-email_security": "starttls", "m-email_user": "bordo",
            "m-email_password": "segreta", "m-email_from": "Bordo <bordo@ente.it>",
            "m-reminder_hour": 7, "m-reminder_days": 5})
        self.assertEqual(r.status_code, 302)
        cfg = SiteConfig.get()
        self.assertEqual(cfg.email_host, "smtp.ente.it")
        self.assertEqual(cfg.email_password, "segreta")
        self.assertNotIn("segreta", cfg.email_password_enc)
        # salvare di nuovo senza password non la cancella
        self.client.post(reverse("site_settings"), {
            "section": "posta", "action": "save", "m-email_enabled": "on", "m-email_host": "smtp.ente.it",
            "m-email_port": 587, "m-email_security": "starttls", "m-email_user": "bordo",
            "m-email_from": "", "m-reminder_hour": 7, "m-reminder_days": 5})
        self.assertEqual(SiteConfig.get().email_password, "segreta")

    def test_mail_backend_disabled_sends_nothing(self):
        from .mail import ConfigEmailBackend
        from django.core.mail import EmailMessage
        cfg = SiteConfig.get()
        cfg.email_enabled = False
        cfg.save()
        self.assertEqual(ConfigEmailBackend().send_messages([EmailMessage("x", "y", None, ["a@b.it"])]), 0)

    def test_ldap_enabled_requires_fields(self):
        self.client.login(username="admin", password="pw-test-123")
        r = self.client.post(reverse("site_settings"), {"section": "ldap", "action": "save", "l-ldap_enabled": "on",
                                                        "l-ldap_user_filter": "(uid=%(user)s)", "l-ldap_group_type": "ad",
                                                        "l-ldap_attr_first_name": "givenName", "l-ldap_attr_last_name": "sn",
                                                        "l-ldap_attr_email": "mail"})
        self.assertContains(r, "Necessario se LDAP è attivo")

    def test_local_login_works_with_ldap_disabled(self):
        self.assertTrue(self.client.login(username="utente", password="pw-test-123"))


class CalendarTests(TestCase):
    def setUp(self):
        self.me = User.objects.create_user("filippo", "f@example.it", "pw-test-123", first_name="Filippo")
        self.other = User.objects.create_user("mrossi", "m@example.it", "pw-test-123")
        self.client.login(username="filippo", password="pw-test-123")
        self.today = timezone.localdate()
        self.p = Project.objects.create(title="Rinnovo licenze", owner=self.me, status="active",
                                        start_date=self.today.replace(day=1), due_date=self.today.replace(day=20),
                                        recurrence="monthly")
        self.t = Task.objects.create(project=self.p, title="Chiedere preventivo", assignee=self.me,
                                     due_date=self.today.replace(day=10))
        self.t_other = Task.objects.create(project=self.p, title="Compito di Mario", assignee=self.other,
                                           due_date=self.today.replace(day=11))

    def test_month_view(self):
        r = self.client.get(reverse("calendar"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Chiedere preventivo")
        self.assertContains(r, "Rinnovo licenze")
        self.assertNotContains(r, "Compito di Mario")  # di default solo le mie cose
        r = self.client.get(reverse("calendar") + "?chi=tutti")
        self.assertContains(r, "Compito di Mario")

    def test_projected_recurrence_next_month(self):
        nxt = (self.today.replace(day=1) + timedelta(days=32)).strftime("%Y-%m")
        r = self.client.get(reverse("calendar") + f"?mese={nxt}")
        self.assertContains(r, "ev-project projected")

    def test_move_date_logs_event(self):
        new = self.today.replace(day=15)
        r = self.client.post(reverse("calendar_move"), {"item": f"t:{self.t.pk}:due_date", "date": new.isoformat()})
        self.assertTrue(r.json()["ok"])
        self.t.refresh_from_db()
        self.assertEqual(self.t.due_date, new)
        self.assertTrue(self.p.events.filter(action="task_updated", message__contains="spostata dal calendario").exists())
        bad = self.client.post(reverse("calendar_move"), {"item": f"p:{self.p.pk}:due_date",
                                                          "date": (self.p.start_date - timedelta(days=1)).isoformat()})
        self.assertEqual(bad.status_code, 400)

    def test_ics_feed(self):
        self.client.get(reverse("calendar"))
        from .models import Profile
        token = Profile.objects.get(user=self.me).calendar_token
        self.client.logout()
        r = self.client.get(reverse("calendar_feed", args=[token]))
        self.assertEqual(r.status_code, 200)
        body = r.content.decode()
        self.assertIn("BEGIN:VCALENDAR", body)
        self.assertIn("Chiedere preventivo", body)
        self.assertNotIn("Compito di Mario", body)
        self.assertIn("Compito di Mario", self.client.get(reverse("calendar_feed", args=[token]) + "?tutti=1").content.decode())
        self.assertTrue(all(len(line.encode()) <= 75 for line in body.split("\r\n")))
        self.assertEqual(self.client.get(reverse("calendar_feed", args=["sbagliato"])).status_code, 404)


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class WorkTests(TestCase):
    def setUp(self):
        self.me = User.objects.create_user("filippo", "f@example.it", "pw-test-123", first_name="Filippo", last_name="Monelli")
        self.andrea = User.objects.create_user("andrea.ferrari", "a@example.it", "pw-test-123", first_name="Andrea", last_name="Ferrari")
        self.client.login(username="filippo", password="pw-test-123")
        self.p = Project.objects.create(title="Rete", owner=self.me, status="active")
        self.t = Task.objects.create(project=self.p, title="Switch piano 2", assignee=self.me,
                                     due_date=timezone.localdate() + timedelta(days=2), estimated_hours=4)

    def test_task_page(self):
        r = self.client.get(reverse("task_detail", args=[self.t.pk]))
        self.assertContains(r, "Switch piano 2")
        self.assertContains(r, "andrea.ferrari")  # elenco per le menzioni

    def test_comment_with_mention_sends_mail(self):
        from .models import Comment
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse("comment_add", args=[self.t.pk]), {"text": "@andrea.ferrari puoi portare i cavi?"})
        self.assertEqual(Comment.objects.count(), 1)
        self.assertEqual([m.to for m in mail.outbox], [["a@example.it"]])
        self.assertIn("menzionato", mail.outbox[0].subject)
        self.assertTrue(self.p.events.filter(action="comment").exists())
        r = self.client.get(reverse("task_detail", args=[self.t.pk]))
        self.assertContains(r, '<span class="mention">@andrea.ferrari</span>')

    def test_mention_in_diary(self):
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse("log_add", args=[self.p.pk]), {"kind": "note", "text": "Sentito @Andrea.Ferrari"})
        self.assertEqual(len(mail.outbox), 1)

    def test_time_entries(self):
        from .models import TimeEntry
        self.client.post(reverse("time_add", args=[self.t.pk]), {"date": timezone.localdate().isoformat(), "hours": "1.5", "note": "config"})
        self.client.post(reverse("time_add", args=[self.t.pk]), {"date": (timezone.localdate() + timedelta(days=3)).isoformat(), "hours": "2"})
        self.assertEqual(TimeEntry.objects.count(), 1)  # nel futuro no
        r = self.client.get(reverse("task_detail", args=[self.t.pk]))
        self.assertContains(r, "1 h 30")
        self.assertContains(self.client.get(self.p.get_absolute_url()), "1 h 30")
        r = self.client.get(reverse("hours") + "?formato=csv")
        self.assertIn("Switch piano 2", r.content.decode())
        # gli altri non possono cancellare le mie ore
        self.client.logout(); self.client.login(username="andrea.ferrari", password="pw-test-123")
        e = TimeEntry.objects.get()
        self.assertEqual(self.client.post(reverse("time_delete", args=[e.pk])).status_code, 403)
        # e non vedono le mie ore nel registro
        self.assertNotContains(self.client.get(reverse("hours") + "?chi=tutti"), "Switch piano 2")

    def test_workload(self):
        Task.objects.create(project=self.p, title="Senza nessuno")
        r = self.client.get(reverse("workload"))
        self.assertContains(r, "Filippo Monelli")
        self.assertContains(r, "Senza nessuno")
        self.assertContains(r, "4 h")  # stima della settimana


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class TemplateTests(TestCase):
    def setUp(self):
        self.me = User.objects.create_user("filippo", "f@example.it", "pw-test-123")
        self.sara = User.objects.create_user("sara", "s@example.it", "pw-test-123")
        self.client.login(username="filippo", password="pw-test-123")

    def test_create_template_and_use(self):
        from .models import ProjectTemplate
        r = self.client.post(reverse("template_create"), {
            "name": "Nuova postazione", "area": "Postazioni", "priority": 2, "duration_days": 10, "recurrence": "",
            "description": "", "t-TOTAL_FORMS": 3, "t-INITIAL_FORMS": 0, "t-MIN_NUM_FORMS": 0, "t-MAX_NUM_FORMS": 1000,
            "t-0-title": "Preparare PC", "t-0-offset_days": 2, "t-0-assignee": self.sara.pk, "t-0-estimated_hours": "1.5",
            "t-1-title": "Consegna e test", "t-1-offset_days": 5, "t-1-after_previous": "on",
            "t-2-title": "",
        })
        self.assertEqual(r.status_code, 302)
        tpl = ProjectTemplate.objects.get()
        self.assertEqual([t.title for t in tpl.tasks.all()], ["Preparare PC", "Consegna e test"])
        start = timezone.localdate()
        with self.captureOnCommitCallbacks(execute=True):
            r = self.client.post(reverse("template_use", args=[tpl.pk]), {
                "title": "Postazione Anagrafe", "start_date": start.isoformat(), "owner": self.me.pk, "area": "Postazioni"})
        p = Project.objects.get(title="Postazione Anagrafe")
        self.assertEqual(p.due_date, start + timedelta(days=10))
        t1, t2 = p.tasks.order_by("id")
        self.assertEqual(t1.due_date, start + timedelta(days=2))
        self.assertEqual(t1.assignee, self.sara)
        self.assertEqual(list(t2.depends_on_tasks.all()), [t1])
        self.assertTrue(any(m.to == ["s@example.it"] for m in mail.outbox))

    def test_save_project_as_template(self):
        from .models import ProjectTemplate
        start = timezone.localdate()
        p = Project.objects.create(title="Migrazione server", start_date=start, due_date=start + timedelta(days=20))
        Task.objects.create(project=p, title="Backup", due_date=start + timedelta(days=1), assignee=self.sara)
        self.client.post(reverse("template_from_project", args=[p.pk]))
        tpl = ProjectTemplate.objects.get()
        self.assertEqual(tpl.duration_days, 20)
        self.assertEqual(tpl.tasks.get().offset_days, 1)
        for url in [reverse("template_list"), reverse("template_edit", args=[tpl.pk]), reverse("template_use", args=[tpl.pk])]:
            self.assertEqual(self.client.get(url).status_code, 200)


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class ContractTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser("filippo", "f@example.it", "pw-test-123")
        self.client.login(username="filippo", password="pw-test-123")
        self.today = timezone.localdate()

    def _c(self, **kw):
        from .models import Contract
        d = dict(name="Veeam Backup", kind="license", end_date=self.today + timedelta(days=30), notice_days=60, owner=self.admin)
        d.update(kw)
        return Contract.objects.create(**d)

    def test_states_and_list(self):
        a = self._c()
        b = self._c(name="Dominio ente.it", kind="domain", end_date=self.today + timedelta(days=200))
        c = self._c(name="Certificato vecchio", kind="certificate", end_date=self.today - timedelta(days=3))
        self.assertEqual((a.state, b.state, c.state), ("expiring", "ok", "expired"))
        r = self.client.get(reverse("contract_list"))
        self.assertContains(r, "Veeam Backup")
        self.assertContains(r, "Certificato vecchio")
        self.assertNotContains(r, "Dominio ente.it")  # non ancora da guardare
        self.assertEqual(r.context["stats"]["expired"], 1)

    def test_renew(self):
        from .models import Contract
        a = self._c(cost=1200)
        r = self.client.post(reverse("contract_renew", args=[a.pk]), {"end_date": (a.end_date + timedelta(days=365)).isoformat(), "cost": "1300"})
        a.refresh_from_db()
        self.assertEqual(a.status, "renewed")
        new = a.renewed_to
        self.assertEqual(new.cost, 1300)
        self.assertEqual(new.state, "ok")
        self.assertContains(self.client.get(new.get_absolute_url()), "Periodo precedente")

    def test_renewal_project(self):
        a = self._c()
        self.client.post(reverse("contract_project", args=[a.pk]))
        a.refresh_from_db()
        self.assertEqual(a.renewal_project.title, "Rinnovo Veeam Backup")
        self.assertEqual(a.renewal_project.due_date, a.end_date - timedelta(days=7))

    def test_digest_and_calendar_include_contracts(self):
        from .notifications import send_daily_digests
        self._c()
        self.assertEqual(send_daily_digests(), 1)
        self.assertIn("LICENZE E CONTRATTI", mail.outbox[0].body)
        r = self.client.get(reverse("calendar") + "?mese=" + (self.today + timedelta(days=30)).strftime("%Y-%m"))
        self.assertContains(r, "ev-contract")

    def test_import_ics_from_zimbra(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from .models import Contract
        y = self.today.year
        ics = (
            "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:Zimbra-Calendar-Provider\r\n"
            "BEGIN:VEVENT\r\nUID:1\r\nSUMMARY:Scadenza licenze Veeam\r\nDTSTART;VALUE=DATE:%d0315\r\n"
            "DESCRIPTION:Rinnovo 2 macchine\\, contattare commerciale\r\nEND:VEVENT\r\n"
            "BEGIN:VEVENT\r\nUID:2\r\nSUMMARY:Rinnovo certificato wildcard\r\nDTSTART;TZID=Europe/Rome:%d0101T090000\r\n"
            "RRULE:FREQ=YEARLY\r\nEND:VEVENT\r\n"
            "BEGIN:VEVENT\r\nUID:3\r\nSUMMARY:Vecchia scadenza\r\nDTSTART;VALUE=DATE:%d0101\r\nEND:VEVENT\r\n"
            "END:VCALENDAR\r\n" % (y + 1, y - 3, y - 3)
        ).encode()
        r = self.client.post(reverse("contract_import"), {"file": SimpleUploadedFile("cal.ics", ics)})
        rows = r.context["rows"]
        self.assertEqual(len(rows), 3)
        by = {x["title"]: x for x in rows}
        self.assertEqual(by["Scadenza licenze Veeam"]["kind"], "license")
        self.assertIn("contattare commerciale", by["Scadenza licenze Veeam"]["notes"])
        self.assertEqual(by["Rinnovo certificato wildcard"]["kind"], "certificate")
        self.assertGreaterEqual(by["Rinnovo certificato wildcard"]["date"], self.today - timedelta(days=30))  # prossima occorrenza
        self.assertFalse(by["Vecchia scadenza"]["selected"])
        data = {"confirm": "1", "notice_days": "45", "me_owner": "1"}
        for i, x in enumerate(rows):
            if x["selected"]:
                data[f"sel_{i}"] = "1"
                data[f"name_{i}"] = x["title"]
                data[f"kind_{i}"] = x["kind"]
        self.client.post(reverse("contract_import"), data)
        self.assertEqual(Contract.objects.count(), 2)
        self.assertEqual(Contract.objects.first().notice_days, 45)

    def test_suppliers(self):
        from .models import Supplier
        r = self.client.post(reverse("supplier_create"), {
            "name": "Acme Srl", "category": "Software", "support_phone": "0123 000000", "active": "on",
            "c-TOTAL_FORMS": 2, "c-INITIAL_FORMS": 0, "c-MIN_NUM_FORMS": 0, "c-MAX_NUM_FORMS": 1000,
            "c-0-name": "Mario Bianchi", "c-0-role": "tecnico", "c-0-email": "m@acme.it"})
        s = Supplier.objects.get()
        self.assertEqual(s.contacts.get().name, "Mario Bianchi")
        self._c(supplier=s)
        self._c(name="Altro", vendor="Beta Spa")
        r = self.client.get(s.get_absolute_url())
        self.assertContains(r, "Veeam Backup")
        self.assertContains(r, "0123 000000")
        self.client.post(reverse("supplier_link_vendors"))
        self.assertTrue(Supplier.objects.filter(name="Beta Spa").exists())
        self.assertEqual(self.client.get(reverse("supplier_list")).status_code, 200)


def _docx_with_links():
    """Documento simile a quelli esportati da Google Documenti: titoli, testo, elenchi e collegamenti."""
    import io
    from docx import Document
    from docx.opc.constants import RELATIONSHIP_TYPE as RT
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    def add_link(par, text, url):
        r_id = par.part.relate_to(url, RT.HYPERLINK, is_external=True)
        h = OxmlElement("w:hyperlink")
        h.set(qn("r:id"), r_id)
        r = OxmlElement("w:r")
        t = OxmlElement("w:t")
        t.text = text
        r.append(t)
        h.append(r)
        par._p.append(h)

    d = Document()
    d.add_paragraph("Raccolta procedure IT", style="Title")
    d.add_paragraph("Documento interno dell'ufficio.")
    d.add_heading("Posta", level=1)
    d.add_heading("Creare una casella Zimbra", level=2)
    d.add_paragraph("Entrare nella console di amministrazione.")
    d.add_paragraph("Account → Nuovo", style="List Number")
    d.add_paragraph("Impostare la quota", style="List Number")
    d.add_heading("Dettagli", level=3)
    p = d.add_paragraph("Guida ufficiale: ")
    add_link(p, "wiki Zimbra", "https://wiki.zimbra.com/")
    d.add_heading("Rete", level=1)
    p = d.add_paragraph()
    add_link(p, "Console OPNsense", "https://192.168.0.1/")
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


class KnowledgeBaseTests(TestCase):
    def setUp(self):
        self.me = User.objects.create_user("filippo", "f@example.it", "pw-test-123", first_name="Filippo")
        self.client.login(username="filippo", password="pw-test-123")

    def test_bulk_delete_articles(self):
        from .models import Article
        sez = Article.objects.create(title="Sezione", kind="section")
        a = Article.objects.create(title="A", parent=sez)
        b = Article.objects.create(title="B", parent=a)
        c = Article.objects.create(title="C", parent=b)
        other = Article.objects.create(title="Altra")
        r = self.client.get(reverse("kb_index"))
        self.assertContains(r, 'data-cascade')
        # elimino Sezione, A e B: C sale in cima (non resta nessun antenato)
        self.client.post(reverse("kb_bulk_delete"), {"ids": [sez.pk, a.pk, b.pk]})
        self.assertEqual(set(Article.objects.values_list("title", flat=True)), {"C", "Altra"})
        c.refresh_from_db()
        self.assertIsNone(c.parent)
        # elimino solo la voce di mezzo: la figlia sale al nonno
        x = Article.objects.create(title="X", parent=other)
        y = Article.objects.create(title="Y", parent=x)
        self.client.post(reverse("kb_bulk_delete"), {"ids": [x.pk]})
        y.refresh_from_db()
        self.assertEqual(y.parent, other)

    def test_article_markdown_and_versions(self):
        from .models import Article
        self.client.post(reverse("article_create"), {"title": "Backup Veeam", "kind": "procedure", "order": 0,
                                                     "body": "1. Aprire la console\n2. **Verificare** i job\n- [ ] controllo\n\n<script>alert(1)</script>"})
        a = Article.objects.get()
        r = self.client.get(a.get_absolute_url())
        self.assertContains(r, "<strong>Verificare</strong>")
        self.assertNotContains(r, "<script>alert(1)</script>")
        self.assertContains(r, 'class="chk"')
        self.client.post(reverse("article_edit", args=[a.pk]), {"title": "Backup Veeam", "kind": "procedure", "order": 0, "body": "Nuovo testo"})
        self.assertEqual(a.revisions.count(), 1)
        rev = a.revisions.get()
        self.client.post(reverse("article_restore", args=[a.pk, rev.pk]))
        a.refresh_from_db()
        self.assertIn("Aprire la console", a.body)
        r = self.client.get(reverse("kb_index") + "?q=console")
        self.assertContains(r, "Backup Veeam")

    def test_tree_and_no_cycles(self):
        from .models import Article
        root = Article.objects.create(title="Server", kind="section")
        child = Article.objects.create(title="DC01", kind="note", parent=root)
        r = self.client.post(reverse("article_edit", args=[root.pk]), {"title": "Server", "kind": "section", "order": 0, "parent": child.pk})
        self.assertEqual(r.status_code, 200)  # una sezione non può finire dentro un suo figlio
        self.assertContains(self.client.get(reverse("kb_index")), "DC01")

    def test_import_docx_and_pdf(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from .models import Article
        r = self.client.post(reverse("kb_import"), {"file": SimpleUploadedFile("procedure.docx", _docx_with_links())})
        self.assertEqual(r.context["split"], 2)
        r = self.client.post(reverse("kb_import"), {"replan": "1", "split": "2", "links_items": "1"})
        self.r_plan = r
        titles = [n["title"] for n in r.context["plan"]]
        self.assertIn("Posta", titles)
        self.client.post(reverse("kb_import"), {"confirm": "1", "split": "2", "links_items": "1", "container_title": "Procedure IT"})
        container = Article.objects.get(title="Procedure IT")
        proc = Article.objects.get(title="Creare una casella Zimbra")
        self.assertEqual(proc.kind, "procedure")
        self.assertEqual(proc.parent.title, "Posta")
        self.assertIn("1. Account → Nuovo", proc.body)
        self.assertEqual(self.r_plan.context["doc_title"], "Raccolta procedure IT")
        self.assertIn("[wiki Zimbra](https://wiki.zimbra.com/)", proc.body)
        self.assertIn("## Dettagli", proc.body)
        link = Article.objects.get(title="Console OPNsense")
        self.assertEqual((link.kind, link.url), ("link", "https://192.168.0.1/"))
        r = self.client.get(reverse("kb_export", args=[container.pk]))
        self.assertTrue(r.content.startswith(b"%PDF"))
        r = self.client.get(reverse("kb_export", args=[proc.pk]))
        self.assertTrue(r.content.startswith(b"%PDF"))
        r = self.client.get(reverse("kb_export_all"))
        self.assertTrue(r.content.startswith(b"%PDF"))


def _docx_with_index():
    """Come i documenti di Google: un indice di collegamenti interni a segnalibri che non coincidono,
    una procedura che inizia con una riga in grassetto, un'immagine e un collegamento tra procedure."""
    import base64
    import io
    from docx import Document
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    def run(text, bold=False):
        r = OxmlElement("w:r")
        if bold:
            rpr = OxmlElement("w:rPr")
            rpr.append(OxmlElement("w:b"))
            r.append(rpr)
        t = OxmlElement("w:t")
        t.text = text
        t.set(qn("xml:space"), "preserve")
        r.append(t)
        return r

    def anchor(par, text, name):
        h = OxmlElement("w:hyperlink")
        h.set(qn("w:anchor"), name)
        h.append(run(text))
        par._p.append(h)

    def bookmark(par, name):
        b = OxmlElement("w:bookmarkStart")
        b.set(qn("w:id"), str(abs(hash(name)) % 10000))
        b.set(qn("w:name"), name)
        par._p.insert(0, b)

    png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
    d = Document()
    d.add_paragraph("PROCEDURE OPERATIVE", style="Title")
    d.add_heading("APPLICATIVI", level=1)
    for text, name in [("Zimbra", "a1"), ("Veeam", "a2"), ("Firma digitale", "a3"), ("Stampanti", "a4"), ("Dismissione PC", "a5")]:
        anchor(d.add_heading("", level=2), text, name)
    d.add_heading("APPLICATIVI", level=1)
    h = d.add_heading("Zimbra", level=2); bookmark(h, "_x1")
    d.add_paragraph("Aprire la console.", style="List Bullet")
    d.add_paragraph("Account", style="List Bullet 2")
    p = d.add_paragraph("Per i backup vedere ")
    anchor(p, "VEEAM", "a2")
    h = d.add_heading("Veeam - Backup", level=2); bookmark(h, "_x2")
    d.add_paragraph("Controllare i job ogni mattina.")
    d.add_heading("Firma digitale", level=2)
    p = d.add_paragraph("Schermata del lettore:")
    p.add_run().add_picture(io.BytesIO(png))
    d.add_heading("SERVIZI", level=1)
    h = d.add_heading("Stampanti", level=2); bookmark(h, "a4")
    d.add_paragraph("Installare il driver.")
    p = d.add_paragraph(style="List Bullet"); p._p.append(run("DISMISSIONE PC:", bold=True))
    d.add_paragraph("Cancellare il disco.", style="List Bullet 2")
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


class KnowledgeBaseIndexImportTests(TestCase):
    def setUp(self):
        self.me = User.objects.create_user("filippo", "f@example.it", "pw-test-123", first_name="Filippo")
        self.client.login(username="filippo", password="pw-test-123")

    def test_index_links_become_procedures(self):
        import pathlib
        import tempfile

        from django.core.files.uploadedfile import SimpleUploadedFile

        from .models import Article, ArticleImage
        with tempfile.TemporaryDirectory() as media, self.settings(MEDIA_ROOT=pathlib.Path(media)):
            r = self.client.post(reverse("kb_import"), {"file": SimpleUploadedFile("uvd.docx", _docx_with_index())})
            self.assertEqual(r.context["index_entries"], 5)
            self.assertEqual(r.context["matched"], 5)
            self.assertEqual(r.context["warnings"], [])
            self.client.post(reverse("kb_import"), {"confirm": "1", "split": "2", "links_items": "1", "container_title": "UVD"})
            container = Article.objects.get(title="UVD")
            titles = set(Article.objects.values_list("title", flat=True))
            for t in ["Zimbra", "Veeam", "Firma digitale", "Stampanti", "Dismissione PC", "APPLICATIVI", "SERVIZI"]:
                self.assertIn(t, titles)
            zimbra = Article.objects.get(title="Zimbra")
            self.assertEqual(zimbra.kind, "procedure")
            self.assertEqual(zimbra.parent.title, "APPLICATIVI")
            self.assertIn("- Aprire la console.\n   - Account", zimbra.body)
            veeam = Article.objects.get(title="Veeam")
            self.assertIn(f"[VEEAM]({veeam.get_absolute_url()})", zimbra.body)
            self.assertIn("Controllare i job", veeam.body)
            stamp = Article.objects.get(title="Stampanti")
            self.assertNotIn("Cancellare", stamp.body)
            dism = Article.objects.get(title="Dismissione PC")
            self.assertIn("Cancellare il disco", dism.body)
            self.assertNotIn("PROCEDURE OPERATIVE", "".join(Article.objects.values_list("body", flat=True)))
            img = ArticleImage.objects.get()
            firma = Article.objects.get(title="Firma digitale")
            self.assertIn(f"![]({img.get_absolute_url()})", firma.body)
            r = self.client.get(img.get_absolute_url())
            self.assertEqual(r["Content-Type"], "image/png")
            r = self.client.get(firma.get_absolute_url())
            self.assertContains(r, f'src="{img.get_absolute_url()}"')
            r = self.client.get(reverse("kb_export", args=[container.pk]))
            self.assertTrue(r.content.startswith(b"%PDF"))
            # eliminazione della radice con tutte le voci contenute (figlie, nipoti…) e le immagini
            path = pathlib.Path(img.file.path)
            other = Article.objects.create(title="Altra voce")
            r = self.client.get(container.get_absolute_url())
            self.assertEqual(r.context["n_descendants"], Article.objects.count() - 2)
            with self.captureOnCommitCallbacks(execute=True):
                self.client.post(reverse("article_delete", args=[container.pk]), {"with_children": "1"})
            self.assertEqual(list(Article.objects.all()), [other])
            self.assertFalse(ArticleImage.objects.exists())
            self.assertFalse(path.exists())


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class MeetingTests(TestCase):
    def setUp(self):
        self.me = User.objects.create_user("filippo", "f@example.it", "pw-test-123", first_name="Filippo")
        self.sara = User.objects.create_user("sara", "s@example.it", "pw-test-123", first_name="Sara")
        self.client.login(username="filippo", password="pw-test-123")
        today = timezone.localdate()
        self.late = Project.objects.create(title="Firewall", status="active", due_date=today - timedelta(days=3))
        self.soon = Project.objects.create(title="Centralino", status="active", due_date=today + timedelta(days=5))

    def test_full_meeting(self):
        from .models import Meeting
        r = self.client.get(reverse("meeting_create"))
        self.assertContains(r, "Firewall")
        self.assertContains(r, "Centralino")
        cands = {c[1][3]: c[0] for g in r.context["groups"] for c in g[2]}
        start = (timezone.localtime() + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M")
        r = self.client.post(reverse("meeting_create"), {
            "title": "Riunione settimanale", "starts_at": start, "attendees": [self.me.pk, self.sara.pk],
            f"cand_{cands['Firewall']}": "1", "free": "Ferie di dicembre"})
        m = Meeting.objects.get()
        self.assertEqual([i.title for i in m.items.all()], ["Firewall", "Ferie di dicembre"])
        fw = m.items.get(title="Firewall")
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse("meeting_action", args=[m.pk, fw.pk]), {"title": "Chiamare il fornitore", "assignee": self.sara.pk})
        self.assertTrue(self.late.tasks.filter(title="Chiamare il fornitore", assignee=self.sara).exists())
        self.assertTrue(any(x.to == ["s@example.it"] for x in mail.outbox))
        mail.outbox.clear()
        self.client.post(reverse("meeting_close", args=[m.pk]), {f"notes_{fw.pk}": "Si rimanda a gennaio", "send": "1", "notes": ""})
        m.refresh_from_db()
        self.assertEqual(m.status, "held")
        self.assertTrue(self.late.log_entries.filter(kind="decision", text__contains="Si rimanda a gennaio").exists())
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].attachments[0][2], "application/pdf")
        self.assertTrue(self.client.get(reverse("meeting_pdf", args=[m.pk])).content.startswith(b"%PDF"))
        self.assertContains(self.client.get(reverse("calendar") + "?mese=" + timezone.localtime(m.starts_at).strftime("%Y-%m")), "ev-meeting")


class ChangeLogTests(TestCase):
    def setUp(self):
        self.me = User.objects.create_user("filippo", "f@example.it", "pw-test-123")
        self.client.login(username="filippo", password="pw-test-123")

    def test_change_record(self):
        from .models import ChangeRecord
        p = Project.objects.create(title="Rete Valverde")
        r = self.client.post(reverse("change_create"), {
            "performed_at": timezone.localtime().strftime("%Y-%m-%dT%H:%M"), "system": "OPNsense", "kind": "config",
            "title": "Aperta porta 443 verso il reverse proxy", "impact": "low", "outcome": "ok",
            "performed_by": self.me.pk, "project": p.pk, "rollback": "Disattivare la regola NAT 12"})
        c = ChangeRecord.objects.get()
        self.assertRedirects(r, c.get_absolute_url())
        self.assertContains(self.client.get(reverse("change_list") + "?sistema=OPNsense"), "Aperta porta 443")
        self.assertContains(self.client.get(p.get_absolute_url()), "OPNsense: Aperta porta 443")


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class ReportTests(TestCase):
    def setUp(self):
        self.me = User.objects.create_superuser("filippo", "f@example.it", "pw-test-123", first_name="Filippo")
        self.client.login(username="filippo", password="pw-test-123")

    def test_report_page_pdf_and_auto_send(self):
        from .models import ReportLog, SiteConfig, TimeEntry
        from .report import send_previous_month_if_due
        today = timezone.localdate()
        p = Project.objects.create(title="Fatto", owner=self.me, status="done", due_date=today)
        t = Task.objects.create(project=p, title="A", status="done", assignee=self.me)
        TimeEntry.objects.create(task=t, user=self.me, date=today, hours=2)
        sel = today.strftime("%Y-%m")
        r = self.client.get(reverse("monthly_report") + f"?mese={sel}")
        self.assertContains(r, "Fatto")
        self.assertTrue(self.client.get(reverse("monthly_report") + f"?mese={sel}&formato=pdf").content.startswith(b"%PDF"))
        self.client.post(reverse("monthly_report") + f"?mese={sel}", {"to": "capo@ente.it"})
        self.assertEqual(mail.outbox[-1].to, ["capo@ente.it"])
        cfg = SiteConfig.get()
        cfg.report_enabled, cfg.report_recipients = True, "capo@ente.it, segreteria@ente.it"
        cfg.save()
        first = timezone.localtime().replace(day=1, hour=9)
        self.assertTrue(send_previous_month_if_due(first))
        self.assertFalse(send_previous_month_if_due(first))  # una volta sola
        self.assertEqual(ReportLog.objects.count(), 1)
        self.assertFalse(send_previous_month_if_due(first.replace(day=15)))


class RoleAndSearchTests(TestCase):
    def setUp(self):
        from .models import Contract, Supplier
        self.boss = User.objects.create_user("capo", "c@example.it", "pw-test-123")
        self.boss.profile.role = "manager"; self.boss.profile.save()
        self.tech = User.objects.create_user("tecnico", "t@example.it", "pw-test-123")
        self.other = User.objects.create_user("altro", "o@example.it", "pw-test-123")
        self.adm = User.objects.create_user("segreteria", "s@example.it", "pw-test-123")
        self.adm.profile.role = "admin_staff"; self.adm.profile.save()
        self.mine = Project.objects.create(title="Switch Borgonuovo", owner=self.tech, description="cablaggio firewall")
        self.theirs = Project.objects.create(title="Firewall Valverde", owner=self.other)
        Contract.objects.create(name="Licenza firewall", end_date=timezone.localdate() + timedelta(days=100))
        Supplier.objects.create(name="Firewall Srl")

    def login(self, u):
        self.client.logout()
        self.client.login(username=u.username, password="pw-test-123")

    def test_admin_staff_sees_only_admin_section(self):
        self.login(self.adm)
        self.assertRedirects(self.client.get(reverse("dashboard")), reverse("contract_list"))
        self.assertEqual(self.client.get(reverse("project_list")).status_code, 403)
        self.assertEqual(self.client.get(reverse("kb_index")).status_code, 403)
        self.assertEqual(self.client.get(reverse("contract_create")).status_code, 200)
        self.assertEqual(self.client.get(reverse("supplier_list")).status_code, 200)
        r = self.client.get(reverse("contract_list"))
        self.assertNotContains(r, "Base di conoscenza")
        r = self.client.get(reverse("search") + "?q=firewall")
        labels = [g["label"] for g in r.context["groups"]]
        self.assertEqual(labels, ["Licenze e contratti", "Fornitori"])

    def test_technician_edits_only_own_projects(self):
        self.login(self.tech)
        self.assertEqual(self.client.get(reverse("project_edit", args=[self.mine.pk])).status_code, 200)
        self.assertEqual(self.client.get(reverse("project_edit", args=[self.theirs.pk])).status_code, 403)
        r = self.client.get(self.theirs.get_absolute_url())
        self.assertContains(r, "sola lettura")
        self.assertEqual(self.client.post(reverse("task_add", args=[self.theirs.pk]), {"title": "x"}).status_code, 403)
        self.assertEqual(self.client.get(reverse("contract_create")).status_code, 403)  # contratti in sola lettura
        self.assertEqual(self.client.get(reverse("contract_list")).status_code, 200)
        self.assertEqual(self.client.get(reverse("monthly_report")).status_code, 403)
        r = self.client.get(reverse("search") + "?q=firewall")
        labels = [g["label"] for g in r.context["groups"]]
        self.assertIn("Progetti", labels)
        self.assertIn("Licenze e contratti", labels)
        # le parole devono esserci tutte
        r = self.client.get(reverse("search") + "?q=cablaggio firewall")
        self.assertEqual([i["title"] for i in r.context["groups"][0]["items"]], ["Switch Borgonuovo"])
        self.assertContains(r, "<mark>")

    def test_bulk_delete_projects(self):
        self.login(self.tech)
        r = self.client.get(reverse("project_list"))
        self.assertContains(r, 'data-bulk-all')
        r = self.client.post(reverse("project_bulk_delete"),
                             {"ids": [self.mine.pk, self.theirs.pk], "next": reverse("project_list") + "?status=all"})
        self.assertRedirects(r, reverse("project_list") + "?status=all", fetch_redirect_response=False)
        self.assertFalse(Project.objects.filter(pk=self.mine.pk).exists())
        self.assertTrue(Project.objects.filter(pk=self.theirs.pk).exists())  # non è suo: resta
        r = self.client.post(reverse("project_bulk_delete"), {"ids": [self.theirs.pk], "next": "https://esempio.it/"})
        self.assertRedirects(r, reverse("project_list"), fetch_redirect_response=False)
        self.login(self.boss)
        self.client.post(reverse("project_bulk_delete"), {"ids": [self.theirs.pk]})
        self.assertFalse(Project.objects.filter(pk=self.theirs.pk).exists())
        from .models import AuditEvent
        self.assertTrue(AuditEvent.objects.filter(action="deleted", message__contains="eliminazione multipla").exists())

    def test_manager_and_users_admin(self):
        self.login(self.boss)
        self.assertEqual(self.client.get(reverse("project_edit", args=[self.theirs.pk])).status_code, 200)
        self.assertEqual(self.client.get(reverse("monthly_report")).status_code, 200)
        self.assertEqual(self.client.get(reverse("users_admin")).status_code, 302)  # solo super admin
        su = User.objects.create_superuser("root", "r@example.it", "pw-test-123")
        self.login(su)
        from .models import Membership
        from .offices import default_office
        office = default_office()
        self.client.post(reverse("users_admin"), {"action": "save", f"seen_{self.tech.pk}": "1", f"active_{self.tech.pk}": "1",
                                                  f"role_{self.tech.pk}_{office.pk}": "admin_staff"})
        self.assertEqual(Membership.objects.get(user=self.tech, office=office).role, "admin_staff")
        self.client.post(reverse("users_admin"), {"action": "create", "username": "nuovo", "role": "technician",
                                                  "password": "Passw0rd-lunga!"})
        self.assertTrue(self.client.login(username="nuovo", password="Passw0rd-lunga!"))


class BackupTests(TestCase):
    def setUp(self):
        import tempfile
        self.tmp = tempfile.mkdtemp()
        self.env = override_settings(MEDIA_ROOT=self.tmp + "/media")
        self.env.enable()
        import os
        os.environ["BACKUP_DIR"] = self.tmp + "/backups"
        self.su = User.objects.create_superuser("root", "r@example.it", "pw-test-123")
        self.client.login(username="root", password="pw-test-123")

    def tearDown(self):
        import os, shutil
        self.env.disable()
        os.environ.pop("BACKUP_DIR", None)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_backup_page_run_download_retention(self):
        from unittest import mock
        from .backup import list_backups
        from .models import BackupLog, SiteConfig
        fake = mock.patch("core.backup._dump_database", side_effect=self._fake_dump)
        with fake:
            self.assertEqual(self.client.get(reverse("backup_admin")).status_code, 200)
            self.client.post(reverse("backup_admin"), {"action": "run"})
            self.assertEqual(BackupLog.objects.filter(ok=True).count(), 1)
            name = list_backups()[0].name
            r = self.client.get(reverse("backup_download", args=[name]))
            self.assertEqual(r.status_code, 200)
            self.assertEqual(self.client.get(reverse("backup_download", args=["passwd"])).status_code, 404)
            self.assertEqual(self.client.get("/impostazioni/backup/..%2F..%2Fsettings.py").status_code, 404)
            cfg = SiteConfig.get(); cfg.backup_keep = 2; cfg.save()
            import time
            for _ in range(3):
                time.sleep(1.05)
                self.client.post(reverse("backup_admin"), {"action": "run"})
            self.assertEqual(len(list_backups()), 2)
            self.assertTrue(name.startswith("syncora_"))

    def test_archives_with_previous_names_are_still_listed(self):
        from .backup import NAME_RE
        for name in ("syncora_20261206-020000.tar.gz", "faro_20261201-020000.tar.gz",
                     "it-diary_20261101-020000_manual.tar.gz"):
            self.assertTrue(NAME_RE.match(name), name)
        self.assertFalse(NAME_RE.match("altro_20261201-020000.tar.gz"))

    def test_failure_sends_mail_and_nightly_once(self):
        from unittest import mock
        from django.core import mail
        from .backup import run_nightly_if_due
        from .models import BackupLog
        with self.settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend"), \
                mock.patch("core.backup._dump_database", side_effect=RuntimeError("disco pieno")):
            e = run_nightly_if_due(timezone.localtime().replace(hour=3))
            self.assertFalse(e.ok)
            self.assertIn("NON riuscito", mail.outbox[0].subject)
        with mock.patch("core.backup._dump_database", side_effect=self._fake_dump):
            self.assertTrue(run_nightly_if_due(timezone.localtime().replace(hour=3)).ok)
            self.assertIsNone(run_nightly_if_due(timezone.localtime().replace(hour=4)))  # già fatto oggi
            self.assertIsNone(run_nightly_if_due(timezone.localtime().replace(hour=1)))  # troppo presto

    def test_tecnico_cannot_access(self):
        u = User.objects.create_user("t", "t@example.it", "pw-test-123")
        self.client.logout(); self.client.login(username="t", password="pw-test-123")
        self.assertEqual(self.client.get(reverse("backup_admin")).status_code, 302)

    @staticmethod
    def _fake_dump(workdir):
        p = workdir / "database.sql"
        p.write_text("-- dump di prova\n")
        return p, "postgresql"


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class OfficeTests(TestCase):
    def setUp(self):
        from .models import Contract, Membership, Office
        from .offices import use_office
        self.it, _ = Office.objects.get_or_create(name="Ufficio IT")
        self.lp = Office.objects.create(name="Lavori pubblici", order=1)
        self.a = User.objects.create_user("anna", "a@example.it", "pw-test-123")
        self.b = User.objects.create_user("bruno", "b@example.it", "pw-test-123")
        self.both = User.objects.create_user("carla", "c@example.it", "pw-test-123")
        Membership.objects.create(user=self.a, office=self.it, role="technician")
        Membership.objects.create(user=self.b, office=self.lp, role="manager")
        Membership.objects.create(user=self.both, office=self.it, role="admin_staff")
        Membership.objects.create(user=self.both, office=self.lp, role="manager")
        with use_office(self.it):
            self.p_it = Project.objects.create(title="Rete IT", owner=self.a)
            Contract.objects.create(name="Licenza IT", end_date=timezone.localdate() + timedelta(days=10))
        with use_office(self.lp):
            self.p_lp = Project.objects.create(title="Asfaltatura via Roma", owner=self.b)
            Task.objects.create(project=self.p_lp, title="Sopralluogo strada", assignee=self.b)

    def login(self, u):
        self.client.logout()
        self.client.login(username=u.username, password="pw-test-123")

    def test_isolation(self):
        self.login(self.a)
        r = self.client.get(reverse("project_list") + "?status=all")
        self.assertContains(r, "Rete IT")
        self.assertNotContains(r, "Asfaltatura")
        self.assertEqual(self.client.get(self.p_lp.get_absolute_url()).status_code, 404)
        self.assertNotContains(self.client.get(reverse("search") + "?q=sopralluogo"), "Sopralluogo strada")
        # non può passare a un ufficio di cui non fa parte
        self.client.post(reverse("set_office", args=[self.lp.pk]))
        self.assertNotContains(self.client.get(reverse("project_list") + "?status=all"), "Asfaltatura")
        self.assertNotContains(self.client.get(reverse("dashboard")), "office-switch")

    def test_new_objects_go_to_current_office(self):
        self.login(self.b)
        self.client.post(reverse("project_create"), {"title": "Rotonda", "status": "planned", "priority": 2})
        self.assertEqual(Project.all_objects.get(title="Rotonda").office, self.lp)

    def test_switch_and_role_per_office(self):
        self.login(self.both)
        # nell'ufficio IT è amministrativa: niente progetti
        self.client.post(reverse("set_office", args=[self.it.pk]))
        self.assertRedirects(self.client.get(reverse("dashboard")), reverse("contract_list"))
        self.assertContains(self.client.get(reverse("contract_list")), "Licenza IT")
        # nei Lavori pubblici è responsabile
        self.client.post(reverse("set_office", args=[self.lp.pk]))
        r = self.client.get(reverse("dashboard"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "office-switch")
        self.assertNotContains(self.client.get(reverse("contract_list") + "?mostra=tutti"), "Licenza IT")
        self.assertContains(self.client.get(reverse("project_list") + "?status=all"), "Asfaltatura")

    def test_users_admin_per_office_roles_and_offices_page(self):
        from .models import Membership
        su = User.objects.create_superuser("root", "r@example.it", "pw-test-123")
        self.login(su)
        self.assertContains(self.client.get(reverse("users_admin")), "Lavori pubblici")
        self.client.post(reverse("users_admin"), {"action": "save", f"seen_{self.a.pk}": "1", f"active_{self.a.pk}": "1",
                                                  f"role_{self.a.pk}_{self.it.pk}": "manager", f"role_{self.a.pk}_{self.lp.pk}": "technician"})
        self.assertEqual(Membership.objects.get(user=self.a, office=self.it).role, "manager")
        self.assertTrue(Membership.objects.filter(user=self.a, office=self.lp).exists())
        self.client.post(reverse("offices_admin"), {"action": "add_office", "name": "Segreteria"})
        self.client.post(reverse("offices_admin"), {"action": "add_entities", "entities": "Comune di Prova\nUnione"})
        from .models import Entity, Office
        self.assertTrue(Office.objects.filter(name="Segreteria").exists())
        self.assertEqual(Entity.objects.count(), 2)

    def test_report_per_office_and_feed(self):
        from .models import Profile, ReportLog, SiteConfig
        from .report import send_previous_month_if_due
        cfg = SiteConfig.get(); cfg.report_enabled = True; cfg.report_recipients = "capo@ente.it"; cfg.save()
        self.lp.report_recipients = "lavori@ente.it"; self.lp.save()
        self.assertTrue(send_previous_month_if_due(timezone.localtime().replace(day=1)))
        self.assertEqual(sorted(m.to[0] for m in mail.outbox), ["capo@ente.it", "lavori@ente.it"])
        self.assertEqual(ReportLog.objects.count(), 2)
        # feed: carla vede le scadenze di entrambi gli uffici (dove ha accesso)
        self.login(self.both)
        self.client.get(reverse("calendar"))
        token = Profile.objects.get(user=self.both).calendar_token
        body = self.client.get(reverse("calendar_feed", args=[token]) + "?tutti=1").content.decode()
        self.assertIn("Licenza IT", body)


class EntityTests(TestCase):
    def setUp(self):
        from .models import Entity
        self.me = User.objects.create_superuser("filippo", "f@example.it", "pw-test-123")
        self.client.login(username="filippo", password="pw-test-123")
        self.a = Entity.objects.create(name="Comune A", short="A")
        self.b = Entity.objects.create(name="Comune B")

    def test_entities_on_project_filter_and_hours(self):
        from .models import TimeEntry
        self.client.post(reverse("project_create"), {"title": "Wi-Fi biblioteche", "status": "active", "priority": 2,
                                                     "entities": [self.a.pk, self.b.pk]})
        self.client.post(reverse("project_create"), {"title": "Solo A", "status": "active", "priority": 2, "entities": [self.a.pk]})
        p = Project.objects.get(title="Wi-Fi biblioteche")
        self.assertEqual(p.entities.count(), 2)
        r = self.client.get(reverse("project_list") + f"?ente={self.b.pk}")
        self.assertContains(r, "Wi-Fi biblioteche")
        self.assertNotContains(r, "Solo A")
        t = Task.objects.create(project=p, title="AP")
        TimeEntry.objects.create(task=t, user=self.me, hours=4)
        r = self.client.get(reverse("hours"))
        self.assertEqual(r.context["per_entity"], [("Comune A", "2 h"), ("Comune B", "2 h")])
        r = self.client.get(reverse("monthly_report") + "?formato=pdf")
        self.assertTrue(r.content.startswith(b"%PDF"))


class StatsTests(TestCase):
    def test_stats_page(self):
        from .models import Entity, TimeEntry
        su = User.objects.create_superuser("root", "r@example.it", "pw-test-123")
        tech = User.objects.create_user("t", "t@example.it", "pw-test-123")
        e = Entity.objects.create(name="Comune A")
        today = timezone.localdate()
        p = Project.objects.create(title="P", status="done", due_date=today + timedelta(days=1), start_date=today - timedelta(days=10))
        p.entities.add(e)
        t = Task.objects.create(project=p, title="T", status="done", assignee=su)
        TimeEntry.objects.create(task=t, user=su, hours=3)
        self.client.login(username="root", password="pw-test-123")
        r = self.client.get(reverse("stats"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "100%")  # completato in tempo
        self.assertContains(r, "<svg")
        self.assertContains(r, "Comune A")
        self.assertEqual(self.client.get(reverse("stats") + f"?mesi=24&ente={e.pk}").status_code, 200)
        self.client.logout(); self.client.login(username="t", password="pw-test-123")
        self.assertEqual(self.client.get(reverse("stats")).status_code, 403)


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class MaintenanceTests(TestCase):
    def setUp(self):
        self.me = User.objects.create_user("filippo", "f@example.it", "pw-test-123")
        self.client.login(username="filippo", password="pw-test-123")
        self.today = timezone.localdate()

    def test_plan_run_and_next_due(self):
        from .models import ChangeRecord, MaintenancePlan
        due = self.today - timedelta(days=3)
        r = self.client.post(reverse("maintenance_create"), {
            "name": "Prova di ripristino backup", "system": "Veeam", "recurrence": "monthly", "next_due": due.isoformat(),
            "owner": self.me.pk, "notice_days": 3, "checklist": "Job della notte OK\nRipristino file di prova", "active": "on"})
        plan = MaintenancePlan.objects.get()
        self.assertEqual(plan.state, "late")
        self.assertContains(self.client.get(reverse("maintenance_list")), "Prova di ripristino backup")
        # il calendario del mese della scadenza (a inizio mese "oggi − 3" cade nel mese precedente)
        self.assertContains(self.client.get(reverse("calendar") + f"?mese={due:%Y-%m}"), "ev-maintenance")
        from .notifications import build_digest
        self.assertEqual(len(build_digest(self.me)["maintenances"]), 1)
        self.client.post(plan.get_absolute_url(), {"performed_at": self.today.isoformat(), "outcome": "issues",
                                                   "notes": "Un file non leggibile", "chk_0": "1", "log_change": "1"})
        plan.refresh_from_db()
        run = plan.runs.get()
        self.assertEqual(run.results, [{"item": "Job della notte OK", "done": True}, {"item": "Ripristino file di prova", "done": False}])
        self.assertGreater(plan.next_due, self.today)
        self.assertEqual(plan.state, "ok")
        self.assertTrue(ChangeRecord.objects.filter(title__contains="Prova di ripristino").exists())
        old = plan.next_due
        self.client.post(reverse("maintenance_skip", args=[plan.pk]), {"reason": "ferie"})
        plan.refresh_from_db()
        self.assertGreater(plan.next_due, old)
        self.assertContains(self.client.get(reverse("search") + "?q=ripristino"), "Manutenzioni")
        from .report import build_pdf, collect
        self.assertEqual(len(collect(self.today.year, self.today.month)["maint_runs"]), 1)
        self.assertTrue(build_pdf(self.today.year, self.today.month)[0].startswith(b"%PDF"))


def _crono_xlsx():
    """Cronoprogramma con tre fogli (periodi), etichette di area su più righe e note su più righe."""
    import io
    from datetime import datetime

    from openpyxl import Workbook
    wb = Workbook()
    sheets = {
        "Ottobre": [
            ["", "", "Referente", "Data", "NOTE"],
            ["SICUREZZA", "CSIRT Regione", "Paolo", "fine anno", "compilato questionario"],
            ["GDPR", "", "", "", "attesa risposta"],
            [],
            ["VALVERDE", "Wifi servizi sociali", "Fede", "novembre", "chiesto preventivo"],
            ["", "Vecchio progetto", "", "", "da chiudere"],
        ],
        "Novembre": [
            ["", "", "Referente", "Data", "NOTE"],
            ["SICUREZZA", "CSIRT Regione ", "Paolo", "fine anno", "compilato questionario"],
            ["GDPR", "", "", "", "risposta arrivata"],
            [],
            ["VALVERDE", "Wifi servizi sociali", "Fede", "novembre", "chiesto preventivo"],
        ],
        "Dicembre 2026": [
            ["", "", "Referente", "Data", "NOTE"],
            ["SICUREZZA", "CSIRT Regione", "Paolo", datetime(2026, 12, 31), "risposta arrivata"],
            ["GDPR", "", "", "", "sistemare gli IP"],
            [],
            ["VALVERDE", "Wifi servizi sociali", "Fede", "2027", "arrivato preventivo"],
            [],
            ["UNIONE", "Nuovo dominio", "Marco", "", ""],
        ],
    }
    first = True
    for name, rows in sheets.items():
        ws = wb.active if first else wb.create_sheet()
        ws.title = name
        first = False
        ws.append([])
        for r in rows:
            ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


class CronoprogrammaImportTests(TestCase):
    def setUp(self):
        self.me = User.objects.create_user("filippo", "f@example.it", "pw-test-123", first_name="Filippo")
        self.paolo = User.objects.create_user("pverdi", "r@example.it", "pw", first_name="Paolo")
        self.fede = User.objects.create_user("fconti", "a@example.it", "pw", first_name="Federica")
        self.client.login(username="filippo", password="pw-test-123")

    def test_import(self):
        import pathlib
        import tempfile
        from datetime import date

        from django.core.files.uploadedfile import SimpleUploadedFile

        from .models import Entity, LogEntry
        Entity.objects.create(name="Valverde")
        with tempfile.TemporaryDirectory() as media, self.settings(MEDIA_ROOT=pathlib.Path(media)):
            r = self.client.post(reverse("import_projects"), {"file": SimpleUploadedFile("crono.xlsx", _crono_xlsx())})
            self.assertRedirects(r, reverse("import_crono"))
            r = self.client.get(reverse("import_crono"))
            self.assertEqual(r.context["ci"], 2)
            self.assertEqual(len(r.context["plan"].get("projects")), 3)
            self.assertEqual(r.context["closed_count"], 1)
            persons = {p["name"]: p["user"] for p in r.context["persons"]}
            self.assertEqual(persons, {"Paolo": self.paolo, "Fede": self.fede, "Marco": None})
            areas = {a["label"]: a for a in r.context["areas"]}
            self.assertEqual(set(areas), {"SICUREZZA / GDPR", "VALVERDE", "UNIONE"})
            self.assertEqual(areas["UNIONE"]["value"], "new")
            post = {"confirm": "1", "sheet": "2", "history": "1", "closed": "1", "update_existing": "1"}
            for p in r.context["persons"]:
                post[f"person_{p['i']}"] = str(p["user"].pk) if p["user"] else ""
            for a in r.context["areas"]:
                post[f"area_{a['i']}"] = a["value"]
                post[f"area_name_{a['i']}"] = a["name"]
            r = self.client.post(reverse("import_crono") + "?closed=1", post)
            self.assertRedirects(r, reverse("project_list"))
        csirt = Project.objects.get(title="CSIRT Regione")
        self.assertEqual((csirt.owner, csirt.area, csirt.due_date), (self.paolo, "SICUREZZA / GDPR", date(2026, 12, 31)))
        logs = list(LogEntry.objects.filter(project=csirt).order_by("created_at"))
        self.assertEqual(len(logs), 3)  # ottobre, novembre (solo la riga nuova), dicembre
        self.assertIn("attesa risposta", logs[0].text)
        self.assertNotIn("compilato questionario", logs[1].text)
        self.assertEqual(logs[2].created_at.date(), date(2026, 12, 1))
        wifi = Project.objects.get(title="Wifi servizi sociali")
        self.assertEqual(wifi.owner, self.fede)
        self.assertEqual(list(wifi.entities.values_list("name", flat=True)), ["Valverde"])
        self.assertEqual(wifi.due_date, date(2027, 12, 31))
        self.assertEqual(wifi.start_date, date(2026, 10, 1))
        dom = Project.objects.get(title="Nuovo dominio")
        self.assertEqual(list(dom.entities.values_list("name", flat=True)), ["Unione"])
        self.assertIn("Marco", dom.description)
        old = Project.objects.get(title="Vecchio progetto")
        self.assertEqual(old.status, "done")
        # una seconda importazione aggiorna senza duplicare il diario
        with tempfile.TemporaryDirectory() as media, self.settings(MEDIA_ROOT=pathlib.Path(media)):
            self.client.post(reverse("import_projects"), {"file": SimpleUploadedFile("crono.xlsx", _crono_xlsx())})
            self.client.post(reverse("import_crono"), {"confirm": "1", "update_existing": "1"})
        self.assertEqual(Project.objects.filter(title="CSIRT Regione").count(), 1)
        self.assertEqual(LogEntry.objects.filter(project=csirt).count(), 3)

    def test_import_single_sheet(self):
        import pathlib
        import tempfile

        from django.core.files.uploadedfile import SimpleUploadedFile

        from .models import LogEntry
        with tempfile.TemporaryDirectory() as media, self.settings(MEDIA_ROOT=pathlib.Path(media)):
            self.client.post(reverse("import_projects"), {"file": SimpleUploadedFile("crono.xlsx", _crono_xlsx())})
            r = self.client.get(reverse("import_crono") + "?sheet=1&history=0")
            self.assertEqual(r.context["closed_count"], 0)
            self.assertTrue(all(p.first_seen is None for p in r.context["plan"]["projects"]))
            self.client.post(reverse("import_crono"), {"confirm": "1", "sheet": "1", "history": "0", "update_existing": "1"})
        csirt = Project.objects.get(title="CSIRT Regione")
        self.assertIsNone(csirt.start_date)
        logs = list(LogEntry.objects.filter(project=csirt))
        self.assertEqual(len(logs), 1)  # solo le note del foglio scelto, tutte
        self.assertIn("compilato questionario", logs[0].text)
        self.assertFalse(Project.objects.filter(title="Vecchio progetto", status="done").exists())


class ThemeAndPasswordResetTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser("admin", "a@example.it", "pw-test-123")
        self.user = User.objects.create_user("utente", "u@example.it", "pw-test-123")

    def test_theme_saved_per_user(self):
        from .models import Profile
        self.client.login(username="utente", password="pw-test-123")
        r = self.client.get(reverse("calendar"))
        self.assertContains(r, 'data-theme-pref="auto"')
        r = self.client.post(reverse("set_theme"), {"theme": "dark"}, HTTP_X_REQUESTED_WITH="fetch")
        self.assertEqual(r.json(), {"theme": "dark"})
        self.assertEqual(Profile.objects.get(user=self.user).theme, "dark")
        self.assertContains(self.client.get(reverse("calendar")), 'data-theme="dark"')
        # senza JavaScript si torna alla pagina di partenza
        r = self.client.post(reverse("set_theme"), {"theme": "light", "next": "/calendario/"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(Profile.objects.get(user=self.user).theme, "light")
        self.assertEqual(self.client.post(reverse("set_theme"), {"theme": "viola"}).status_code, 400)
        r = self.client.post(reverse("set_theme"), {"theme": "auto", "next": "https://esempio.it/"})
        self.assertEqual(r.url, reverse("profile"))
        # l'altro utente non è toccato
        self.client.login(username="admin", password="pw-test-123")
        self.assertContains(self.client.get(reverse("profile")), 'data-theme-pref="auto"')

    def test_theme_from_profile_form(self):
        from .models import Profile
        self.client.login(username="utente", password="pw-test-123")
        self.client.post(reverse("profile"), {"theme": "dark", "notify_email": "on"})
        self.assertEqual(Profile.objects.get(user=self.user).theme, "dark")

    def test_admin_resets_local_password(self):
        self.client.login(username="admin", password="pw-test-123")
        r = self.client.get(reverse("users_admin"))
        self.assertContains(r, "Reimposta la password di")
        url = reverse("user_set_password", args=[self.user.pk])
        self.client.post(url, {"password": "Nuova-Pass-2026", "password2": "Diversa-2026"})
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("pw-test-123"))
        self.client.post(url, {"password": "Nuova-Pass-2026", "password2": "Nuova-Pass-2026"})
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("Nuova-Pass-2026"))

    def test_no_reset_for_directory_users(self):
        ldap = User.objects.create_user("dominio")
        ldap.set_unusable_password()
        ldap.save()
        self.client.login(username="admin", password="pw-test-123")
        self.client.post(reverse("user_set_password", args=[ldap.pk]), {"password": "Nuova-Pass-2026", "password2": "Nuova-Pass-2026"})
        ldap.refresh_from_db()
        self.assertFalse(ldap.has_usable_password())

    def test_only_superuser_can_reset(self):
        self.client.login(username="utente", password="pw-test-123")
        self.client.post(reverse("user_set_password", args=[self.admin.pk]), {"password": "Nuova-Pass-2026", "password2": "Nuova-Pass-2026"})
        self.admin.refresh_from_db()
        self.assertTrue(self.admin.check_password("pw-test-123"))


class RefactoringRegressionTests(TestCase):
    """Comportamenti condivisi introdotti dal riordino del codice (utils, audit, pdf)."""

    def setUp(self):
        self.admin = User.objects.create_superuser("admin", "a@example.it", "pw-test-123", first_name="Ada", last_name="Rossi")
        self.client.login(username="admin", password="pw-test-123")

    def test_next_redirects_stay_on_site(self):
        p = Project.objects.create(title="Prova")
        t = Task.objects.create(project=p, title="Compito")
        for url, data in [
            (reverse("project_set_status", args=[p.pk]), {"status": "active"}),
            (reverse("task_toggle", args=[t.pk]), {}),
            (reverse("set_theme"), {"theme": "dark"}),
            (reverse("time_add", args=[t.pk]), {"date": timezone.localdate().isoformat(), "hours": "1"}),
        ]:
            for evil in ("https://esempio.it/", "//esempio.it/", "/\\esempio.it/"):
                r = self.client.post(url, {**data, "next": evil})
                self.assertEqual(r.status_code, 302, url)
                self.assertFalse(r.url.startswith(("http", "//", "/\\")), f"{url} → {r.url}")
        r = self.client.post(reverse("project_set_status", args=[p.pk]), {"status": "planned", "next": "/progetti/?x=1"})
        self.assertEqual(r.url, "/progetti/?x=1")

    def test_set_office_rejects_external_next(self):
        from .models import Office
        o = Office.objects.first() or Office.objects.create(name="Ufficio IT")
        r = self.client.post(reverse("set_office", args=[o.pk]), {"next": "//esempio.it"})
        self.assertEqual(r.url, "/")

    def test_object_timeline_keeps_chain_and_label(self):
        from . import audit
        from .models import ChangeRecord, Contract
        c = Contract.objects.create(name="Antivirus", end_date=timezone.localdate())
        ev = audit.log(c, self.admin, "created", "Registrato")
        self.assertEqual((ev.chain_key, ev.project_label, ev.project), (f"c{c.pk}", "Contratto: Antivirus", None))
        self.assertEqual(list(c.audit_events()), [ev])
        p = Project.objects.create(title="Firewall")
        ch = ChangeRecord.objects.create(system="OPNsense", title="Regola 443", project=p)
        ev = audit.log(ch, self.admin, "change", "Aperta porta")
        self.assertEqual((ev.chain_key, ev.project_label, ev.project), (f"m{ch.pk}", "Modifica: OPNsense", p))

    def test_change_tracker(self):
        from . import audit
        from .models import Supplier
        s = Supplier(name="Acme")
        tracker = audit.ChangeTracker(s, ["name", "phone"])
        self.assertTrue(tracker.is_new)
        s.save()
        self.assertEqual(tracker.changes(s), [])
        tracker = audit.ChangeTracker(s, ["name", "phone"])
        s.phone = "0123 456"
        s.save()
        changes = tracker.log_update(s, self.admin)
        self.assertEqual(changes, [{"campo": "Telefono", "prima": "—", "dopo": "0123 456"}])
        self.assertIn("Telefono: — → 0123 456", s.audit_events()[0].message)

    def test_utils(self):
        from decimal import Decimal

        from .utils import display_name, fmt_hours, name_from_row, normalize
        self.assertEqual(display_name(self.admin), "Ada Rossi")
        self.assertEqual(display_name(None), "—")
        self.assertEqual(display_name(None, "sistema"), "sistema")
        self.assertEqual(name_from_row({"user__first_name": "", "user__last_name": "", "user__username": "mrossi"}, "user"), "mrossi")
        self.assertEqual(name_from_row({}, "assignee", "Non assegnate"), "Non assegnate")
        self.assertEqual((fmt_hours(Decimal("2.5")), fmt_hours(3), fmt_hours(None)), ("2 h 30", "3 h", "0 h"))
        self.assertEqual(normalize("  Data   d'Inizio – Più "), "data d inizio piu")

    def test_pdf_downloads(self):
        p = Project.objects.create(title="Rete / VPN: fase 1")
        r = self.client.get(reverse("project_export", args=[p.pk]))
        self.assertEqual(r["Content-Type"], "application/pdf")
        self.assertRegex(r["Content-Disposition"], r'^attachment; filename="registro_Rete___VPN__fase_1_\d+\.pdf"$')
        self.assertTrue(r.content.startswith(b"%PDF"))


@skipUnless((settings.BASE_DIR / "locale/en/LC_MESSAGES/django.mo").exists(), "traduzioni non compilate (manage.py compilemessages)")
class LanguageTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_superuser("lingua", "lingua@example.com", "pw-lingua-1")
        self.client.force_login(self.user)

    def test_default_is_italian(self):
        r = self.client.get(reverse("dashboard"))
        self.assertContains(r, "Panoramica")
        self.assertEqual(r["Content-Language"], "it")

    def test_user_can_switch_to_english_and_name_stays_syncora(self):
        from .models import Profile
        prof, _ = Profile.objects.get_or_create(user=self.user)
        prof.language = "en"
        prof.save()
        r = self.client.get(reverse("dashboard"))
        self.assertContains(r, "Overview")
        self.assertContains(r, "Sign out")
        self.assertNotContains(r, "Panoramica")
        self.assertContains(r, "Syncora")
        self.assertEqual(r["Content-Language"], "en")

    @override_settings(LANGUAGE_CODE="en")
    def test_installation_default_language(self):
        r = self.client.get(reverse("dashboard"))
        self.assertContains(r, "Overview")

    def test_mail_goes_out_in_recipient_language(self):
        from .models import Profile
        from .notifications import notify_task_assigned
        other = User.objects.create_user("eng", "eng@example.com", "pw-eng-1")
        Profile.objects.update_or_create(user=other, defaults={"language": "en"})
        p = Project.objects.create(title="Prova", owner=self.user)
        t = Task.objects.create(project=p, title="Controllo", assignee=other)
        mail.outbox.clear()
        notify_task_assigned(t, by_user=self.user)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("New task: Controllo", mail.outbox[0].subject)


class AssetTests(TestCase):
    def setUp(self):
        from .models import Asset, Contract
        self.boss = User.objects.create_user("capo", "c@example.it", "pw-test-123")
        self.boss.profile.role = "manager"; self.boss.profile.save()
        self.adm = User.objects.create_user("segreteria", "s@example.it", "pw-test-123")
        self.adm.profile.role = "admin_staff"; self.adm.profile.save()
        self.client.login(username="capo", password="pw-test-123")
        self.today = timezone.localdate()
        self.warranty = Contract.objects.create(name="Garanzia NAS", kind=Contract.Kind.WARRANTY,
                                                end_date=self.today + timedelta(days=300))
        self.nas = Asset.objects.create(name="NAS01", kind=Asset.Kind.STORAGE, ip_address="10.0.0.5, 10.0.1.5",
                                        serial="SN-123", location="CED", warranty_end=self.today + timedelta(days=20),
                                        owner=self.boss)

    def test_create_with_links_and_timeline(self):
        from .models import Asset
        r = self.client.post(reverse("asset_create"), {
            "name": "SW-PIANO2", "kind": "switch", "status": "in_use", "location": "Municipio, piano 2",
            "ip_address": "192.168.10.2", "contracts": [self.warranty.pk],
            "purchase_date": "2024-01-10", "warranty_end": "2029-01-10"})
        self.assertEqual(r.status_code, 302)
        sw = Asset.objects.get(name="SW-PIANO2")
        self.assertEqual(list(sw.contracts.all()), [self.warranty])
        self.assertIn("SW-PIANO2", sw.audit_events().first().message)
        r = self.client.get(sw.get_absolute_url())
        self.assertContains(r, "192.168.10.2")
        self.assertContains(r, "Garanzia NAS")

    def test_warranty_end_before_purchase_is_refused(self):
        r = self.client.post(reverse("asset_create"), {"name": "X", "kind": "server", "status": "in_use",
                                                       "purchase_date": "2025-01-10", "warranty_end": "2024-01-10"})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "La garanzia finisce prima")

    def test_list_filters_search_and_export(self):
        r = self.client.get(reverse("asset_list"), {"stato": "garanzia"})
        self.assertContains(r, "NAS01")
        r = self.client.get(reverse("asset_list"), {"q": "10.0.1.5"})
        self.assertContains(r, "NAS01")
        r = self.client.get(reverse("asset_list"), {"q": "nessuno"})
        self.assertNotContains(r, "NAS01")
        r = self.client.get(reverse("asset_export"))
        body = r.content.decode("utf-8-sig")
        self.assertIn("NAS01;", body)
        self.assertIn("SN-123", body)
        r = self.client.get(reverse("search"), {"q": "SN-123"})
        self.assertContains(r, "NAS01")

    def test_edit_is_logged(self):
        r = self.client.post(reverse("asset_edit", args=[self.nas.pk]), {
            "name": "NAS01", "kind": "storage", "status": "repair", "ip_address": "10.0.0.5", "location": "CED"})
        self.assertEqual(r.status_code, 302)
        self.nas.refresh_from_db()
        self.assertEqual(self.nas.status, "repair")
        self.assertIn("In riparazione", self.nas.audit_events().first().message)

    def test_admin_staff_can_view_but_not_edit(self):
        self.client.logout()
        self.client.login(username="segreteria", password="pw-test-123")
        self.assertEqual(self.client.get(reverse("asset_list")).status_code, 200)
        self.assertEqual(self.client.get(self.nas.get_absolute_url()).status_code, 200)
        self.assertEqual(self.client.get(reverse("asset_create")).status_code, 403)
        self.assertEqual(self.client.get(reverse("asset_edit", args=[self.nas.pk])).status_code, 403)

    def test_warranty_in_daily_digest(self):
        mail.outbox.clear()
        send_daily_digests(force=True)
        msgs = [m for m in mail.outbox if "c@example.it" in m.to]
        self.assertTrue(msgs)
        self.assertIn("NAS01", msgs[0].body)


class LicenseTests(TestCase):
    def setUp(self):
        from .models import Asset, Contract
        self.boss = User.objects.create_user("capo", "c@example.it", "pw-test-123")
        self.boss.profile.role = "manager"; self.boss.profile.save()
        self.tech = User.objects.create_user("tecnico", "t@example.it", "pw-test-123")
        self.client.login(username="capo", password="pw-test-123")
        self.office = Contract.objects.create(name="Office LTSC 2021", kind=Contract.Kind.LICENSE, quantity=2,
                                              product="Microsoft Office LTSC Standard 2021", license_type="volume")
        self.pc = Asset.objects.create(name="PC-RAGIONERIA-3", kind=Asset.Kind.PC)

    def login(self, u):
        self.client.logout()
        self.client.login(username=u.username, password="pw-test-123")

    def test_perpetual_license_without_end_date(self):
        from .models import Contract
        r = self.client.post(reverse("contract_create"), {
            "name": "Windows Server 2022", "kind": "license", "license_type": "perpetual", "notice_days": 60,
            "product": "Windows Server 2022 Standard", "quantity": 1})
        self.assertEqual(r.status_code, 302)
        c = Contract.objects.get(name="Windows Server 2022")
        self.assertIsNone(c.end_date)
        self.assertEqual(c.state, "ok")
        r = self.client.get(c.get_absolute_url())
        self.assertContains(r, "Nessuna (perpetua)")
        self.assertNotContains(r, "Segna come rinnovato")
        self.assertEqual(self.client.get(reverse("contract_list"), {"mostra": "tutti"}).status_code, 200)
        self.assertEqual(self.client.get(reverse("search"), {"q": "Windows"}).status_code, 200)
        self.assertEqual(self.client.get(reverse("calendar")).status_code, 200)

    def test_key_is_encrypted_revealed_and_logged(self):
        from .models import LicenseKey
        key = "ABCDE-FGHIJ-KLMNO-PQRST-UVWXY"
        r = self.client.post(reverse("license_key_add", args=[self.office.pk]), {"key": key, "label": "MAK", "seats": 2})
        self.assertEqual(r.status_code, 302)
        k = LicenseKey.objects.get()
        self.assertNotIn("ABCDE", k.key_enc)
        self.assertEqual(k.key, key)
        self.assertEqual(k.hint, "UVWXY")
        page = self.client.get(self.office.get_absolute_url())
        self.assertContains(page, "UVWXY")
        self.assertNotContains(page, "ABCDE-FGHIJ")
        r = self.client.post(reverse("license_key_reveal", args=[k.pk]))
        self.assertEqual(r.json()["key"], key)
        msgs = [e.message for e in self.office.audit_events()]
        self.assertTrue(any("Vista la product key" in m for m in msgs))
        self.assertFalse(any("ABCDE" in m for m in msgs))

    def test_technician_cannot_see_keys_but_can_assign(self):
        from .models import LicenseKey
        k = LicenseKey(contract=self.office, label="MAK")
        k.key = "AAAAA-BBBBB-CCCCC-DDDDD-EEEEE"
        k.save()
        self.login(self.tech)
        self.assertEqual(self.client.post(reverse("license_key_reveal", args=[k.pk])).status_code, 403)
        self.assertEqual(self.client.post(reverse("license_key_add", args=[self.office.pk]), {"key": "X", "seats": 1}).status_code, 403)
        page = self.client.get(self.office.get_absolute_url())
        self.assertNotContains(page, "AAAAA-BBBBB")
        self.assertNotContains(page, "data-reveal")
        r = self.client.post(reverse("license_assign", args=[self.office.pk]), {"asset": self.pc.pk, "key": k.pk,
                                                                                 "assigned_on": "2026-12-01"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.office.seats_used, 1)
        self.assertContains(self.client.get(self.pc.get_absolute_url()), "Microsoft Office LTSC Standard 2021")

    def test_assignment_needs_a_target_and_warns_when_over(self):
        url = reverse("license_assign", args=[self.office.pk])
        r = self.client.post(url, {"assigned_on": "2026-12-01"}, follow=True)
        self.assertContains(r, "Indica una persona")
        for who in ("PC 1", "PC 2", "PC 3"):
            r = self.client.post(url, {"target": who, "assigned_on": "2026-12-01"}, follow=True)
        self.assertContains(r, "3 installazioni su 2")
        a = self.office.assignments.first()
        self.client.post(reverse("license_unassign", args=[a.pk]))
        self.assertEqual(self.office.seats_used, 2)


def _self_signed(tmpdir, days=90):
    """Certificato autofirmato per localhost, per provare il controllo senza internet."""
    import datetime as dt
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "posta.prova.local")])
    now = dt.datetime.now(dt.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(1).not_valid_before(now - dt.timedelta(days=1)).not_valid_after(now + dt.timedelta(days=days))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName("posta.prova.local"), x509.DNSName("localhost")]), False)
            .sign(key, hashes.SHA256()))
    cp, kp = f"{tmpdir}/c.pem", f"{tmpdir}/k.pem"
    open(cp, "wb").write(cert.public_bytes(serialization.Encoding.PEM))
    open(kp, "wb").write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
    return cp, kp, (now + dt.timedelta(days=days)).date()


class ExpiryCheckTests(TestCase):
    def setUp(self):
        import socket
        import ssl
        import tempfile
        import threading
        from .models import Contract
        self.boss = User.objects.create_user("capo", "c@example.it", "pw-test-123")
        self.boss.profile.role = "manager"; self.boss.profile.save()
        self.client.login(username="capo", password="pw-test-123")
        self.tmp = tempfile.TemporaryDirectory()
        cp, kp, self.expires = _self_signed(self.tmp.name)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(cp, kp)
        self.srv = socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(5)
        self.port = self.srv.getsockname()[1]

        def serve():
            while True:
                try:
                    conn, _ = self.srv.accept()
                except OSError:
                    return
                try:
                    with ctx.wrap_socket(conn, server_side=True) as s:
                        s.recv(1)
                except Exception:
                    pass

        threading.Thread(target=serve, daemon=True).start()
        self.Contract = Contract

    def tearDown(self):
        self.srv.close()
        self.tmp.cleanup()

    def test_reads_self_signed_certificate(self):
        from .expiry_checks import check_certificate
        info = check_certificate(f"https://127.0.0.1:{self.port}/")
        self.assertEqual(info["expires"], self.expires)
        self.assertEqual(info["subject"], "posta.prova.local")
        self.assertIn("localhost", info["names"])
        self.assertFalse(info["trusted"])

    def test_parse_target(self):
        from .expiry_checks import parse_target
        self.assertEqual(parse_target("posta.ente.it"), ("posta.ente.it", 443))
        self.assertEqual(parse_target("https://NAS.ente.it:5001/webman"), ("nas.ente.it", 5001))
        self.assertEqual(parse_target("[::1]:8443"), ("::1", 8443))

    def test_form_runs_check_and_fills_due_date(self):
        r = self.client.post(reverse("contract_create"), {
            "name": "Certificato posta", "kind": "certificate", "notice_days": 30,
            "check_host": f"127.0.0.1:{self.port}"}, follow=True)
        self.assertContains(r, "Controllo automatico")
        c = self.Contract.objects.get(name="Certificato posta")
        self.assertEqual(c.end_date, self.expires)
        self.assertEqual(c.check_info["issuer"], "posta.prova.local")
        self.assertTrue(any("Scadenza letta" in e.message for e in c.audit_events()))

    def test_renewal_detected_and_error_recorded(self):
        from .expiry_checks import run_all_due
        c = self.Contract.objects.create(name="Cert", kind="certificate", end_date=self.expires - timedelta(days=365),
                                         check_host=f"127.0.0.1:{self.port}")
        self.assertEqual(run_all_due(), 1)
        c.refresh_from_db()
        self.assertEqual(c.end_date, self.expires)
        self.assertTrue(any("Rinnovo rilevato" in e.message for e in c.audit_events()))
        self.assertEqual(run_all_due(), 0)  # già controllato oggi
        bad = self.Contract.objects.create(name="Spento", kind="certificate", end_date=self.expires, check_host="127.0.0.1:1")
        run_all_due()
        bad.refresh_from_db()
        self.assertIn("non riuscito", bad.check_error)
        self.assertEqual(bad.end_date, self.expires)  # la data resta quella di prima

    def test_domain_via_rdap(self):
        from unittest import mock
        from datetime import date
        from .expiry_checks import run_check
        c = self.Contract.objects.create(name="ente.it", kind="domain", end_date=date(2026, 1, 1), check_host="www.ente.it")
        with mock.patch("core.expiry_checks._rdap", return_value=date(2027, 3, 4)) as rdap:
            ok, _ = run_check(c)
        self.assertTrue(ok)
        rdap.assert_called_once()
        self.assertEqual(rdap.call_args[0][0], "ente.it")
        c.refresh_from_db()
        self.assertEqual(c.end_date, date(2027, 3, 4))
        self.assertEqual(c.check_info["source"], "RDAP")

    def test_check_only_for_certificates_and_domains(self):
        r = self.client.post(reverse("contract_create"), {"name": "Office", "kind": "license", "notice_days": 30,
                                                          "check_host": "posta.ente.it"})
        self.assertContains(r, "solo per certificati e domini")


class TwoFactorTests(TestCase):
    def setUp(self):
        self.u = User.objects.create_user("filippo", "f@example.it", "pw-test-123")
        self.client.login(username="filippo", password="pw-test-123")

    def _enable(self):
        from .twofactor import totp
        r = self.client.get(reverse("profile_2fa"))
        self.assertContains(r, "<svg")
        secret = self.client.session["2fa_setup"]
        step = int(time.time() // 30)
        r = self.client.post(reverse("profile_2fa"), {"action": "enable", "code": totp(secret, step)})
        self.assertContains(r, "codici di recupero")
        pre = re.search(r"<pre[^>]*>(.*?)</pre>", r.content.decode(), re.S).group(1)
        codes = re.findall(r"\b[a-z2-9]{4}-[a-z2-9]{4}\b", pre)
        self.assertEqual(len(codes), 10)
        return secret, codes

    def test_rfc6238_vector(self):
        from .twofactor import totp
        secret = base64.b32encode(b"12345678901234567890").decode()
        self.assertEqual(totp(secret, 59 // 30), "287082")  # RFC 6238, T=59 (ultime 6 cifre di 94287082)
        self.assertEqual(totp(secret, 1111111109 // 30), "081804")

    def test_enable_and_login_with_code(self):
        from .twofactor import totp
        secret, codes = self._enable()
        self.u.refresh_from_db()
        self.assertTrue(self.u.profile.totp_enabled)
        self.assertNotIn(secret, self.u.profile.totp_secret_enc)
        self.client.logout()
        r = self.client.post(reverse("login"), {"username": "filippo", "password": "pw-test-123"})
        self.assertRedirects(r, reverse("login_2fa"), fetch_redirect_response=False)
        self.assertEqual(self.client.get(reverse("dashboard")).status_code, 302)  # non ancora dentro
        r = self.client.post(reverse("login_2fa"), {"code": "000000"})
        self.assertContains(r, "Codice non valido")
        step = int(time.time() // 30) + 1  # passo appena successivo, non ancora usato
        r = self.client.post(reverse("login_2fa"), {"code": totp(secret, step)})
        self.assertRedirects(r, reverse("dashboard"), fetch_redirect_response=False)
        self.assertEqual(self.client.get(reverse("dashboard")).status_code, 200)

    def test_recovery_code_works_once(self):
        _, codes = self._enable()
        for expected in (True, False):
            self.client.logout()
            self.client.post(reverse("login"), {"username": "filippo", "password": "pw-test-123"})
            r = self.client.post(reverse("login_2fa"), {"code": codes[0].upper()})
            self.assertEqual(r.status_code == 302, expected)
        self.u.refresh_from_db()
        self.assertEqual(len(self.u.profile.totp_recovery), 9)

    def test_too_many_attempts_and_admin_login_goes_through_2fa(self):
        self._enable()
        self.client.logout()
        r = self.client.get("/admin/")
        self.assertEqual(r.status_code, 302)
        r = self.client.get(r["Location"])
        self.assertIn(reverse("login"), r.url if hasattr(r, "url") else r["Location"])
        self.client.post(reverse("login"), {"username": "filippo", "password": "pw-test-123"})
        for _ in range(5):
            r = self.client.post(reverse("login_2fa"), {"code": "111111"})
        self.assertRedirects(r, reverse("login"), fetch_redirect_response=False)
        self.assertNotIn("2fa_user", self.client.session)

    def test_superuser_can_reset(self):
        self._enable()
        boss = User.objects.create_superuser("admin", "a@example.it", "pw-admin-1")
        self.client.logout()
        self.client.login(username="admin", password="pw-admin-1")
        self.assertContains(self.client.get(reverse("users_admin")), "2FA")
        self.client.post(reverse("user_2fa_reset", args=[self.u.pk]))
        self.u.refresh_from_db()
        self.assertFalse(self.u.profile.totp_enabled)
        self.client.logout()
        r = self.client.post(reverse("login"), {"username": "filippo", "password": "pw-test-123"})
        self.assertRedirects(r, reverse("dashboard"), fetch_redirect_response=False)
        self.assertTrue(boss.pk)

    def test_disable_needs_password_and_code(self):
        from .twofactor import totp
        secret, _ = self._enable()
        self.client.post(reverse("profile_2fa"), {"action": "disable", "password": "sbagliata", "code": "123456"})
        self.u.refresh_from_db()
        self.assertTrue(self.u.profile.totp_enabled)
        self.client.post(reverse("profile_2fa"), {"action": "disable", "password": "pw-test-123",
                                                  "code": totp(secret, int(time.time() // 30) + 1)})
        self.u.refresh_from_db()
        self.assertFalse(self.u.profile.totp_enabled)
