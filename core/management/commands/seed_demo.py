"""Popola il database con dati di esempio per provare l'app. Da non usare in produzione."""
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.utils import timezone

from core import audit, services
from core.models import LogEntry, Project, Task


class Command(BaseCommand):
    help = "Crea utenti e progetti di esempio (password: demo-pass-1)."

    def handle(self, *args, **opts):
        User = get_user_model()
        if Project.objects.exists():
            self.stdout.write("Ci sono già progetti, non faccio nulla.")
            return
        t = timezone.localdate()
        now = timezone.now()

        def user(username, first, last, **kw):
            u, created = User.objects.get_or_create(username=username, defaults={
                "first_name": first, "last_name": last, "email": f"{username}@esempio.it", **kw})
            if created:
                u.set_password("demo-pass-1")
                u.save()
            return u

        f = user("demo", "Utente", "Demo", is_staff=True, is_superuser=True)
        a = user("lbianchi", "Luca", "Bianchi")
        r = user("pverdi", "Paolo", "Verdi")
        s = user("grusso", "Giulia", "Russo")

        def d(n):
            return t + timedelta(days=n) if n is not None else None

        data = [
            ("Migrazione file server su Synology", f, "Server", "active", 12, 3, "IT-2026-031",
             "Spostare le share dal vecchio Windows Server al Synology con sincronizzazione iniziale e cutover nel weekend.",
             [("Inventario share e permessi", f, -5, "done"), ("Sincronizzazione iniziale", f, 2, "doing"),
              ("Comunicare il fermo agli uffici", s, 6, "todo"), ("Cutover e verifica accessi", f, 12, "todo")]),
            ("Rinnovo certificati SSL wildcard", a, "Sicurezza", "active", -3, 3, "IT-2026-034", "",
             [("Richiesta CSR", a, -8, "done"), ("Installare su centralino", a, -3, "todo"), ("Installare su NAS e IIS", r, -1, "todo")]),
            ("Cablaggio nuova sede", r, "Rete", "planned", 40, 2, "IT-2026-040", "",
             [("Sopralluogo", r, 7, "todo"), ("Preventivo cablaggio", r, 15, "todo")]),
            ("Rinnovo licenze backup", f, "Backup", "on_hold", 5, 2, "IT-2026-028", "",
             [("Richiesta preventivo", f, -2, "done"), ("Approvazione determina", f, 5, "todo")]),
            ("Migrazione centralino", s, "Telefonia", "active", 25, 2, "IT-2026-022", "",
             [("Censimento interni", s, -4, "done"), ("Configurare trunk SIP", s, 10, "doing"), ("Formazione centralinisti", a, 25, "todo")]),
            ("Aggiornamento GPO di dominio", a, "Active Directory", "done", -10, 2, "IT-2026-015", "",
             [("Test su OU pilota", a, -15, "done")]),
            ("Monitoraggio ambientale CED", f, "Infrastruttura", "active", None, 1, "IT-2026-037", "",
             [("Collegare i sensori", f, None, "doing"), ("Allarmi via mail", f, None, "todo")]),
        ]
        projects = []
        for title, owner, area, status, due, prio, code, desc, tasks in data:
            p = Project.objects.create(title=title, owner=owner, area=area, status=status, due_date=d(due),
                                       start_date=d(-30), priority=prio, code=code, description=desc, created_by=f)
            audit.record(p, f, "created", f"Progetto creato: «{p.title}»")
            for tt, u, dd, st in tasks:
                task = Task.objects.create(project=p, title=tt, assignee=u, due_date=d(dd), status=st, created_by=f)
                audit.record(p, f, "task_created", f"Nuova attività «{tt}»" + (f", assegnata a {u.get_full_name()}" if u else ""), task=task)
                if st == "done":
                    audit.record(p, u, "task_done", f"Completata l'attività «{tt}»", task=task)
            p.members.add(*{x[1] for x in tasks})
            projects.append(p)
        p1, p2, p3, p4, p5, *_ = projects
        for p, author, kind, hours, text in [
            (p1, s, "decision", 24, "Cutover fissato per sabato mattina, d'accordo con i responsabili d'area."),
            (p1, f, "update", 3, "Completata la copia iniziale di 1,8 TB. Restano le share di Ragioneria e Anagrafe."),
            (p2, a, "issue", 20, "Il certificato non si importa sul centralino: serve la catena completa in formato PEM."),
            (p5, s, "update", 48, "Trunk SIP configurato in test, chiamate in uscita ok. Manca la verifica di quelle in ingresso."),
        ]:
            e = LogEntry.objects.create(project=p, author=author, kind=kind, text=text, created_at=now - timedelta(hours=hours))
            audit.record(p, author, "log_added", f"Diario ({e.get_kind_display().lower()}): {text}")
        # ricorrenze e dipendenze di esempio
        p4.recurrence = "yearly"
        p4.save()
        audit.record(p4, f, "updated", "Modificato: Ripeti: Non si ripete → Ogni anno",
                     data={"modifiche": [{"campo": "Ripeti", "prima": "Non si ripete", "dopo": "Ogni anno"}]})
        services.set_dependencies(p3, [f"t:{p4.tasks.get(title='Approvazione determina').pk}"], f)
        cut = p1.tasks.get(title="Cutover e verifica accessi")
        services.set_dependencies(cut, [f"t:{p1.tasks.get(title='Comunicare il fermo agli uffici').pk}"], f)
        Project.objects.create(title="Rinnovo parco stampanti", area="Postazioni", priority=1, created_by=f,
                               description="Idea per il prossimo anno: ancora da assegnare e senza scadenza.")
        self._extra(f, a, r, s, projects, t, now)
        self.stdout.write(self.style.SUCCESS("Dati di esempio creati. Accedi con demo / demo-pass-1"))

    def _extra(self, f, a, r, s, projects, t, now):
        from datetime import timedelta
        from core import audit
        from core.models import (
            Article, ChangeRecord, Comment, Contract, Meeting, MeetingItem, Profile, ProjectTemplate, Supplier,
            SupplierContact, TemplateTask, TimeEntry,
        )
        p1, p2 = projects[0], projects[1]
        Profile.objects.filter(user=f).update(role="manager")
        seg = type(f).objects.create_user("segreteria", "segreteria@esempio.it", "demo-pass-1", first_name="Anna",
                                          last_name="Conti")
        Profile.objects.filter(user=seg).update(role="admin_staff")
        # fornitori e contratti
        veeam = Supplier.objects.create(name="Backup Solutions Srl", category="Software", support_phone="0123 456789",
                                        support_email="supporto@backupsolutions.example", customer_code="CL-0042",
                                        notes="Assistenza lun-ven 9-18. Per urgenze aprire ticket dal portale.")
        SupplierContact.objects.create(supplier=veeam, name="Marco Gallo", role="commerciale", email="m.gallo@backupsolutions.example")
        isp = Supplier.objects.create(name="Rete Servizi Spa", category="Connettività", support_phone="800 000 000")
        for name, kind, sup, days, cost in [
            ("Licenze backup (2 server)", "license", veeam, 25, 1450), ("Certificato wildcard", "certificate", None, -2, 89),
            ("Fibra sede principale", "contract", isp, 150, 2400), ("Dominio ente.it", "domain", None, 300, 25),
            ("Garanzia server DC01", "warranty", None, 55, None),
        ]:
            c = Contract.objects.create(name=name, kind=kind, supplier=sup, end_date=t + timedelta(days=days), cost=cost,
                                        owner=f if kind != "contract" else seg, created_by=f)
            audit.record(None, f, "created", f"Registrato: «{name}»", chain=f"c{c.pk}", label=f"Contratto: {name}")
        # base di conoscenza
        sec = Article.objects.create(title="Posta elettronica", kind="section", created_by=f, updated_by=f)
        Article.objects.create(title="Creare una casella Zimbra", kind="procedure", parent=sec, tags="zimbra, posta",
                               created_by=f, updated_by=a, body=(
                                   "1. Accedere alla console di amministrazione\n2. **Account → Nuovo**\n3. Impostare la quota (5 GB)\n\n"
                                   "## Controlli finali\n- [ ] inviare una mail di prova\n- [ ] aggiungere alla rubrica globale\n\n"
                                   "```\nzmprov ca nome.cognome@ente.it password\n```"))
        Article.objects.create(title="Wiki Zimbra", kind="link", parent=sec, url="https://wiki.zimbra.com/", created_by=f, updated_by=f)
        net = Article.objects.create(title="Rete", kind="section", created_by=f, updated_by=f)
        Article.objects.create(title="Aggiungere una VLAN", kind="procedure", parent=net, tags="rete, vlan", created_by=f,
                               updated_by=f, body="Creare la VLAN sul firewall, poi sugli switch di piano.\n\n| Sede | VLAN |\n|---|---|\n| Borgonuovo | 20 |\n| Valverde | 30 |")
        # registro modifiche
        ChangeRecord.objects.create(system="Firewall OPNsense", kind="config", title="Nuova regola NAT per il reverse proxy",
                                    impact="low", outcome="ok", performed_by=f, project=p1, rollback="Disattivare la regola 12",
                                    performed_at=now - timedelta(days=2), created_by=f)
        ChangeRecord.objects.create(system="Zimbra", kind="update", title="Aggiornamento alla patch 10.1.3", impact="medium",
                                    downtime="15 minuti", outcome="issues", performed_by=a, performed_at=now - timedelta(days=6),
                                    description="Riavvio di mailboxd richiesto due volte.", created_by=a)
        # modello di progetto
        tpl = ProjectTemplate.objects.create(name="Nuova postazione di lavoro", area="Postazioni", duration_days=7, created_by=f)
        for i, (title, off, who) in enumerate([("Preparare il PC", 2, r), ("Installare software e stampanti", 3, r),
                                                ("Consegna e verifica", 5, s)]):
            TemplateTask.objects.create(template=tpl, title=title, offset_days=off, assignee=who, order=i, after_previous=i > 0)
        # ore e commenti
        task = p1.tasks.get(title="Sincronizzazione iniziale")
        task.estimated_hours = 6
        task.save()
        TimeEntry.objects.create(task=task, user=f, date=t - timedelta(days=1), hours=2.5, note="prima copia")
        TimeEntry.objects.create(task=task, user=f, date=t, hours=1.5)
        Comment.objects.create(task=task, author=s, text="@demo la share di Ragioneria ha permessi strani, ne parliamo?")
        # Comuni e storico per le statistiche
        from core.models import Entity, Office, Membership, Project as P, Task as T
        enti = [Entity.objects.create(name=n, short=sh, order=i) for i, (n, sh) in enumerate(
            [("Unione", "UNI"), ("Comune Nord", "NORD"), ("Comune Sud", "SUD"), ("Comune Est", "EST")])]
        for i, p in enumerate(projects):
            p.entities.add(enti[i % len(enti)])
        p1.entities.add(enti[0])
        import random
        rnd = random.Random(4)
        for k in range(14):
            d = t - timedelta(days=30 * (k % 11) + rnd.randint(0, 20))
            done_at = now - (t - d) * 1
            old = P.objects.create(title=f"Intervento concluso n. {k + 1}", owner=[f, a, r, s][k % 4], status="done",
                                   start_date=d - timedelta(days=rnd.randint(5, 40)), due_date=d + timedelta(days=rnd.randint(-6, 10)),
                                   created_by=f)
            P.objects.filter(pk=old.pk).update(completed_at=done_at, created_at=done_at - timedelta(days=rnd.randint(10, 50)))
            old.entities.add(enti[k % len(enti)])
            task = T.objects.create(project=old, title="Esecuzione", assignee=[f, a, r, s][k % 4], status="done")
            T.objects.filter(pk=task.pk).update(completed_at=done_at)
            TimeEntry.objects.create(task=task, user=[f, a, r, s][k % 4], date=d, hours=rnd.choice([1, 1.5, 2, 3, 4, 6]))
        # manutenzioni programmate
        from core.models import MaintenancePlan, MaintenanceRun
        mp = MaintenancePlan.objects.create(name="Prova di ripristino dei backup", system="Backup", recurrence="monthly",
                                            next_due=t - timedelta(days=2), owner=f, created_by=f,
                                            checklist="Esito dei job della notte\nRipristino di un file di prova\nSpazio libero sul repository")
        MaintenanceRun.objects.create(plan=mp, performed_at=t - timedelta(days=33), performed_by=f, outcome="ok",
                                      results=[{"item": i, "done": True} for i in mp.checklist_items])
        mp2 = MaintenancePlan.objects.create(name="Aggiornamento firmware switch", system="Rete", recurrence="quarterly",
                                             next_due=t + timedelta(days=20), owner=r, created_by=f,
                                             checklist="Backup configurazione\nAggiornamento\nVerifica VLAN")
        mp2.entities.add(enti[1], enti[2])

        # inventario
        from core.models import Asset
        nas = Asset.objects.create(name="NAS01", kind="storage", manufacturer="Synology", model="RS1221+", serial="2140RSN123456",
                                   location="CED Unione, armadio A", hostname="nas01.unione.local", ip_address="10.10.1.20",
                                   os_firmware="DSM 7.2", purchase_date=t - timedelta(days=900), warranty_end=t + timedelta(days=40),
                                   supplier=veeam, owner=f, created_by=f)
        nas.entities.add(enti[0])
        nas.maintenances.add(mp)
        fw = Asset.objects.create(name="FW-UNIONE", kind="firewall", manufacturer="Deciso", model="OPNsense DEC850",
                                  location="CED Unione, armadio A", ip_address="10.10.1.1, 192.0.2.10", os_firmware="OPNsense 24.7",
                                  management_url="https://10.10.1.1", warranty_end=t + timedelta(days=500), owner=a, created_by=f)
        fw.entities.add(enti[0])
        sw = Asset.objects.create(name="SW-BORGONUOVO-P1", kind="switch", manufacturer="HPE Aruba", model="2930F 48G",
                                  location="Municipio Borgonuovo, piano 1", ip_address="10.20.0.2", serial="CN12ABC345",
                                  warranty_end=t - timedelta(days=10), owner=r, created_by=f)
        sw.entities.add(enti[1])
        sw.maintenances.add(mp2)
        Asset.objects.create(name="UPS-CED", kind="ups", manufacturer="APC", model="Smart-UPS 3000", location="CED Unione",
                             ip_address="10.10.1.30", warranty_end=t + timedelta(days=200), created_by=f)

        # licenza software con product key e installazioni
        from core.models import LicenseAssignment, LicenseKey
        office = Contract.objects.create(name="Office LTSC 2021 (contratto volume)", kind="license", product="Microsoft Office LTSC Standard 2021",
                                         license_type="volume", quantity=10, supplier=veeam, owner=f, created_by=f)
        mak = LicenseKey(contract=office, label="Chiave MAK", seats=10, created_by=f)
        mak.key = "AAAAA-BBBBB-CCCCC-DDDDD-12345"  # chiave finta, solo per la demo
        mak.save()
        pc3 = Asset.objects.create(name="PC-RAGIONERIA-3", kind="pc", location="Municipio Borgonuovo, ragioneria", created_by=f)
        LicenseAssignment.objects.create(contract=office, key=mak, asset=pc3, user=s, created_by=f)
        LicenseAssignment.objects.create(contract=office, key=mak, target="PC protocollo", created_by=f)

        # un secondo ufficio, per provare il cambio
        lp = Office.objects.create(name="Ufficio Tecnico", order=1)
        Membership.objects.create(user=f, office=lp, role="manager")

        # riunione
        m = Meeting.objects.create(title="Riunione settimanale", starts_at=now + timedelta(days=2), created_by=f)
        m.attendees.set([f, a, r, s])
        MeetingItem.objects.create(meeting=m, project=p2, kind="late", title=p2.title, context="in ritardo", order=0)
        MeetingItem.objects.create(meeting=m, kind="free", title="Ferie di dicembre", order=1)
