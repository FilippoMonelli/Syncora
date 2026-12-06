"""Porta i dati esistenti nell'ufficio iniziale «Ufficio IT» e dà a ogni utente un posto in quell'ufficio."""
from django.db import migrations


def forward(apps, schema_editor):
    Office = apps.get_model("core", "Office")
    Membership = apps.get_model("core", "Membership")
    Profile = apps.get_model("core", "Profile")
    User = apps.get_model("auth", "User")
    office = Office.objects.order_by("id").first() or Office.objects.create(name="Ufficio IT")
    for name in ["Project", "ProjectTemplate", "Contract", "ChangeRecord", "Article", "Meeting", "MaintenancePlan"]:
        apps.get_model("core", name).objects.filter(office__isnull=True).update(office=office)
    roles = dict(Profile.objects.values_list("user_id", "role"))
    for uid in User.objects.values_list("id", flat=True):
        Membership.objects.get_or_create(user_id=uid, office=office, defaults={"role": roles.get(uid, "technician")})


class Migration(migrations.Migration):
    dependencies = [("core", "0008_enti_manutenzioni_uffici")]
    operations = [migrations.RunPython(forward, migrations.RunPython.noop)]
