"""Generate Peewee models for a Kingbase compatibility-mode database.

Run ``python -m peewee_kingbase.kingbase_pwiz --mode mysql --database mydb``.
Connection credentials are read from the environment and are never included
in the generated Python module.
"""

import argparse
import contextlib
import getpass
import io
import os
import sys

from peewee import UUIDField
from pwiz import print_header, print_models

from peewee_kingbase.playhouse.dialects import KingbaseMySQLDatabase
from peewee_kingbase.playhouse.dialects import KingbaseOracleDatabase
from peewee_kingbase.playhouse.dialects import KingbaseSQLServerDatabase
from peewee_kingbase.playhouse.kingbase_reflection import KingbaseIntrospector
from peewee_kingbase.playhouse.kingbase_base import ModeMismatchError


def render_models(database, tables=None, schema=None, include_views=False,
                  field_overrides=None, preserve_order=False,
                  ignore_unknown=False, legacy_naming=False,
                  info=False, command_line=None):
    """Return importable model source with environment-based connection data."""
    if isinstance(database, KingbaseMySQLDatabase):
        database_class = KingbaseMySQLDatabase
        database_key = 'KINGBASE_DB'
        port_key = 'KINGBASE_MYSQL_PORT'
    elif isinstance(database, KingbaseOracleDatabase):
        database_class = KingbaseOracleDatabase
        database_key = 'KINGBASE_ORACLE_DB'
        port_key = 'KINGBASE_ORACLE_PORT'
    elif isinstance(database, KingbaseSQLServerDatabase):
        database_class = KingbaseSQLServerDatabase
        database_key = 'KINGBASE_SQLSERVER_DB'
        port_key = 'KINGBASE_SQLSERVER_PORT'
    else:
        raise ValueError('Expected a Kingbase MySQL, Oracle or SQL Server database')

    introspector = KingbaseIntrospector.from_database(
        database, schema=schema, field_overrides=field_overrides)
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        if info:
            print_header(command_line or '', introspector)
        print_models(introspector, tables=tables,
                     preserve_order=preserve_order,
                     include_views=include_views,
                     ignore_unknown=ignore_unknown,
                     snake_case=not legacy_naming)
    lines = buffer.getvalue().splitlines()
    connection = (
        'database = %s(os.environ[%r], host=os.environ[%r], '
        'port=int(os.environ[%r]), user=os.environ[%r], '
        'password=os.environ[%r])' % (
            database_class.__name__, database_key, 'KINGBASE_HOST', port_key,
            'KINGBASE_USER', 'KINGBASE_PASSWORD'))
    for index, line in enumerate(lines):
        if line.startswith('database = '):
            lines[index] = connection
            break
    else:
        raise RuntimeError('pwiz did not generate a database declaration')
    import_at = next((index for index, line in enumerate(lines)
                      if line.startswith('from peewee import ')), None)
    if import_at is None:
        raise RuntimeError('pwiz did not generate Peewee model imports')
    lines.insert(import_at + 1, 'import os')
    lines.insert(import_at + 2, 'from peewee_kingbase.playhouse.dialects import %s' %
                 database_class.__name__)
    return '\n'.join(lines) + '\n'


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('-e', '--engine', '--mode', dest='mode',
                        choices=('mysql', 'oracle', 'sqlserver'), required=True)
    parser.add_argument('database_name', nargs='?', help='Database name (Peewee pwiz style)')
    parser.add_argument('--database', help='Database name (existing plugin form)')
    parser.add_argument('-H', '--host')
    parser.add_argument('-p', '--port', type=int)
    parser.add_argument('-u', '--user')
    parser.add_argument('-P', '--password', action='store_true',
                        help='Prompt for password as in Peewee pwiz')
    parser.add_argument('-s', '--schema')
    parser.add_argument('-t', '--tables', help='Comma-separated physical table names')
    parser.add_argument('-v', '--views', '--include-views',
                        dest='include_views', action='store_true')
    parser.add_argument('-i', '--info', action='store_true')
    parser.add_argument('-o', '--preserve-order', action='store_true')
    parser.add_argument('-I', '--ignore-unknown', action='store_true')
    parser.add_argument('-L', '--legacy-naming', action='store_true')
    parser.add_argument('--uuid-column', action='append', default=[],
                        metavar='TABLE.COLUMN',
                        help='Explicitly map a character column to UUIDField')
    args = parser.parse_args(argv)
    if args.database and args.database_name and args.database != args.database_name:
        parser.error('Positional database and --database disagree')
    database_name = args.database or args.database_name
    if not database_name:
        parser.error('Database name is required')

    port_key = {
        'mysql': 'KINGBASE_MYSQL_PORT',
        'oracle': 'KINGBASE_ORACLE_PORT',
        'sqlserver': 'KINGBASE_SQLSERVER_PORT',
    }[args.mode]
    database_class = {
        'mysql': KingbaseMySQLDatabase,
        'oracle': KingbaseOracleDatabase,
        'sqlserver': KingbaseSQLServerDatabase,
    }[args.mode]
    host = args.host or os.environ.get('KINGBASE_HOST')
    port = args.port or os.environ.get(port_key)
    user = args.user or os.environ.get('KINGBASE_USER')
    password = (getpass.getpass('Password: ') if args.password else
                os.environ.get('KINGBASE_PASSWORD'))
    missing = [key for key, value in (('KINGBASE_HOST', host),
               (port_key, port), ('KINGBASE_USER', user),
               ('KINGBASE_PASSWORD', password)) if not value]
    if missing:
        parser.error('Missing environment variable(s): %s' %
                     ', '.join(missing))
    overrides = {}
    for item in args.uuid_column:
        if '.' not in item:
            parser.error('--uuid-column must be TABLE.COLUMN')
        table, column = item.rsplit('.', 1)
        overrides[table, column] = UUIDField

    database = database_class(
        database_name, host=host, port=int(port), user=user, password=password)
    try:
        try:
            database.connect()
        except ModeMismatchError as exc:
            parser.error(str(exc))
        actual = str(database.execute_sql(
            'SHOW database_mode').fetchone()[0]).lower()
        if actual != args.mode:
            parser.error('Connected instance is %s mode, expected %s' %
                         (actual, args.mode))
        print(render_models(
            database,
            tables=[table.strip() for table in args.tables.split(',')
                    if table.strip()] if args.tables else None,
            schema=args.schema,
            include_views=args.include_views,
            field_overrides=overrides,
            preserve_order=args.preserve_order,
            ignore_unknown=args.ignore_unknown,
            legacy_naming=args.legacy_naming,
            info=args.info,
            command_line=' '.join(argv if argv is not None else sys.argv[1:])),
            end='')
    finally:
        if not database.is_closed():
            database.close()


if __name__ == '__main__':
    main()
