"""SQL Server compatibility-mode dialect implementation."""

import re
from collections.abc import Mapping

from peewee import (AsIs, Cast, ColumnMetadata, Expression, Insert, OP,
                    PostgresqlDatabase, SQL, __exception_wrapper__, fn,
                    sort_models)

from .base import (KingbasePsycopgAdapter, _load_kingbase_driver,
                   _sqlserver_catalog_foreign_keys)
from .schema import KingbaseQuotedSchemaManager
from .shared_sql import KingbaseMergeCompiler, KingbasePgWireJSONMethods


def _decode_money(value):
    """Read numeric sys.money text, including optional locale decoration."""
    import decimal
    value = value.strip()
    negative = value.startswith('(') and value.endswith(')')
    if negative:
        value = value[1:-1].strip()
    value = re.sub(r'^[+\-]?[$￥¥€£]', lambda match: match.group().rstrip('$￥¥€£'), value)
    value = re.sub(r'[$￥¥€£]$', '', value).replace(',', '').strip()
    result = decimal.Decimal(value)
    return -result if negative else result


class KingbaseSQLServerCompiler(KingbaseMergeCompiler):
    merge_output_clause = True
    merge_mode = 'SQL Server'
    # This mode supports constant SELECT without Oracle's DUAL table.
    merge_source_suffix = ''

    def sql(self, obj):
        if (isinstance(obj, Insert) and self._is_replace_insert(obj) and
                not getattr(obj._on_conflict, '_conflict_target', None)):
            raise ValueError(
                'SQL Server REPLACE requires an explicit conflict_target; '
                'implicit delete-and-insert replacement is not supported.')
        if isinstance(obj, Expression) and obj.op in (OP.REGEXP, OP.IREGEXP):
            # SQL Server mode's ~ operator ignores case even with a C
            # collation. regexp_match honors the explicit c/i flag.
            flag = 'c' if obj.op == OP.REGEXP else 'i'
            return self.sql(fn.regexp_match(obj.lhs, obj.rhs, flag).is_null(False))
        if isinstance(obj, Cast) and isinstance(obj._cast, str) and \
                obj._cast.lower() == 'text':
            return (self.literal('CAST(').sql(obj.node)
                    .literal(' AS VARCHAR(MAX))'))
        if isinstance(obj, Expression) and obj.op == OP.CONCAT:
            return (self.literal('CONCAT(').sql(obj.lhs)
                    .literal(', ').sql(obj.rhs).literal(')'))
        return super(KingbaseSQLServerCompiler, self).sql(obj)


class KingbaseSQLServerJSONMethods(KingbasePgWireJSONMethods):
    def _path_array(self, keys):
        # SQL Server mode accepts the PostgreSQL jsonb path functions, but
        # its parser rejects the ARRAY[...] and text[] syntax. The unknown
        # string literal is resolved by the function/operator as text[].
        parts = ['"%s"' % str(key).replace('\\', '\\\\').replace('"', '\\"')
                 for key in keys]
        return AsIs('{%s}' % ','.join(parts), False)

    def has_keys(self, field, keys, key_list):
        return Expression(self.extract(field, keys), '?&',
                          self._path_array(key_list))

    def has_any_keys(self, field, keys, key_list):
        return Expression(self.extract(field, keys), '?|',
                          self._path_array(key_list))


class KingbaseSQLServerSchemaManager(KingbaseQuotedSchemaManager):
    """SQL Server mode shares quoted DDL and deferred-FK ordering."""


class KingbaseSQLServerDatabase(PostgresqlDatabase):
    """KingbaseES SQL Server compatibility mode over the PostgreSQL wire.

    Keep Peewee's PostgreSQL expression and connection machinery where the
    server accepts it, while using the Kingbase schema path for deferred
    foreign keys and explicit unique constraints.
    """

    field_types = dict(PostgresqlDatabase.field_types,
                       AUTO='INTEGER IDENTITY(1,1)',
                       BIGAUTO='BIGINT IDENTITY(1,1)',
                       DATETIME='DATETIME2',
                       TEXT='VARCHAR(MAX)')
    context_class = KingbaseSQLServerCompiler
    psycopg2_adapter = psycopg3_adapter = KingbasePsycopgAdapter
    # The SQL Server compatibility instance accepts ILIKE. Preserve Peewee's
    # case-insensitive ilike() semantics instead of rewriting it to LIKE.
    json_methods = KingbaseSQLServerJSONMethods
    schema_class = KingbaseSQLServerSchemaManager
    @property
    def schema_migrator_class(self):
        from peewee_kingbase.playhouse.migrate import KingbaseSQLServerMigrator
        return KingbaseSQLServerMigrator

    def begin(self, isolation_level=None):
        if self.is_closed():
            self.connect()
        if isolation_level is None:
            isolation_level = self._isolation_level
        statement = 'BEGIN TRANSACTION'
        if isolation_level:
            txn_type = self._adapter.isolation_level_str(isolation_level)
            statement += ' ISOLATION LEVEL %s' % txn_type
        with __exception_wrapper__:
            self.cursor().execute(statement)

    def execute_sql(self, sql, params=None):
        # ksycopg2 adapts datetime as ::timestamp, which is the SQL Server
        # rowversion type. Quote each value with ksycopg2 before changing its
        # type annotation to datetime2.
        if params:
            import datetime
            _, extensions, _ = _load_kingbase_driver()
            AsIs, adapt = extensions.AsIs, extensions.adapt
            def convert(value):
                if not isinstance(value, datetime.datetime):
                    return value
                quoted = adapt(value).getquoted().decode()
                if quoted.endswith('::timestamp'):
                    quoted = quoted[:-len('::timestamp')] + '::datetime2'
                return AsIs(quoted)
            if isinstance(params, Mapping):
                params = {key: convert(value) for key, value in params.items()}
            else:
                params = type(params)(convert(value) for value in params)
        return super(KingbaseSQLServerDatabase, self).execute_sql(sql, params)

    def _initialize_connection(self, conn):
        # SQL Server compatibility types use sys.* OIDs. The PostgreSQL wire
        # driver otherwise returns their numeric and temporal values as text.
        import datetime
        import decimal
        import uuid
        _, extensions, _ = _load_kingbase_driver()
        new_type, register_type = extensions.new_type, extensions.register_type

        def parse_datetime(value, _):
            # datetime2 may carry seven fractional digits; Python stores six.
            return datetime.datetime.fromisoformat(
                re.sub(r'(\.\d{6})\d+', r'\1', value))

        def parse_time(value, _):
            return datetime.time.fromisoformat(
                re.sub(r'(\.\d{6})\d+', r'\1', value))

        readers = {
            'tinyint': lambda value, _: int(value),
            'smallint': lambda value, _: int(value),
            'int': lambda value, _: int(value),
            'bigint': lambda value, _: int(value),
            'bit': lambda value, _: value.strip().lower() not in (
                '0', 'false', 'f'),
            'numeric': lambda value, _: decimal.Decimal(value),
            'money': lambda value, _: _decode_money(value),
            'smallmoney': lambda value, _: _decode_money(value),
            'real': lambda value, _: float(format(float(value), '.7g')),
            'float': lambda value, _: float(value),
            'date': lambda value, _: datetime.date.fromisoformat(value),
            'time': parse_time,
            'datetime': parse_datetime,
            'datetime2': parse_datetime,
            'smalldatetime': parse_datetime,
            'uniqueidentifier': lambda value, _: uuid.UUID(value),
        }
        cursor = conn.cursor()
        try:
            cursor.execute(
                'SELECT t.typname, t.oid FROM pg_catalog.pg_type t '
                'JOIN pg_catalog.pg_namespace n ON n.oid = t.typnamespace '
                'WHERE n.nspname = %s', ('sys',))
            for name, oid in cursor.fetchall():
                reader = readers.get(name)
                if reader is not None:
                    register_type(new_type((oid,), 'KES_SQLSERVER_' + name,
                                           lambda value, cur, fn=reader:
                                           None if value is None else fn(value, cur)),
                                  conn)
            # Expression-index DDL on V9R4C19 requires ARITHABORT ON. Peewee
            # can issue that DDL through create_index(), migrations, or model
            # creation, so initialize every SQL Server-mode physical session
            # before any of those paths use it. This is a session-wide setting;
            # ordinary CRUD does not require it. A failed SET propagates to
            # the caller rather than silently changing the DDL behavior.
            cursor.execute('SET arithabort ON')
        finally:
            cursor.close()

    def _schema(self, schema):
        # SQL Server compatibility instances may use either dbo or public as
        # their physical default namespace.  Reflect the session's actual
        # search path instead of assuming dbo for every deployment.
        if schema is not None:
            return schema
        return self.execute_sql('SELECT current_schema()').fetchone()[0]

    def _normalize_schema_name(self, schema=None):
        return self._schema(schema)

    def extract_date(self, date_part, date_field):
        if date_part.lower() == 'second':
            return (fn.DATEPART('second', date_field) +
                    fn.DATEPART('microsecond', date_field) / 1000000.0)
        return fn.DATEPART(date_part, date_field)

    def truncate_date(self, date_part, date_field):
        # Milliseconds since year 2000 overflow SQL Server's 32-bit DATEDIFF.
        # Use a date-local base for milliseconds and a second-local base for
        # finer parts so both DATEDIFF and DATEADD stay inside 32-bit bounds.
        unit = date_part.lower()
        day_start = Cast(Cast(date_field, 'date'), 'datetime2')
        if unit in ('microsecond', 'nanosecond'):
            base = fn.DATEADD('second',
                              fn.DATEDIFF('second', day_start, date_field),
                              day_start)
        elif unit == 'millisecond':
            base = day_start
        else:
            base = SQL("CAST('2000-01-01' AS datetime2)")
        return fn.DATEADD(date_part,
                          fn.DATEDIFF(date_part, base, date_field), base)

    def to_timestamp(self, date_field):
        base = SQL("CAST('1970-01-01' AS datetime2)")
        return fn.DATEDIFF_BIG('second', base, date_field)

    def from_timestamp(self, date_field):
        base = SQL("CAST('1970-01-01' AS datetime2)")
        return fn.DATEADD('second', date_field, base)

    def get_tables(self, schema=None):
        return super(KingbaseSQLServerDatabase, self).get_tables(self._schema(schema))

    def get_views(self, schema=None):
        return super(KingbaseSQLServerDatabase, self).get_views(self._schema(schema))

    def get_indexes(self, table, schema=None):
        return super(KingbaseSQLServerDatabase, self).get_indexes(
            table, self._schema(schema))

    def get_primary_keys(self, table, schema=None):
        # In SQL Server mode the information_schema key-column view can omit
        # IDENTITY-backed primary keys. Read the ordered constraint columns
        # from the underlying catalog, as with foreign-key reflection.
        cursor = self.execute_sql(
            'SELECT a.attname FROM pg_catalog.pg_constraint c '
            'JOIN pg_catalog.pg_class t ON t.oid = c.conrelid '
            'JOIN pg_catalog.pg_namespace n ON n.oid = t.relnamespace '
            'JOIN unnest(c.conkey) WITH ORDINALITY AS ck(attnum, ord) ON TRUE '
            'JOIN pg_catalog.pg_attribute a ON a.attrelid = t.oid '
            'AND a.attnum = ck.attnum '
            "WHERE c.contype = 'p' AND t.relname = %s AND n.nspname = %s "
            'ORDER BY ck.ord', (table, self._schema(schema)))
        return [name for name, in cursor.fetchall()]

    def get_foreign_keys(self, table, schema=None):
        return _sqlserver_catalog_foreign_keys(self, table,
                                               self._schema(schema))

    def get_columns(self, table, schema=None):
        schema = self._schema(schema)
        cursor = self.execute_sql(
            'SELECT c.column_name, c.is_nullable, c.data_type, '
            'c.column_default, '
            'pg_catalog.format_type(a.atttypid, a.atttypmod), a.attidentity '
            'FROM information_schema.columns c '
            'JOIN pg_catalog.pg_namespace n ON n.nspname = c.table_schema '
            'JOIN pg_catalog.pg_class t ON t.relname = c.table_name '
            'AND t.relnamespace = n.oid '
            'JOIN pg_catalog.pg_attribute a ON a.attrelid = t.oid '
            'AND a.attname = c.column_name '
            'WHERE c.table_name = %s AND c.table_schema = %s '
            'AND NOT a.attisdropped ORDER BY c.ordinal_position',
            (table, schema))
        pks = set(self.get_primary_keys(table, schema))
        return [ColumnMetadata(name,
                               'text' if full_type == 'sys.text' else data_type,
                               nullable == 'YES', name in pks, table, default,
                               'text' if full_type == 'sys.text' else full_type,
                               bool(identity) or bool(default and
                                   str(default).startswith('nextval(')))
                for name, nullable, data_type, default, full_type, identity
                in cursor.fetchall()]

    def create_tables(self, models, **options):
        from .schema import create_kingbase_tables
        create_kingbase_tables(self, models, options)

    def execute(self, query, **context_options):
        # SQL Server IDENTITY normally rejects an explicitly supplied key.
        # Peewee's insert_many and insert_from tests exercise this supported
        # model operation, so enable it only for that insert and connection.
        pk = (getattr(getattr(query.table, '_meta', None), 'primary_key', None)
              if isinstance(query, Insert) else None)
        columns = getattr(query, '_columns', None)
        if pk and columns:
            explicit_pk = any(getattr(column, 'column_name', column) ==
                              pk.column_name for column in columns)
        elif pk and isinstance(query._insert, Mapping):
            explicit_pk = any(getattr(column, 'column_name', column) ==
                              pk.column_name for column in query._insert)
        elif (pk and isinstance(query._insert, (list, tuple)) and query._insert and
              isinstance(query._insert[0], Mapping)):
            explicit_pk = any(getattr(column, 'column_name', column) ==
                              pk.column_name for column in query._insert[0])
        else:
            explicit_pk = False
        if explicit_pk and getattr(pk, 'auto_increment', False):
            meta = query.table._meta
            table = '"%s"' % meta.table_name.replace('"', '""')
            if meta.schema:
                table = '"%s".%s' % (meta.schema.replace('"', '""'), table)
            self.execute_sql('SET IDENTITY_INSERT %s ON' % table)
            try:
                # After a failed INSERT the transaction may reject the OFF
                # statement. A savepoint restores it before cleanup, while
                # preserving the original INSERT exception for the caller.
                if self.in_transaction():
                    with self.savepoint():
                        cursor = super(KingbaseSQLServerDatabase, self).execute(
                            query, **context_options)
                else:
                    cursor = super(KingbaseSQLServerDatabase, self).execute(
                        query, **context_options)
            finally:
                self.execute_sql('SET IDENTITY_INSERT %s OFF' % table)
        else:
            cursor = super(KingbaseSQLServerDatabase, self).execute(
                query, **context_options)
        return cursor
