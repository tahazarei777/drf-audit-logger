"""Tests for AuditLog Excel transfer and SQLite dump support."""

from django.contrib.auth import get_user_model
from django.db.migrations.recorder import MigrationRecorder
from django.test import TestCase, override_settings
from django.utils import timezone
from openpyxl import load_workbook

from .conf import is_model_excluded
from .data_transfer.database_dump import database_dump_response
from .data_transfer.excel import (
    export_audit_logs_to_excel,
    import_audit_logs_from_excel,
)
from .models import AuditLog


class AuditLogTransferTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.user = user_model._default_manager.create_user(
            username="audit-test-user",
            password="test-password",
        )
        self.log = AuditLog.objects.create(
            action=AuditLog.ACTION_UPDATE,
            user=self.user,
            timestamp=timezone.now(),
            model_name="Product",
            object_id="42",
            object_repr="Example product",
            changes={
                "price": {"old": 10, "new": 12},
                "description": {"old": "old", "new": "new"},
            },
            ip_address="127.0.0.1",
            user_agent="transfer-test-agent",
            metadata={"source": "test", "large_value": "x" * 33000},
        )

    def test_excel_export_contains_events_changes_and_payloads(self):
        output = export_audit_logs_to_excel(AuditLog.objects.all())
        workbook = load_workbook(output, read_only=True, data_only=True)
        self.assertIn("Events", workbook.sheetnames)
        self.assertIn("Changes", workbook.sheetnames)
        self.assertIn("Payloads", workbook.sheetnames)
        self.assertIn("Summary", workbook.sheetnames)
        workbook.close()

    def test_excel_round_trip_preserves_event_and_large_json_payload(self):
        output = export_audit_logs_to_excel(AuditLog.objects.all())
        original_uuid = self.log.event_uuid
        original_timestamp = self.log.timestamp
        original_changes = self.log.changes
        original_metadata = self.log.metadata
        self.log.delete()

        result = import_audit_logs_from_excel(output)
        restored = AuditLog.objects.get(event_uuid=original_uuid)

        self.assertEqual(result["inserted"], 1)
        self.assertEqual(restored.timestamp, original_timestamp)
        self.assertEqual(restored.changes, original_changes)
        self.assertEqual(restored.metadata, original_metadata)
        self.assertEqual(restored.user, self.user)

    def test_import_is_idempotent(self):
        expected_count = AuditLog.objects.count()
        output = export_audit_logs_to_excel(AuditLog.objects.all())
        result = import_audit_logs_from_excel(output)
        self.assertEqual(result["inserted"], 0)
        self.assertEqual(result["skipped"], expected_count)
        self.assertEqual(AuditLog.objects.count(), expected_count)

    def test_sqlite_dump_streams_auditlog_table(self):
        from django.db import connection
        if connection.vendor != "sqlite":
            self.skipTest("This test exercises the SQLite dump adapter.")
        response = database_dump_response(AuditLog, extension="sql")
        data = b"".join(response.streaming_content)
        self.assertIn(b"CREATE TABLE", data)
        self.assertIn(b"INSERT OR IGNORE INTO", data)

class AuditLogConfigurationTests(TestCase):
    def test_django_migration_recorder_is_always_excluded(self):
        migration_model = MigrationRecorder.Migration
        self.assertEqual(migration_model._meta.app_label, "migrations")
        self.assertEqual(migration_model.__name__, "Migration")
        self.assertTrue(is_model_excluded(migration_model))
        with override_settings(AUDIT_LOG_EXCLUDE_MODEL_LOGGING=[]):
            self.assertTrue(is_model_excluded(migration_model))

