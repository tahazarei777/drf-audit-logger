"""Excel import and export helpers for AuditLog."""

import json
from datetime import date, datetime, time, timezone as dt_timezone
from io import BytesIO
from uuid import UUID

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.validators import validate_ipv46_address
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime
from django.core.serializers.json import DjangoJSONEncoder
from openpyxl import Workbook, load_workbook

from ..models import AuditLog
from .exceptions import DataTransferError


MAX_EXCEL_ROWS = 1048576
MAX_CELL_LENGTH = 32767
PAYLOAD_CHUNK_LENGTH = 30000
DEFAULT_BATCH_SIZE = 500
EVENT_HEADERS = [
    "event_uuid", "action", "action_display", "user_identifier", "user_display",
    "timestamp", "model_name", "object_id", "object_repr", "ip_address",
    "user_agent_preview", "message",
]
CHANGE_HEADERS = [
    "event_uuid", "model_name", "object_repr", "field_name",
    "old_value_json", "new_value_json", "value_json",
]
PAYLOAD_HEADERS = [
    "event_uuid", "payload_type", "part_index", "part_count", "payload_chunk",
]


class _RotatingSheetWriter:
    """Write rows to sheets while respecting Excel's per-sheet row limit."""

    def __init__(self, workbook, prefix, headers):
        self.workbook = workbook
        self.prefix = prefix
        self.headers = headers
        self.sheet_number = 0
        self.data_rows = 0
        self.sheet = None
        self._new_sheet()

    def _new_sheet(self):
        self.sheet_number += 1
        suffix = "" if self.sheet_number == 1 else "_{}".format(self.sheet_number)
        self.sheet = self.workbook.create_sheet(
            title=(self.prefix[:31 - len(suffix)] + suffix)
        )
        self.sheet.append(self.headers)
        self.data_rows = 0

    def append(self, row):
        if self.data_rows >= MAX_EXCEL_ROWS - 1:
            self._new_sheet()
        self.sheet.append(row)
        self.data_rows += 1


def _json_text(value):
    return json.dumps(
        value,
        cls=DjangoJSONEncoder,
        ensure_ascii=False,
        separators=(",", ":"),
    )


def _utc_datetime(value):
    if timezone.is_naive(value):
        value = timezone.make_aware(value, timezone.get_current_timezone())
    return value.astimezone(dt_timezone.utc)


def _safe_cell(value):
    if value is None:
        return ""
    if isinstance(value, (datetime, date)):
        if isinstance(value, datetime) and timezone.is_aware(value):
            value = value.astimezone(dt_timezone.utc)
        return value.isoformat()
    value = str(value)
    if value.startswith(("=", "+", "-", "@", "\t", "\r")):
        value = "'" + value
    if len(value) > MAX_CELL_LENGTH:
        return value[:MAX_CELL_LENGTH - 24] + " [truncated in Excel]"
    return value


def _write_payload(writer, event_uuid, payload_type, value):
    if value is None:
        return
    serialized = _json_text(value)
    chunks = [
        serialized[index:index + PAYLOAD_CHUNK_LENGTH]
        for index in range(0, len(serialized), PAYLOAD_CHUNK_LENGTH)
    ] or ["null"]
    for index, chunk in enumerate(chunks, start=1):
        writer.append([
            str(event_uuid), payload_type, index, len(chunks), chunk,
        ])


def _append_changes(change_writer, log):
    changes = log.changes or {}
    if not isinstance(changes, dict):
        return
    for field_name, change in changes.items():
        old_value = None
        new_value = None
        value = None
        if isinstance(change, dict) and ("old" in change or "new" in change):
            if "old" in change:
                old_value = _safe_cell(_json_text(change.get("old")))
            if "new" in change:
                new_value = _safe_cell(_json_text(change.get("new")))
        else:
            value = _safe_cell(_json_text(change))
        change_writer.append([
            str(log.event_uuid),
            _safe_cell(log.model_name),
            _safe_cell(log.object_repr),
            _safe_cell(field_name),
            old_value,
            new_value,
            value,
        ])


def export_audit_logs_to_excel(queryset):
    """Return a seekable in-memory XLSX workbook for the supplied queryset."""
    workbook = Workbook(write_only=True)
    events = _RotatingSheetWriter(workbook, "Events", EVENT_HEADERS)
    changes = _RotatingSheetWriter(workbook, "Changes", CHANGE_HEADERS)
    payloads = _RotatingSheetWriter(workbook, "Payloads", PAYLOAD_HEADERS)

    user_model = get_user_model()
    username_field = user_model.USERNAME_FIELD
    processed = 0

    for log in queryset.select_related("user").iterator(chunk_size=2000):
        user_identifier = ""
        if log.user_id:
            user_identifier = getattr(log.user, username_field, "") or ""

        timestamp = log.timestamp
        if timezone.is_aware(timestamp):
            timestamp = timestamp.astimezone(dt_timezone.utc)

        events.append([
            str(log.event_uuid),
            _safe_cell(log.action),
            _safe_cell(log.get_action_display()),
            _safe_cell(user_identifier),
            _safe_cell(log.user_display),
            timestamp.isoformat(),
            _safe_cell(log.model_name),
            _safe_cell(log.object_id),
            _safe_cell(log.object_repr),
            _safe_cell(log.ip_address),
            _safe_cell(log.user_agent),
            _safe_cell(log.message),
        ])
        _append_changes(changes, log)
        _write_payload(payloads, log.event_uuid, "changes", log.changes)
        _write_payload(payloads, log.event_uuid, "metadata", log.metadata)
        _write_payload(payloads, log.event_uuid, "user_agent", log.user_agent)
        _write_payload(payloads, log.event_uuid, "user_identifier", user_identifier)
        _write_payload(payloads, log.event_uuid, "model_name", log.model_name)
        _write_payload(payloads, log.event_uuid, "object_id", log.object_id)
        _write_payload(payloads, log.event_uuid, "object_repr", log.object_repr)
        _write_payload(payloads, log.event_uuid, "ip_address", log.ip_address)
        processed += 1

    summary = workbook.create_sheet("Summary")
    summary.append(["property", "value"])
    summary.append(["format_version", "1"])
    summary.append(["record_count", processed])
    summary.append(["generated_at_utc", timezone.now().astimezone(dt_timezone.utc).isoformat()])
    summary.append(["source", "drf-audit-logger"])
    summary.append(["notes", "Import uses Events and Payloads sheets; Changes is for analysis."])

    output = BytesIO()
    workbook.save(output)
    output.seek(0)
    return output


def _sheet_names(workbook, prefix):
    return [
        name for name in workbook.sheetnames
        if name == prefix or name.startswith(prefix + "_")
    ]


def _read_header(worksheet):
    rows = worksheet.iter_rows(values_only=True)
    first = next(rows, None)
    if not first:
        raise DataTransferError("Worksheet '{}' is empty.".format(worksheet.title))
    headers = {}
    for index, value in enumerate(first):
        if value is not None:
            headers[str(value).strip().lower()] = index
    return headers, rows


def _cell(row, headers, name, default=None):
    index = headers.get(name.lower())
    if index is None or index >= len(row):
        return default
    value = row[index]
    return default if value is None else value


def _read_payloads(workbook):
    payload_parts = {}
    for sheet_name in _sheet_names(workbook, "Payloads"):
        headers, rows = _read_header(workbook[sheet_name])
        required = {"event_uuid", "payload_type", "part_index", "part_count", "payload_chunk"}
        if not required.issubset(headers):
            raise DataTransferError(
                "Worksheet '{}' is missing required payload columns.".format(sheet_name)
            )
        for row in rows:
            raw_uuid = _cell(row, headers, "event_uuid")
            if not raw_uuid:
                continue
            try:
                event_uuid = str(UUID(str(raw_uuid)))
                part_index = int(_cell(row, headers, "part_index"))
                part_count = int(_cell(row, headers, "part_count"))
                payload_type = str(_cell(row, headers, "payload_type"))
                chunk = str(_cell(row, headers, "payload_chunk", ""))
            except (TypeError, ValueError):
                raise DataTransferError(
                    "Invalid payload row in worksheet '{}'.".format(sheet_name)
                )
            if part_index < 1 or part_count < 1 or part_index > part_count:
                raise DataTransferError("Invalid payload chunk numbering.")
            key = (event_uuid, payload_type)
            entry = payload_parts.setdefault(key, {"count": part_count, "parts": {}})
            if entry["count"] != part_count or part_index in entry["parts"]:
                raise DataTransferError("Conflicting or duplicate payload chunks.")
            entry["parts"][part_index] = chunk

    payloads = {}
    for key, entry in payload_parts.items():
        expected = set(range(1, entry["count"] + 1))
        if set(entry["parts"]) != expected:
            raise DataTransferError("An event payload is incomplete.")
        serialized = "".join(entry["parts"][index] for index in range(1, entry["count"] + 1))
        try:
            payloads[key] = json.loads(serialized)
        except (TypeError, ValueError):
            raise DataTransferError("An event payload contains invalid JSON.")
    return payloads


def _parse_timestamp(value):
    if isinstance(value, datetime):
        result = value
    elif isinstance(value, date):
        result = datetime.combine(value, time.min)
    else:
        result = parse_datetime(str(value))
        if result is None:
            parsed_date = parse_date(str(value))
            if parsed_date is not None:
                result = datetime.combine(parsed_date, time.min)
    if result is None:
        raise DataTransferError("A row contains an invalid timestamp.")
    if settings.USE_TZ and timezone.is_naive(result):
        result = timezone.make_aware(result, timezone.get_current_timezone())
    elif not settings.USE_TZ and timezone.is_aware(result):
        result = timezone.make_naive(result, timezone.get_current_timezone())
    return result


def _parse_json_cell(value, field_name):
    if value in (None, ""):
        return None
    if isinstance(value, (dict, list)):
        parsed = value
    else:
        try:
            parsed = json.loads(str(value))
        except (TypeError, ValueError):
            raise DataTransferError("Invalid JSON in '{}'.".format(field_name))
    if parsed is not None and not isinstance(parsed, dict):
        raise DataTransferError("'{}' must contain a JSON object or null.".format(field_name))
    return parsed


def _resolve_user(identifier, cache):
    if identifier in (None, ""):
        return None
    identifier = str(identifier)
    if identifier not in cache:
        user_model = get_user_model()
        cache[identifier] = user_model._default_manager.filter(
            **{user_model.USERNAME_FIELD: identifier}
        ).first()
    return cache[identifier]


def _flush_batch(batch):
    if not batch:
        return 0, 0
    identifiers = [item.event_uuid for item in batch]
    existing = set(
        AuditLog.objects.filter(event_uuid__in=identifiers)
        .values_list("event_uuid", flat=True)
    )
    pending = [item for item in batch if item.event_uuid not in existing]
    if pending:
        AuditLog.objects.bulk_create(
            pending,
            batch_size=DEFAULT_BATCH_SIZE,
            ignore_conflicts=True,
        )
    final_ids = set(
        AuditLog.objects.filter(event_uuid__in=identifiers)
        .values_list("event_uuid", flat=True)
    )
    inserted = len(final_ids - existing)
    return inserted, len(batch) - inserted


def import_audit_logs_from_excel(uploaded_file, batch_size=None):
    """
    Import an XLSX created by this package.

    The Events worksheet is required. Payloads is used to restore complete
    JSON fields that may be larger than Excel's per-cell text limit.
    """
    max_bytes = getattr(settings, "AUDIT_LOG_IMPORT_MAX_BYTES", 100 * 1024 * 1024)
    if getattr(uploaded_file, "size", 0) > max_bytes:
        raise DataTransferError(
            "The uploaded file exceeds AUDIT_LOG_IMPORT_MAX_BYTES."
        )

    batch_size = int(batch_size or getattr(
        settings, "AUDIT_LOG_IMPORT_BATCH_SIZE", DEFAULT_BATCH_SIZE
    ))
    if batch_size < 1 or batch_size > 5000:
        raise DataTransferError("Import batch size must be between 1 and 5000.")

    try:
        uploaded_file.seek(0)
        workbook = load_workbook(uploaded_file, read_only=True, data_only=True)
    except Exception as exc:
        raise DataTransferError("The uploaded file is not a readable XLSX workbook.") from exc

    event_sheets = _sheet_names(workbook, "Events")
    if not event_sheets:
        workbook.close()
        raise DataTransferError("The workbook must contain an Events worksheet.")

    try:
        payloads = _read_payloads(workbook)
        valid_actions = {value for value, label in AuditLog.ACTION_CHOICES}
        user_cache = {}
        seen_in_file = set()
        batch = []
        inserted_count = 0
        skipped_count = 0
        row_number = 1

        with transaction.atomic():
            for sheet_name in event_sheets:
                headers, rows = _read_header(workbook[sheet_name])
                required = {"event_uuid", "action", "timestamp"}
                if not required.issubset(headers):
                    raise DataTransferError(
                        "Worksheet '{}' must include event_uuid, action and timestamp."
                        .format(sheet_name)
                    )

                for row in rows:
                    row_number += 1
                    if not row or all(value is None for value in row):
                        continue
                    try:
                        event_uuid = UUID(str(_cell(row, headers, "event_uuid")))
                        event_uuid_text = str(event_uuid)
                        if event_uuid_text in seen_in_file:
                            skipped_count += 1
                            continue
                        seen_in_file.add(event_uuid_text)

                        action = str(_cell(row, headers, "action", "")).strip()
                        if action not in valid_actions:
                            raise DataTransferError("Unknown action '{}'.".format(action))

                        changes = payloads.get((event_uuid_text, "changes"))
                        metadata = payloads.get((event_uuid_text, "metadata"))
                        if "changes_json" in headers:
                            changes = _parse_json_cell(
                                _cell(row, headers, "changes_json"), "changes_json"
                            )
                        if "metadata_json" in headers:
                            metadata = _parse_json_cell(
                                _cell(row, headers, "metadata_json"), "metadata_json"
                            )

                        if changes is not None and not isinstance(changes, dict):
                            raise DataTransferError("'changes' must be a JSON object or null.")
                        if metadata is not None and not isinstance(metadata, dict):
                            raise DataTransferError("'metadata' must be a JSON object or null.")

                        timestamp = _parse_timestamp(_cell(row, headers, "timestamp"))
                        model_name = str(payloads.get(
                            (event_uuid_text, "model_name"),
                            _cell(row, headers, "model_name", ""),
                        ))
                        object_id = str(payloads.get(
                            (event_uuid_text, "object_id"),
                            _cell(row, headers, "object_id", ""),
                        ))
                        object_repr = str(payloads.get(
                            (event_uuid_text, "object_repr"),
                            _cell(row, headers, "object_repr", ""),
                        ))
                        if len(model_name) > 100 or len(object_id) > 100 or len(object_repr) > 255:
                            raise DataTransferError("A model or object text field exceeds its database field length.")
                        ip_address = payloads.get(
                            (event_uuid_text, "ip_address"),
                            _cell(row, headers, "ip_address"),
                        )
                        if ip_address not in (None, ""):
                            validate_ipv46_address(str(ip_address))

                        user_agent = payloads.get((event_uuid_text, "user_agent"))
                        if user_agent is None:
                            user_agent = _cell(
                                row, headers, "user_agent_preview",
                                _cell(row, headers, "user_agent", ""),
                            )

                        user_identifier = payloads.get(
                            (event_uuid_text, "user_identifier"),
                            _cell(row, headers, "user_identifier"),
                        )
                        batch.append(AuditLog(
                            event_uuid=event_uuid,
                            action=action,
                            user=_resolve_user(user_identifier, user_cache),
                            timestamp=timestamp,
                            model_name=model_name,
                            object_id=object_id,
                            object_repr=object_repr,
                            changes=changes,
                            ip_address=str(ip_address) if ip_address else None,
                            user_agent=str(user_agent or ""),
                            metadata=metadata,
                        ))
                    except DataTransferError as exc:
                        raise DataTransferError(
                            "Row {}: {}".format(row_number, exc)
                        ) from exc
                    except Exception as exc:
                        raise DataTransferError(
                            "Row {} contains invalid data: {}".format(row_number, exc)
                        ) from exc

                    if len(batch) >= batch_size:
                        inserted, skipped = _flush_batch(batch)
                        inserted_count += inserted
                        skipped_count += skipped
                        batch = []

            inserted, skipped = _flush_batch(batch)
            inserted_count += inserted
            skipped_count += skipped

        return {
            "inserted": inserted_count,
            "skipped": skipped_count,
            "total": inserted_count + skipped_count,
        }
    finally:
        workbook.close()
