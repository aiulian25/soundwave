"""Copy an offline SQLite snapshot to a freshly migrated PostgreSQL staging database.

Run with the SoundWave image's Python, without starting the normal entrypoint:
    python /app/data/migrate_sqlite_to_pg.py

Both databases must be at this release's migrations. See docs/BACKUP_RESTORE.md.
This transfers database rows only. It never clears a destination or switches traffic.
"""
import os
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

import django
from django.db import DatabaseError, connection, models, transaction
from django.db.migrations.loader import MigrationLoader


SQLITE_PATH = Path('/app/data/db.sqlite3')
CATALOGS = {
    'django_content_type': 'SELECT id, app_label, model FROM django_content_type',
    'auth_permission': (
        'SELECT p.id, c.app_label, c.model, p.codename FROM auth_permission p '
        'JOIN django_content_type c ON c.id = p.content_type_id'
    ),
}


class MigrationRefused(Exception):
    """A precondition or verification failed. Messages must not contain row data."""


def catalog_ids(source, target, apps):
    """Match Django's post-migrate rows by meaning, never by installation-specific IDs."""
    expected = {'django_content_type': set(), 'auth_permission': set()}
    for model in apps.get_models():
        opts = model._meta
        key = (opts.app_label, opts.model_name)
        expected['django_content_type'].add(key)
        for action in opts.default_permissions:
            expected['auth_permission'].add((*key, f'{action}_{opts.model_name}'))
        for codename, _ in opts.permissions:
            expected['auth_permission'].add((*key, codename))

    mappings = {}
    for table, query in CATALOGS.items():
        target.execute(query)
        pg = {tuple(key): pk for pk, *key in target}
        sq = {tuple(key): pk for pk, *key in source.execute(query)}
        if pg.keys() != expected[table] or sq.keys() != pg.keys():
            raise MigrationRefused(f'Unexpected {table} entries. Check both Django catalogs.')
        mappings[table] = {pk: pg[key] for key, pk in sq.items()}
    return mappings


def preflight(source, target):
    # Some models live in separate modules. The final migration state also includes
    # implicit join tables, independently of which views the process has imported.
    loader = MigrationLoader(None)
    apps = loader.project_state().apps
    tables = {
        model._meta.db_table: model._meta
        for model in apps.get_models(include_auto_created=True)
        if model._meta.can_migrate(connection)
    }
    expected = set(tables) | {'django_migrations'}
    source_tables = {row[0] for row in source.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT GLOB 'sqlite_*'"
    )}
    if source_tables != expected:
        raise MigrationRefused('SQLite table inventory differs from this release.')
    # A search_path-only inventory can miss a populated schema in the same database.
    target.execute("""
        SELECT n.nspname = current_schema(), c.relname
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE c.relkind IN ('r', 'p', 'f', 'm')
          AND n.nspname NOT IN ('pg_catalog', 'information_schema')
          AND n.nspname !~ '^pg_'
    """)
    if set(target) != {(True, name) for name in expected}:
        raise MigrationRefused('Use a dedicated PostgreSQL staging database with only the current migrations.')

    # Exclude concurrent writers and a second importer between the empty check and commit.
    quote = connection.ops.quote_name
    names = ', '.join(quote(name) for name in sorted(expected))
    target.execute(f'LOCK TABLE {names} IN SHARE ROW EXCLUSIVE MODE NOWAIT')
    # Fail if a row policy would hide existing destination rows from the importer.
    target.execute('SET LOCAL row_security = off')
    history = 'SELECT app, name FROM django_migrations'
    target.execute(history)
    current = sorted(loader.disk_migrations)
    if sorted(target) != current or sorted(source.execute(history)) != current:
        raise MigrationRefused('Both databases must have exactly this release’s migrations applied.')

    inspector = connection.introspection
    for table, opts in tables.items():
        name = quote(table)
        if table not in CATALOGS:
            target.execute(f'SELECT 1 FROM {name} LIMIT 1')
            if target.fetchone():
                raise MigrationRefused(f'Destination table {table} is populated. Use a new staging database.')

        fields = opts.local_concrete_fields
        columns = {field.column for field in fields}
        info = source.execute(f'PRAGMA table_info({name})').fetchall()
        target.execute(f'SELECT * FROM {name} LIMIT 0')
        if {row[1] for row in info} != columns or {col[0] for col in target.description} != columns:
            raise MigrationRefused(f'Column mismatch for {table}.')
        source_key = [row[1] for row in info if row[5]]
        if source_key != [opts.pk.column] or inspector.get_primary_key_columns(target, table) != source_key:
            raise MigrationRefused(f'Primary key mismatch for {table}.')
        relations = {
            field.column: (field.target_field.column, field.related_model._meta.db_table)
            for field in fields if field.is_relation and field.db_constraint
        }
        source_relations = {
            row[3]: (row[4], row[2]) for row in source.execute(f'PRAGMA foreign_key_list({name})')
        }
        if source_relations != relations or inspector.get_relations(target, table) != relations:
            raise MigrationRefused(f'Foreign key mismatch for {table}.')

    if source.execute('PRAGMA foreign_key_check').fetchone():
        raise MigrationRefused('SQLite has a broken foreign key.')
    return tables, catalog_ids(source, target, apps)


def copy_table(source, target, opts, mappings):
    fields = opts.local_concrete_fields
    quote = connection.ops.quote_name
    table = quote(opts.db_table)
    columns = ', '.join(quote(field.column) for field in fields)
    placeholders = ', '.join(['%s'] * len(fields))
    insert = f'INSERT INTO {table} ({columns}) VALUES ({placeholders})'
    booleans = [i for i, field in enumerate(fields) if isinstance(field, models.BooleanField)]
    references = {
        i: mappings[field.related_model._meta.db_table]
        for i, field in enumerate(fields) if field.is_relation and field.related_model._meta.db_table in mappings
    }

    rows = source.execute(f'SELECT {columns} FROM {table} ORDER BY {quote(opts.pk.column)}')
    count = 0
    while batch := rows.fetchmany(500):
        values = []
        for row in batch:
            row = list(row)
            for i in booleans:
                if row[i] is not None:
                    if row[i] not in (0, 1):
                        raise MigrationRefused(f'Invalid boolean in {table}.')
                    row[i] = bool(row[i])
            for i, mapping in references.items():
                if row[i] is not None:
                    if row[i] not in mapping:
                        raise MigrationRefused(f'Unmatched Django catalog reference in {table}.')
                    row[i] = mapping[row[i]]
            values.append(row)
        target.executemany(insert, values)
        count += len(values)
    return count


def verify_and_restart(source, target, tables, counts):
    target.execute('SET CONSTRAINTS ALL IMMEDIATE')
    high_water = dict(source.execute('SELECT name, seq FROM sqlite_sequence'))
    quote = connection.ops.quote_name
    for table, count in counts.items():
        opts = tables[table]
        target.execute(f'SELECT COUNT(*) FROM {quote(table)}')
        if target.fetchone()[0] != count:
            raise MigrationRefused(f'Row count mismatch for {table}.')
        if not opts.auto_field:
            continue

        # RESTART rolls back with the copy, unlike setval. Preserve deleted SQLite IDs too.
        key = opts.pk.column
        target.execute(
            f'SELECT MAX({quote(key)}), pg_get_serial_sequence(%s, %s) FROM {quote(table)}',
            [table, key],
        )
        maximum, sequence = target.fetchone()
        last_id = high_water.get(table, 0)
        if not sequence or not isinstance(last_id, int):
            raise MigrationRefused(f'Invalid automatic sequence for {table}.')
        next_id = max(maximum or 0, last_id, 0) + 1
        target.execute(f'ALTER SEQUENCE {sequence} RESTART WITH {next_id}')
        # Check the position without consuming the first ID with nextval().
        target.execute(f'SELECT last_value, is_called FROM {sequence}')
        if target.fetchone() != (next_id, False):
            raise MigrationRefused(f'Sequence position mismatch for {table}.')


def migrate(sqlite_path):
    if connection.vendor != 'postgresql':
        raise MigrationRefused('The destination must be PostgreSQL.')
    uri = Path(sqlite_path).resolve().as_uri() + '?mode=ro'
    with closing(sqlite3.connect(uri, uri=True)) as source:
        source.execute('BEGIN')  # One consistent, read-only snapshot for every table.
        with transaction.atomic(), connection.cursor() as target:
            tables, mappings = preflight(source, target)
            target.execute('SET CONSTRAINTS ALL DEFERRED')
            counts = {
                table: copy_table(source, target, tables[table], mappings)
                for table in sorted(tables) if table not in CATALOGS
            }
            verify_and_restart(source, target, tables, counts)
    return counts


def main():
    if not SQLITE_PATH.is_file():
        sys.exit(f'ERROR: SQLite database not found at {SQLITE_PATH}')
    sys.path.insert(0, '/app/backend')
    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
    # A misconfigured target falls back to SQLite. Isolate its startup WAL hook
    # from the source until we can verify the actual configured backend.
    with TemporaryDirectory() as scratch:
        os.environ['DATA_DIR'] = scratch
        django.setup()
        try:
            counts = migrate(SQLITE_PATH)
        except MigrationRefused as exc:
            sys.exit(f'ERROR: {exc}')
        except (DatabaseError, sqlite3.Error) as exc:
            # Database diagnostics can include the full failing row.
            sys.exit(f'ERROR: migration failed ({type(exc).__name__}). Check the staging schema and source.')
    for table, count in counts.items():
        print(f'  {table}: {count} rows migrated')
    print('Migration complete!')


if __name__ == '__main__':
    main()
