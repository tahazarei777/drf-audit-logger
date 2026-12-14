"""Database-native table dump streaming helpers."""

import os
import re
import shutil
import subprocess

from django.db import connections
from django.http import StreamingHttpResponse


class DatabaseDumpError(RuntimeError):
    """Raised when a native database dump cannot be started."""


def _filename(model, extension):
    table = re.sub(r"[^A-Za-z0-9_.-]+", "_", model._meta.db_table)
    return "auditlog_{}.{}".format(table, extension)


def _stream_process(process):
    completed = False
    try:
        while True:
            chunk = process.stdout.read(1024 * 1024)
            if not chunk:
                break
            yield chunk
        completed = True
    finally:
        if not completed and process.poll() is None:
            process.terminate()
        process.wait()
        if process.stdout:
            process.stdout.close()
    if completed and process.returncode:
        raise DatabaseDumpError(
            "The database dump command failed with exit code {}.".format(
                process.returncode
            )
        )


def _postgres_environment(config):
    env = os.environ.copy()
    if config.get("PASSWORD"):
        env["PGPASSWORD"] = str(config["PASSWORD"])
    options = config.get("OPTIONS") or {}
    option_to_env = {
        "sslmode": "PGSSLMODE",
        "sslrootcert": "PGSSLROOTCERT",
        "sslcert": "PGSSLCERT",
        "sslkey": "PGSSLKEY",
        "passfile": "PGPASSFILE",
        "service": "PGSERVICE",
        "servicefile": "PGSERVICEFILE",
        "options": "PGOPTIONS",
        "connect_timeout": "PGCONNECT_TIMEOUT",
        "application_name": "PGAPPNAME",
    }
    for option, env_name in option_to_env.items():
        if options.get(option) is not None:
            env[env_name] = str(options[option])
    return env


def _postgres_dump_response(model, connection, extension):
    if extension not in ("dump", "backup"):
        raise DatabaseDumpError("PostgreSQL backup extension must be .dump or .backup.")
    executable = shutil.which("pg_dump")
    if not executable:
        raise DatabaseDumpError(
            "pg_dump was not found. Install PostgreSQL client tools on the Django host."
        )

    config = connection.settings_dict
    command = [
        executable,
        "--format=custom",
        "--no-owner",
        "--no-acl",
        "--no-password",
        "--table={}".format(model._meta.db_table),
    ]
    if config.get("NAME"):
        command.extend(["--dbname", str(config["NAME"])])
    if config.get("USER"):
        command.extend(["--username", str(config["USER"])])
    if config.get("HOST"):
        command.extend(["--host", str(config["HOST"])])
    if config.get("PORT"):
        command.extend(["--port", str(config["PORT"])])

    try:
        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=_postgres_environment(config),
            bufsize=0,
        )
    except OSError as exc:
        raise DatabaseDumpError("Unable to start pg_dump: {}".format(exc)) from exc

    response = StreamingHttpResponse(
        _stream_process(process),
        content_type="application/octet-stream",
    )
    response["Content-Disposition"] = 'attachment; filename="{}"'.format(
        _filename(model, extension)
    )
    response["Cache-Control"] = "no-store"
    response["X-Content-Type-Options"] = "nosniff"
    response["X-Accel-Buffering"] = "no"
    return response


def _mysql_dump_response(model, connection):
    executable = shutil.which("mysqldump")
    if not executable:
        raise DatabaseDumpError(
            "mysqldump was not found. Install MySQL client tools on the Django host."
        )
    config = connection.settings_dict
    command = [
        executable,
        "--single-transaction",
        "--quick",
        "--skip-lock-tables",
        "--skip-comments",
        "--no-create-info",
        "--insert-ignore",
        "--default-character-set=utf8mb4",
    ]
    if config.get("USER"):
        command.append("--user={}".format(config["USER"]))
    if config.get("HOST"):
        command.append("--host={}".format(config["HOST"]))
    if config.get("PORT"):
        command.append("--port={}".format(config["PORT"]))
    options = config.get("OPTIONS") or {}
    if options.get("unix_socket"):
        command.append("--socket={}".format(options["unix_socket"]))
    command.extend([str(config["NAME"]), model._meta.db_table])

    env = os.environ.copy()
    if config.get("PASSWORD"):
        # MYSQL_PWD avoids writing a temporary credentials file to disk.
        env["MYSQL_PWD"] = str(config["PASSWORD"])

    try:
        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=env,
            bufsize=0,
        )
    except OSError as exc:
        raise DatabaseDumpError("Unable to start mysqldump: {}".format(exc)) from exc

    response = StreamingHttpResponse(
        _stream_process(process),
        content_type="application/sql; charset=utf-8",
    )
    response["Content-Disposition"] = 'attachment; filename="{}"'.format(
        _filename(model, "sql")
    )
    response["Cache-Control"] = "no-store"
    response["X-Content-Type-Options"] = "nosniff"
    response["X-Accel-Buffering"] = "no"
    return response


def _sqlite_literal(value):
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return "X'{}'".format(bytes(value).hex())
    return "'{}'".format(str(value).replace("'", "''"))


def _sqlite_table_dump(model, connection):
    table = model._meta.db_table
    quoted_table = connection.ops.quote_name(table)
    cursor = connection.cursor()
    try:
        cursor.execute(
            "SELECT sql FROM sqlite_master WHERE type = %s AND name = %s",
            ["table", table],
        )
        row = cursor.fetchone()
        if not row or not row[0]:
            raise DatabaseDumpError(
                "The AuditLog table was not found in the SQLite database."
            )
        schema = re.sub(
            r"^CREATE\s+TABLE\s+",
            "CREATE TABLE IF NOT EXISTS ",
            row[0].strip(),
            count=1,
            flags=re.IGNORECASE,
        )
        yield (schema.rstrip(";") + ";\n").encode("utf-8")
        cursor.execute(
            "SELECT sql FROM sqlite_master "
            "WHERE type IN ('index', 'trigger') AND tbl_name = %s "
            "AND sql IS NOT NULL ORDER BY type, name",
            [table],
        )
        for schema_row in cursor.fetchall():
            if schema_row[0]:
                statement = re.sub(
                    r"^CREATE\s+(UNIQUE\s+)?(INDEX|TRIGGER)\s+",
                    lambda match: "CREATE {}{} IF NOT EXISTS ".format(
                        match.group(1) or "", match.group(2)
                    ),
                    schema_row[0].strip(),
                    count=1,
                    flags=re.IGNORECASE,
                )
                yield (statement.rstrip(";") + ";\n").encode("utf-8")

        cursor.execute("SELECT * FROM {} LIMIT 0".format(quoted_table))
        columns = [item[0] for item in cursor.description]
        quoted_columns = ", ".join(connection.ops.quote_name(name) for name in columns)
        cursor.execute("SELECT * FROM {}".format(quoted_table))
        yield b"BEGIN TRANSACTION;\n"
        while True:
            rows = cursor.fetchmany(500)
            if not rows:
                break
            for values in rows:
                literals = ", ".join(_sqlite_literal(value) for value in values)
                statement = "INSERT OR IGNORE INTO {} ({}) VALUES ({});\n".format(
                    quoted_table, quoted_columns, literals
                )
                yield statement.encode("utf-8")
        yield b"COMMIT;\n"
    finally:
        cursor.close()


def database_dump_response(model, extension="dump"):
    """Build a streamed, table-level dump for the configured default database."""
    alias = model._default_manager.db
    connection = connections[alias]
    vendor = connection.vendor

    if vendor == "postgresql":
        return _postgres_dump_response(model, connection, extension)
    if vendor == "mysql":
        return _mysql_dump_response(model, connection)
    if vendor == "sqlite":
        if extension not in ("sql", "dump"):
            raise DatabaseDumpError("SQLite table dumps use the .sql extension.")
        response = StreamingHttpResponse(
            _sqlite_table_dump(model, connection),
            content_type="application/sql; charset=utf-8",
        )
        response["Content-Disposition"] = 'attachment; filename="{}"'.format(
            _filename(model, "sql")
        )
        response["Cache-Control"] = "no-store"
        response["X-Content-Type-Options"] = "nosniff"
        response["X-Accel-Buffering"] = "no"
        return response

    raise DatabaseDumpError(
        "Native AuditLog dumps are currently supported for PostgreSQL, MySQL and SQLite. "
        "The configured database backend '{}' is not supported.".format(vendor)
    )
