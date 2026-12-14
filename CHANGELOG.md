# Changelog

All notable changes to this project will be documented in this file.

The format is based on Keep a Changelog and this project adheres to Semantic Versioning.

## [1.1.0] - 2026-12-15

### Fixed
- Exclude Django's internal migration recorder from audit logging so migrations can run before the AuditLog table exists.

### Added
- Excel export from Django Admin, respecting the active changelist filters and search.
- Multi-sheet XLSX workbooks containing Events, Changes, Payloads and Summary.
- Excel import for package-generated workbooks, with row validation and duplicate protection using stable event UUIDs.
- Stable UUID identifiers for audit events.
- Table-level native database dump downloads for PostgreSQL, MySQL and SQLite.
- PostgreSQL custom-format dumps with selectable .dump and .backup file extensions.
- SQLite SQL-script dumps and MySQL mysqldump downloads.
- Admin upload page for importing Excel workbooks.
- Tests for Excel round trips, duplicate imports, large JSON payloads and SQLite dumps.

### Changed
- Audit timestamps now use default=timezone.now instead of auto_now_add so imported historical timestamps can be preserved.
- README documents native dump prerequisites, supported database engines and Excel transfer behavior.
- Package version updated to 1.1.0.

### Notes
- Native database dumps are table-level exports of the configured AuditLog table, not full-project database backups.
- PostgreSQL .dump and .backup files use PostgreSQL custom archive format and are restored with pg_restore.
- MySQL and SQLite exports use SQL scripts and therefore use the .sql extension.
- Excel imports add missing events and skip event UUIDs already present. They do not update or delete existing audit records.

## [1.0.1] - 2026-XX-XX

### Fixed
- **Critical:** AuditLogMiddleware no longer consumes the request body.
  Previously, building a DRFRequest with SessionAuthentication in the
  authenticator chain triggered enforce_csrf(), which reads request.POST.
  On Django requests, accessing .POST sets request._read_started = True
  and permanently marks the body as consumed. This broke:
    - Django admin form submissions (CSRF token could not be read)
    - Any downstream view relying on request.POST or request.body

  Now:
    - SessionAuthentication is excluded from the middleware's
      authenticator list.
    - Session-authenticated users are resolved from request.user.
    - Non-session authenticators are called directly on the Django request.

## [1.0.0] - 2026-XX-XX

### Added
- Initial stable release.
- AuditLogMiddleware for capturing user, IP, and User-Agent.
- Automatic audit logging via signals for model create/update/delete.
- Multilingual support.
- Configurable sensitive-field masking.
- Exclude lists for models and paths.
