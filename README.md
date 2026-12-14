# DRF Audit Logger

Audit logging for Django REST Framework with multilingual messages, Django Admin integration, Excel import/export and native table-level database dumps.

[![PyPI version](https://badge.fury.io/py/drf-audit-logger.svg)](https://pypi.org/project/drf-audit-logger/)
[![Python](https://img.shields.io/badge/python-3.8%2B-blue)](https://www.python.org/)
[![Django](https://img.shields.io/badge/django-3.2%2B-green)](https://www.djangoproject.com/)
[![DRF](https://img.shields.io/badge/djangorestframework-3.12%2B-red)](https://www.django-rest-framework.org/)
[![License](https://img.shields.io/badge/license-BSD--3--Clause-blue)](LICENSE.md)

## Features

- Automatic model create, update and delete logging through Django signals.
- Login, logout and failed-login event tracking.
- Request user, IP address and User-Agent capture.
- Change snapshots with configurable sensitive-field masking.
- Persian and English message rendering using Django internationalization.
- Read-only audit fields in Django Admin and superuser-only REST API; deletion remains restricted to superusers.
- Filtered Excel export with separate Events, Changes, Payloads and Summary worksheets.
- Excel import with validation, stable event UUIDs and duplicate protection.
- Native table-level database dump downloads for PostgreSQL, MySQL and SQLite.
- Streaming database dump responses; dump files are sent to the browser and are not written to a persistent export directory by this package.

## Requirements

- Python 3.8+
- Django 3.2+
- Django REST Framework 3.12+
- openpyxl 3.1+

For native database dumps, the relevant database client executable must also be installed on the Django host:
- PostgreSQL: pg_dump
- MySQL/MariaDB: mysqldump
- SQLite: uses Django's active SQLite connection and does not require an external executable.

## Installation

~~~bash
pip install drf-audit-logger
~~~

For development:

~~~bash
pip install "drf-audit-logger[dev]"
~~~

## Setup

### 1. Add the applications

~~~python
INSTALLED_APPS = [
    # ...
    "rest_framework",
    "drf_audit_logger",
]
~~~

Django Admin integration is loaded when Django discovers the app's admin.py.

### 2. Add the middleware

Place AuditLogMiddleware after Django's AuthenticationMiddleware.

~~~python
MIDDLEWARE = [
    # ...
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "drf_audit_logger.middleware.AuditLogMiddleware",
]
~~~

The middleware must run after AuthenticationMiddleware so session-authenticated users are available. It deliberately does not invoke DRF SessionAuthentication and never reads the request body.

### 3. Include the API URLs

~~~python
from django.urls import include, path

urlpatterns = [
    # ...
    path(
        "auditlog/",
        include("drf_audit_logger.urls", namespace="drf_audit_logger"),
    ),
]
~~~

### 4. Run migrations

~~~bash
python manage.py migrate drf_audit_logger
~~~

The 1.1.0 migration adds a stable UUID to every existing audit event. It also changes the timestamp field to use a default value, allowing imported historical timestamps to be retained.

### 5. Configure DRF authentication

The middleware reads session users from Django's authenticated request and supports configured non-session DRF authenticators such as JWT and Token authentication.

~~~python
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "rest_framework.authentication.SessionAuthentication",
        "rest_framework.authentication.TokenAuthentication",
        # Or a JWT authenticator:
        # "rest_framework_simplejwt.authentication.JWTAuthentication",
    ],
}
~~~

## Django Admin: Excel import and export

Open the Audit Logs page:

~~~text
/admin/drf_audit_logger/auditlog/
~~~

The page provides three data-transfer actions for superusers:

- **Export Excel**: exports all rows matching the current Django Admin filters and search query. It does not stop at the current page of 50 rows.
- **Import Excel**: uploads and validates an XLSX workbook, then inserts events that are not already present.
- **Database dump**: downloads a native table-level dump for the configured database engine.

The generated Excel workbook contains:

| Worksheet | Purpose |
|---|---|
| Events | One row per audit event, including stable event UUID, action, user identifier, timestamp and object details. |
| Changes | A normalized, analysis-friendly row for each changed field. |
| Payloads | Chunked JSON payloads for changes, metadata and User-Agent. This preserves values that exceed Excel's per-cell text limit. |
| Summary | Export format version, timestamp and record count. |

The Events and Payloads worksheets are used for round-trip import. The Changes worksheet is provided for analysis and spreadsheet workflows.

Each Excel worksheet is limited by Excel to 1,048,576 rows (including the header). The exporter automatically creates additional numbered sheets when a worksheet reaches that limit. Excel cells also have a 32,767-character text limit; complete structured JSON values are chunked into the Payloads worksheet so package-generated workbooks can be imported without losing long JSON values. The workbook is generated in memory, so XLSX is best suited to analysis-sized exports. For very large recovery-sized exports, use the native database dump instead.

### Excel import rules

- The workbook must contain an Events worksheet with event_uuid, action and timestamp columns.
- Workbooks exported by this package include a Payloads worksheet. It carries the complete JSON data in chunks.
- Event UUIDs are stable identifiers. If an event UUID is already in the database, that event is skipped.
- Existing audit events are never overwritten or deleted by import.
- User accounts are linked only when the imported user_identifier matches the configured user model's USERNAME_FIELD. If no matching user exists, the imported event has a null user.
- Imported historical timestamps are preserved.
- Invalid rows fail the import transaction rather than silently inserting partial, malformed data.

The maximum upload size defaults to 100 MiB. It can be changed in the host project's settings:

~~~python
AUDIT_LOG_IMPORT_MAX_BYTES = 100 * 1024 * 1024
AUDIT_LOG_IMPORT_BATCH_SIZE = 500
~~~

Django's configured upload handlers control how incoming uploads are buffered. For large workbooks, review the host project's upload-size and temporary-upload settings.

## Native database dump downloads

The Database dump action exports the AuditLog table only. It does not back up the host project's complete database, other applications, users, media files or database roles.

### PostgreSQL

Install PostgreSQL client tools on the Django host so pg_dump is available on PATH.

The PostgreSQL adapter uses custom archive format:

~~~bash
pg_dump --format=custom --no-owner --no-acl --table=drf_audit_logger_auditlog DB_NAME > auditlog.dump
~~~

The Admin download uses the same native custom format and defaults to .dump. The .backup extension is also supported as an alternative filename extension; the file contents are identical PostgreSQL custom archives.

Restore into a database where the application's required tables and migrations already exist:

~~~bash
pg_restore --no-owner --no-acl --data-only --table=drf_audit_logger_auditlog --dbname=DB_NAME auditlog.dump
~~~

To inspect the archive:

~~~bash
pg_restore --list auditlog.dump
~~~

The dump includes the selected AuditLog table definition and its data. A table-level dump does not contain referenced user rows or the rest of the application schema. Restore it into a compatible application database. If you need a complete database backup, use the database administrator's normal full-database backup procedure.

### MySQL / MariaDB

Install mysqldump on the Django host. The adapter streams table data as a SQL script and downloads it with the .sql extension. The destination database must already have the AuditLog table created by the package migrations.

~~~bash
mysqldump --single-transaction --quick --skip-lock-tables --no-create-info --insert-ignore DB_NAME drf_audit_logger_auditlog > auditlog.sql
~~~

Restore using MySQL Workbench or the MySQL command-line client:

~~~bash
mysql DB_NAME < auditlog.sql
~~~

single-transaction provides a consistent snapshot for transactional tables such as InnoDB. The MySQL client may expose environment-based credentials to privileged local users; use a restricted database account and secure the host.

### SQLite

The adapter streams a SQL script containing the AuditLog table definition, its indexes/triggers and table rows. The download uses .sql because the output is a SQL script, not a byte-for-byte SQLite database file.

~~~bash
sqlite3 target.sqlite3 < auditlog.sql
~~~

Restore into a compatible application database where referenced tables (such as the configured user table) already exist.

### Other database backends

Backends other than PostgreSQL, MySQL/MariaDB and SQLite are not currently supported by the native table-dump adapter. In particular, SQL Server .bak files require SQL Server-side backup operations and are not generated by this HTTP download feature.

### Important backup notes

- The dump is table-level, not a full-project database backup.
- PostgreSQL .dump and .backup are genuine PostgreSQL custom-format archives that can be inspected/restored using pg_restore.
- MySQL and SQLite use SQL scripts and therefore use .sql.
- The package streams database dump output to the HTTP response and does not create a persistent dump file on the Django host.
- The external database client must have network access and sufficient read privileges for the AuditLog table.
- Downloads contain potentially sensitive audit data. Serve Admin over HTTPS and restrict access to trusted superusers.
- A failed external dump process may interrupt the download. Verify a downloaded PostgreSQL archive with pg_restore --list before relying on it.

## REST API

All endpoints require superuser authentication.

| Method | Endpoint | Description |
|---|---|---|
| GET | /auditlog/api/logs/ | List logs with filters |
| GET | /auditlog/api/logs/<pk>/ | Retrieve one log |
| GET | /auditlog/api/logs/today/ | Today's logs |
| GET | /auditlog/api/logs/me/ | Current user's logs |
| GET | /auditlog/api/logs/user/<user_id>/ | Logs for a user |
| GET | /auditlog/api/logs/model/<model_name>/ | Logs for a model |
| GET | /auditlog/api/logs/object/<model_name>/<object_id>/ | Logs for an object |
| GET | /auditlog/api/recent/ | Recent activity |
| GET | /auditlog/api/stats/ | Aggregated statistics |
| GET | /auditlog/api/actions/ | Available actions |

The list endpoint supports action, model, user, from, to, search and page query parameters.

## Configuration

~~~python
AUDIT_LOG_EXCLUDE_MODEL_LOGGING = [
    "admin.LogEntry",
    "sessions.Session",
    "contenttypes.ContentType",
    "drf_audit_logger.AuditLog",
    "authtoken.Token",
    "token_blacklist.OutstandingToken",
    "token_blacklist.BlacklistedToken",
]

AUDIT_LOG_SENSITIVE_FIELDS = [
    "password",
    "password1",
    "password2",
    "token",
    "access",
    "refresh",
    "secret",
    "api_key",
    "authorization",
]

AUDIT_LOG_LOG_AUTH_EVENTS = True
AUDIT_LOG_LOG_MODEL_EVENTS = True
AUDIT_LOG_MAX_FIELD_LENGTH = 100

# Data-transfer settings:
AUDIT_LOG_IMPORT_MAX_BYTES = 100 * 1024 * 1024
AUDIT_LOG_IMPORT_BATCH_SIZE = 500
~~~

## How it works

1. AuditLogMiddleware runs after Django's AuthenticationMiddleware.
2. The middleware captures the authenticated user, IP address and User-Agent without reading the request body.
3. Django model and authentication signals trigger the audit service.
4. The service records the event and stores a JSON representation of changes.
5. The Django Admin and REST API expose read-only audit events.
6. Excel export serializes matching AuditLog rows and full JSON payloads into a multi-sheet workbook.
7. Excel import validates the workbook and inserts only events whose UUIDs are not already present.
8. Native database dump downloads use the configured database's client tooling or SQL generation for the AuditLog table.

## Tests

Run the package tests from a configured Django project:

~~~bash
python manage.py test drf_audit_logger
~~~

The transfer tests cover XLSX structure, large JSON payload round trips, duplicate event handling and SQLite table dumps.

## Troubleshooting

### Export button is not visible
Ensure drf_audit_logger is in INSTALLED_APPS, Django Admin is enabled, migrations are applied and the logged-in user is a superuser.

### PostgreSQL dump says pg_dump was not found
Install PostgreSQL client tools on the Django host and add the directory containing pg_dump to the process PATH.

### Import reports a missing Events worksheet
Import expects a workbook with an Events worksheet. The safest source is an XLSX created by this package's Export Excel action.

### Imported events have no linked user
The importer maps users by the configured user model's USERNAME_FIELD. If the identifier does not match an account in the destination database, the event is imported with user=NULL.

### Excel export is large
XLSX files are generated in memory and may consume substantial memory for very large datasets. Use a database-native dump for recovery-sized exports and Excel for analysis-sized exports.

## Upgrade notes

When upgrading from 1.0.1:

~~~bash
pip install --upgrade drf-audit-logger
python manage.py migrate drf_audit_logger
~~~

The migration backfills stable event UUIDs for existing rows and adjusts the timestamp default so imported historical dates can be preserved.

## License

BSD 3-Clause License. See LICENSE.md.


## Multilingual support

The package uses Django's gettext framework. Audit messages are rendered when displayed, so they follow the active language rather than the language active when the event was recorded.

The package ships English and Persian translations. Enable Django internationalization and locale middleware in the host project:

~~~python
USE_I18N = True
USE_TZ = True
LANGUAGE_CODE = "fa"

LANGUAGES = [
    ("fa", "فارسی"),
    ("en", "English"),
]

MIDDLEWARE = [
    # ...
    "django.middleware.locale.LocaleMiddleware",
    # ...
]
~~~

Translate your own model and field names with gettext_lazy:

~~~python
from django.db import models
from django.utils.translation import gettext_lazy as _

class Product(models.Model):
    title = models.CharField(_("Title"), max_length=255)

    class Meta:
        verbose_name = _("Product")
        verbose_name_plural = _("Products")
~~~

Add translations for your application models and fields to the host project's locale files, then compile them with django-admin compilemessages.

## Manual logging

Use the public log helper for custom events:

~~~python
from drf_audit_logger import log

log(
    user=request.user,
    action="custom",
    message_id="Report exported by %(user)s",
    params={"user": request.user.get_username()},
    ip_address="192.0.2.10",
)
~~~

The service API is also available for common authentication events:

~~~python
from drf_audit_logger.services import AuditLogService

AuditLogService.log_login(user=user, ip_address="192.0.2.10")
AuditLogService.log_logout(user=user)
AuditLogService.log_login_failed(
    username="example",
    ip_address="192.0.2.10",
)
~~~

## Security considerations

- Audit-log API views and the data-transfer Admin actions are restricted to authenticated superusers. Django Admin deletion is also restricted to superusers.
- Serve Django Admin over HTTPS and protect downloaded files because they can contain user identifiers, IP addresses, browser metadata and object-change details.
- Review AUDIT_LOG_SENSITIVE_FIELDS and avoid putting secrets or personal data into custom-event metadata.
- Formula-like text cells are escaped in the analysis-oriented Excel sheets. Full structured JSON payloads are stored in the dedicated Payloads sheet for package-generated workbooks.
- Excel import never overwrites or deletes existing events. It inserts missing UUIDs only.
- Native database dumps contain only the AuditLog table. They are not full-project backups and do not include referenced user records.
- Protect the downloaded dump and Excel files using the same access controls as the source database.

## Upgrade notes

When upgrading from 1.0.1 to 1.1.0, install the new package and run the migrations:

~~~bash
python -m pip install --upgrade drf-audit-logger
python manage.py migrate drf_audit_logger
~~~

Back up the host project's database before applying schema migrations in production. The migration adds and backfills a stable UUID for existing events and changes the timestamp field so imported historical timestamps can be preserved.

## Changelog and support

See CHANGELOG.md for release history. Report issues at the GitHub issue tracker:
https://github.com/tahazarei777/drf-audit-logger/issues
