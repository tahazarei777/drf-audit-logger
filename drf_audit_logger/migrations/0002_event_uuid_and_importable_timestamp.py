import uuid

from django.db import migrations, models
from django.utils import timezone


def populate_event_uuids(apps, schema_editor):
    AuditLog = apps.get_model("drf_audit_logger", "AuditLog")
    alias = schema_editor.connection.alias
    batch = []
    for log in AuditLog.objects.using(alias).filter(event_uuid__isnull=True).iterator():
        log.event_uuid = uuid.uuid4()
        batch.append(log)
        if len(batch) >= 500:
            AuditLog.objects.using(alias).bulk_update(batch, ["event_uuid"], batch_size=500)
            batch = []
    if batch:
        AuditLog.objects.using(alias).bulk_update(batch, ["event_uuid"], batch_size=500)


class Migration(migrations.Migration):
    dependencies = [
        ("drf_audit_logger", "0001_initial"),
    ]

    operations = [
        migrations.AddField(
            model_name="auditlog",
            name="event_uuid",
            field=models.UUIDField(
                editable=False,
                null=True,
                verbose_name="Event UUID",
                help_text="Stable event identifier used for safe data export and import.",
            ),
        ),
        migrations.RunPython(populate_event_uuids, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="auditlog",
            name="event_uuid",
            field=models.UUIDField(
                default=uuid.uuid4,
                editable=False,
                unique=True,
                verbose_name="Event UUID",
                help_text="Stable event identifier used for safe data export and import.",
            ),
        ),
        migrations.AlterField(
            model_name="auditlog",
            name="timestamp",
            field=models.DateTimeField(
                default=timezone.now,
                db_index=True,
                verbose_name="Timestamp",
            ),
        ),
    ]
