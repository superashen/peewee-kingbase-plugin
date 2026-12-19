"""Shared Kingbase wire-driver and catalog support."""
import os
import ctypes
import json
import re
from collections.abc import Mapping


def _preload_kingbase_client_libs():
    """
    Ensure Kingbase client shared libraries are loaded before importing the
    ksycopg2 C-extension, so we can run without system-wide ldconfig changes.
    """
    candidates = []
    import importlib.util
    driver_spec = importlib.util.find_spec('ksycopg2')
    locations = getattr(driver_spec, 'submodule_search_locations', ()) or ()
    candidates.extend(os.path.join(p, 'libkci.so.5') for p in locations)
    # Also respect explicit LD_LIBRARY_PATH if user set it.
    ld_library_path = os.environ.get('LD_LIBRARY_PATH') or ''
    for entry in [p for p in ld_library_path.split(':') if p]:
        candidates.append(os.path.join(entry, 'libkci.so.5'))

    # Attempt to preload first existing candidate.
    mode = getattr(ctypes, 'RTLD_GLOBAL', 0)
    last_err = None
    for path in candidates:
        if os.path.exists(path):
            try:
                ctypes.CDLL(path, mode=mode)
                return
            except OSError as exc:
                last_err = exc

    if last_err is not None:
        raise ImportError(
            'Failed to preload Kingbase client library libkci.so.5 from: %r '
            '(last error: %s)' % (candidates, last_err))


from peewee import Alias
from peewee import AsIs
from peewee import Cast
from peewee import Case
from peewee import ColumnMetadata
from peewee import CompositeKey
from peewee import Context
from peewee import Database
from peewee import DatabaseError
from peewee import EnclosedNodeList
from peewee import Expression
from peewee import Field
from peewee import fn
from peewee import ForeignKeyField
from peewee import ForeignKeyMetadata
from peewee import Join
from peewee import JOIN
from peewee import Model
from peewee import ModelIndex
from peewee import MySQLDatabase
from peewee import MySQLJSONMethods
from peewee import NodeList
from peewee import OP
from peewee import PostgresqlDatabase
from peewee import PostgresqlJSONMethods
from peewee import Psycopg2Adapter
from peewee import SQL
from peewee import Value
from peewee import Insert
from peewee import IndexMetadata
from peewee import ImproperlyConfigured
from peewee import SchemaManager
from peewee import SelectBase
from peewee import ViewMetadata
from peewee import _truncate_constraint_name
from peewee import __exception_wrapper__
from peewee import ensure_tuple
from peewee import is_model
from peewee import sort_models



VALID_MODES = ('mysql', 'oracle', 'sqlserver')


class ModeMismatchError(ValueError):
    """The selected dialect does not match the connected Kingbase instance."""


def normalize_mode(mode):
    if not isinstance(mode, str) or mode.lower() not in VALID_MODES:
        raise ValueError('mode must be mysql, oracle or sqlserver')
    return mode.lower()


def _load_kingbase_driver():
    """Load the separately installed Kingbase synchronous driver on demand."""
    try:
        _preload_kingbase_client_libs()
        import ksycopg2
        from ksycopg2 import extensions, extras
    except ImportError as exc:
        raise ImproperlyConfigured(
            'Kingbase synchronous connections require the separately '
            'installed ksycopg2 driver and its matching libkci client '
            'library.') from exc
    return ksycopg2, extensions, extras


class KingbasePsycopgAdapter(Psycopg2Adapter):
    """Peewee's PostgreSQL-wire adapter backed by Kingbase's own driver."""

    def __init__(self):
        super(KingbasePsycopgAdapter, self).__init__()
        # The async subclasses also construct a synchronous database object;
        # defer requiring ksycopg2 until a synchronous connection is opened.
        try:
            _, _, extras = _load_kingbase_driver()
        except ImproperlyConfigured:
            pass
        else:
            self.json_type = self.jsonb_type = extras.Json

    def check_driver(self):
        _load_kingbase_driver()

    def get_binary_type(self):
        driver, _, _ = _load_kingbase_driver()
        return driver.Binary

    def connect(self, db, **params):
        driver, extensions, extras = _load_kingbase_driver()
        if db.database.startswith('postgresql://'):
            params.setdefault('dsn', db.database)
        else:
            params.setdefault('dbname', db.database)
        conn = driver.connect(**params)
        try:
            self.json_type = self.jsonb_type = extras.Json
            if db._register_unicode:
                extensions.register_type(extensions.UNICODE, conn)
                extensions.register_type(extensions.UNICODEARRAY, conn)
            if db._encoding:
                conn.set_client_encoding(db._encoding)
        except BaseException:
            conn.close()
            raise
        return conn

    def is_connection_usable(self, conn):
        _, extensions, _ = _load_kingbase_driver()
        return conn.get_transaction_status() < extensions.TRANSACTION_STATUS_INERROR

    def is_connection_reusable(self, conn):
        _, extensions, _ = _load_kingbase_driver()
        status = conn.get_transaction_status()
        if status == extensions.TRANSACTION_STATUS_UNKNOWN:
            return False
        elif status == extensions.TRANSACTION_STATUS_INERROR:
            conn.reset()
        elif status != extensions.TRANSACTION_STATUS_IDLE:
            conn.rollback()
        return True

    def is_connection_closed(self, conn):
        _, extensions, _ = _load_kingbase_driver()
        status = conn.get_transaction_status()
        if status == extensions.TRANSACTION_STATUS_UNKNOWN:
            return True
        elif status != extensions.TRANSACTION_STATUS_IDLE:
            conn.rollback()
        return False


class KingbaseBaseDatabase(Database):
    """Shared KES DB-API boundary without claiming a PostgreSQL SQL dialect.

    The reused Peewee methods below operate on catalog or DB-API contracts;
    the three concrete dialects supply their own SQL syntax and type mapping.
    Keeping the actual base as ``Database`` avoids accidental dispatch through
    Peewee's PostgreSQL or MySQL factories.
    """

    field_types = dict(PostgresqlDatabase.field_types)
    operations = dict(PostgresqlDatabase.operations)
    param = PostgresqlDatabase.param
    json_methods = PostgresqlDatabase.json_methods
    compound_select_parentheses = PostgresqlDatabase.compound_select_parentheses
    for_update = PostgresqlDatabase.for_update
    nulls_ordering = PostgresqlDatabase.nulls_ordering
    returning_clause = PostgresqlDatabase.returning_clause
    sequences = PostgresqlDatabase.sequences
    psycopg2_adapter = psycopg3_adapter = KingbasePsycopgAdapter
    kes_mode = None

    def bind(self, models, bind_refs=True, bind_backrefs=True):
        """Apply the selected dialect schema to ordinary Peewee models."""
        models = tuple(models)
        super().bind(models, bind_refs=bind_refs,
                     bind_backrefs=bind_backrefs)
        for model in models:
            if type(model._schema) is SchemaManager:
                model._schema = self.schema_class(model, database=self)

    def init(self, database, register_unicode=True, encoding=None,
             isolation_level=None, **kwargs):
        self._register_unicode = register_unicode
        self._encoding = encoding
        self._adapter = self.psycopg2_adapter()
        self._isolation_level = self._adapter.isolation_level_int(
            isolation_level)
        Database.init(self, database, **kwargs)

    # Peewee's PostgreSQL class already implements the common KES catalog and
    # DB-API operations. Reuse those methods explicitly, not its class type:
    # mode-specific overrides below remain visible to normal method lookup.
    _connect = PostgresqlDatabase._connect
    _set_server_version = PostgresqlDatabase._set_server_version
    is_connection_usable = PostgresqlDatabase.is_connection_usable
    last_insert_id = PostgresqlDatabase.last_insert_id
    begin = PostgresqlDatabase.begin
    get_tables = PostgresqlDatabase.get_tables
    get_views = PostgresqlDatabase.get_views
    get_indexes = PostgresqlDatabase.get_indexes
    get_columns = PostgresqlDatabase.get_columns
    get_primary_keys = PostgresqlDatabase.get_primary_keys
    get_foreign_keys = PostgresqlDatabase.get_foreign_keys
    sequence_exists = PostgresqlDatabase.sequence_exists
    get_binary_type = PostgresqlDatabase.get_binary_type
    conflict_statement = PostgresqlDatabase.conflict_statement
    conflict_update = PostgresqlDatabase.conflict_update
    extract_date = PostgresqlDatabase.extract_date
    truncate_date = PostgresqlDatabase.truncate_date
    interval = PostgresqlDatabase.interval
    to_timestamp = PostgresqlDatabase.to_timestamp
    from_timestamp = PostgresqlDatabase.from_timestamp
    get_noop_select = PostgresqlDatabase.get_noop_select
    set_time_zone = PostgresqlDatabase.set_time_zone
    set_isolation_level = PostgresqlDatabase.set_isolation_level

    def _initialize_connection(self, conn):
        cursor = None
        try:
            cursor = conn.cursor()
            cursor.execute('SHOW database_mode')
            row = cursor.fetchone()
            actual = str(row[0]).lower().strip() if row else None
            if actual != self.kes_mode:
                raise ModeMismatchError(
                    'selected mode %r does not match instance mode %r' %
                    (self.kes_mode, actual))
            cursor.close()
            cursor = None
            super()._initialize_connection(conn)
        except BaseException:
            if cursor is not None:
                try:
                    cursor.close()
                except Exception:
                    pass
            try:
                if hasattr(self, '_in_use'):
                    self._close(conn, close_conn=True)
                else:
                    conn.close()
            finally:
                self._state.reset()
            raise


def _reflected_full_type(data_type, char_length=None, precision=None,
                         scale=None):
    """Keep Peewee 4.2's reflected field length and precision information."""
    full_type = str(data_type)
    if '(' in full_type:
        return full_type
    base = full_type.lower()
    if base in ('char', 'character', 'varchar', 'varchar2',
                'character varying', 'nchar', 'nvarchar2') and char_length:
        return '%s(%s)' % (full_type, char_length)
    if base in ('decimal', 'numeric', 'number') and precision:
        if scale is not None:
            return '%s(%s,%s)' % (full_type, precision, scale)
        return '%s(%s)' % (full_type, precision)
    return full_type


def _catalog_column_details(database, table, schema):
    """Read physical type and identity flags absent from compatibility views."""
    cursor = database.execute_sql(
        'SELECT a.attname, pg_catalog.format_type(a.atttypid, a.atttypmod), '
        'a.attidentity FROM pg_catalog.pg_attribute a '
        'JOIN pg_catalog.pg_class t ON t.oid = a.attrelid '
        'JOIN pg_catalog.pg_namespace n ON n.oid = t.relnamespace '
        'WHERE t.relname = %s AND n.nspname = %s '
        'AND a.attnum > 0 AND NOT a.attisdropped', (table, schema))
    return {name: (full_type, bool(identity))
            for name, full_type, identity in cursor.fetchall()}


def _catalog_foreign_keys(database, table, schema):
    """Use one catalog constraint per key instead of duplicated ALL_* rows."""
    cursor = database.execute_sql(
        'SELECT a.attname, rt.relname, ra.attname, c.conname, '
        'c.confdeltype, c.confupdtype '
        'FROM pg_catalog.pg_constraint c '
        'JOIN pg_catalog.pg_class t ON t.oid = c.conrelid '
        'JOIN pg_catalog.pg_namespace n ON n.oid = t.relnamespace '
        'JOIN pg_catalog.pg_class rt ON rt.oid = c.confrelid '
        'JOIN generate_subscripts(c.conkey, 1) AS ord(i) ON TRUE '
        'JOIN pg_catalog.pg_attribute a ON a.attrelid = t.oid '
        'AND a.attnum = c.conkey[ord.i] '
        'JOIN pg_catalog.pg_attribute ra ON ra.attrelid = rt.oid '
        'AND ra.attnum = c.confkey[ord.i] '
        "WHERE c.contype = 'f' AND t.relname = %s AND n.nspname = %s "
        'ORDER BY c.conname, ord.i', (table, schema))
    actions = {'a': 'NO ACTION', 'r': 'RESTRICT', 'c': 'CASCADE',
               'n': 'SET NULL', 'd': 'SET DEFAULT'}
    return [ForeignKeyMetadata(column, dest_table, dest_column, table,
                               name, actions[delete], actions[update])
            for column, dest_table, dest_column, name, delete, update
            in cursor.fetchall()]


def _sqlserver_catalog_foreign_keys(database, table, schema):
    # SQL Server compatibility parsing rejects c.conkey[ord.i]. Pair the
    # source and target attribute numbers by their unnest ordinal instead.
    cursor = database.execute_sql(
        'SELECT a.attname, rt.relname, ra.attname, c.conname, '
        'c.confdeltype, c.confupdtype '
        'FROM pg_catalog.pg_constraint c '
        'JOIN pg_catalog.pg_class t ON t.oid = c.conrelid '
        'JOIN pg_catalog.pg_namespace n ON n.oid = t.relnamespace '
        'JOIN pg_catalog.pg_class rt ON rt.oid = c.confrelid '
        'JOIN unnest(c.conkey) WITH ORDINALITY AS ck(attnum, ord) ON TRUE '
        'JOIN unnest(c.confkey) WITH ORDINALITY AS rk(attnum, ord) '
        'ON rk.ord = ck.ord '
        'JOIN pg_catalog.pg_attribute a ON a.attrelid = t.oid '
        'AND a.attnum = ck.attnum '
        'JOIN pg_catalog.pg_attribute ra ON ra.attrelid = rt.oid '
        'AND ra.attnum = rk.attnum '
        "WHERE c.contype = 'f' AND t.relname = %s AND n.nspname = %s "
        'ORDER BY c.conname, ck.ord', (table, schema))
    actions = {'a': 'NO ACTION', 'r': 'RESTRICT', 'c': 'CASCADE',
               'n': 'SET NULL', 'd': 'SET DEFAULT'}
    return [ForeignKeyMetadata(column, dest_table, dest_column, table,
                               name, actions[delete], actions[update])
            for column, dest_table, dest_column, name, delete, update
            in cursor.fetchall()]


def _mysql_reflected_full_type(data_type, char_length, precision, scale):
    """Expose MySQL-compatible declarations despite PostgreSQL catalog types."""
    base = str(data_type).lower()
    if base in ('boolean', 'bool'):
        return 'tinyint(1)'
    if base in ('numeric', 'number'):
        base = 'decimal'
    return _reflected_full_type(base, char_length, precision, scale)


def _field_unique_index(index, model):
    """Identify Peewee's implicit, single-field UNIQUE index."""
    if not isinstance(index, ModelIndex) or not index._unique:
        return False
    if len(index._expressions) != 1:
        return False
    field = index._expressions[0]
    if not getattr(field, 'unique', False) or field.primary_key:
        return False
    if field.model is not model or field.index_type is not None:
        return False
    return index._name == ModelIndex(model, (field,), unique=True)._name


def _schema_index_exists(schema, name):
    meta = schema.model._meta
    name = _catalog_identifier(name)
    return any(index.name == name for index in schema.database.get_indexes(
        meta.table_name, meta.schema))


def _execute_with_ddl_savepoint(database, operation, safe):
    # A failed statement aborts a PostgreSQL-wire transaction. Recover it
    # before the caller checks the catalog for a concurrent safe=True create.
    if safe and database.in_transaction():
        with database.savepoint():
            return operation()
    return operation()


def _create_kingbase_indexes(schema, safe, skip_field_uniques=False):
    """Create indexes once; a UNIQUE constraint covers simple unique fields."""
    meta = schema.model._meta
    existing = ({index.name for index in schema.database.get_indexes(
        meta.table_name, meta.schema)} if safe else set())
    for index in schema.model._meta.fields_to_index():
        if skip_field_uniques and _field_unique_index(index, schema.model):
            continue
        name = getattr(index, '_name', None)
        catalog_name = _catalog_identifier(name) if name else None
        if safe and catalog_name in existing:
            continue
        try:
            _execute_with_ddl_savepoint(
                schema.database,
                lambda: schema.database.execute(
                    schema._create_index(index, safe=safe)), safe)
        except DatabaseError:
            if safe and name:
                try:
                    if _schema_index_exists(schema, name):
                        continue
                except DatabaseError:
                    pass  # Preserve the original DDL error.
            raise
        if catalog_name:
            existing.add(catalog_name)


def _schema_constraint_exists(schema, name, kind):
    meta = schema.model._meta
    database = schema.database
    if getattr(database, 'kes_mode', None) == 'oracle':
        # Oracle's logical PUBLIC owner maps to the physical public catalog.
        namespace = ('public' if meta.schema is None or
                     str(meta.schema).lower() == 'public' else meta.schema)
    else:
        normalize = getattr(database, '_normalize_schema_name', None)
        namespace = normalize(meta.schema) if normalize else (meta.schema or 'public')
    cursor = schema.database.execute_sql(
        'SELECT 1 FROM pg_catalog.pg_constraint c '
        'JOIN pg_catalog.pg_class t ON t.oid = c.conrelid '
        'JOIN pg_catalog.pg_namespace n ON n.oid = t.relnamespace '
        'WHERE (LOWER(c.conname) = LOWER(%s) '
        'OR LOWER(c.conname) = LOWER(%s)) '
        'AND c.contype = %s '
        'AND t.relname = %s AND n.nspname = %s',
        (name, _catalog_identifier(name), kind, meta.table_name, namespace))
    return cursor.fetchone() is not None


def _catalog_identifier(name):
    return str(name).encode('utf-8')[:63].decode('utf-8', 'ignore')


def _catalog_foreign_key_name(field):
    return _truncate_constraint_name(field.get_constraint_name())


class KingbaseDeferredSchemaManager(SchemaManager):
    """Create unique constraints before adding deferred foreign keys."""

    def _create_table(self, safe=True, **options):
        # Peewee 4.2.6 always emits non-deferred foreign keys inline.  Kingbase
        # needs them after the referenced UNIQUE constraint has been created.
        is_temp = options.pop('temporary', False)
        ctx = self._create_context()
        ctx.literal('CREATE TEMPORARY TABLE ' if is_temp else 'CREATE TABLE ')
        if safe:
            ctx.literal('IF NOT EXISTS ')
        ctx.sql(self.model).literal(' ')

        columns = []
        constraints = []
        meta = self.model._meta
        if meta.composite_key:
            pk_columns = [meta.fields[field_name].column
                          for field_name in meta.primary_key.field_names]
            constraints.append(NodeList((SQL('PRIMARY KEY'),
                                         EnclosedNodeList(pk_columns))))

        for field in meta.sorted_fields:
            columns.append(field.ddl(ctx))

        if meta.constraints:
            constraints.extend(meta.constraints)
        constraints.extend(self._create_table_option_sql(options))
        ctx.sql(EnclosedNodeList(columns + constraints))

        if meta.table_settings is not None:
            for setting in ensure_tuple(meta.table_settings):
                if not isinstance(setting, str):
                    raise ValueError('table_settings must be strings')
                ctx.literal(' ').literal(setting)

        extra_opts = []
        if meta.strict_tables:
            extra_opts.append('STRICT')
        if meta.without_rowid:
            extra_opts.append('WITHOUT ROWID')
        if extra_opts:
            ctx.literal(' %s' % ', '.join(extra_opts))
        return ctx

    def _foreign_key_fields(self):
        return [field for field in self.model._meta.sorted_fields
                if isinstance(field, ForeignKeyField) and not field.deferred]

    def _unique_constraint_sql(self, table, name, column):
        raise NotImplementedError

    def ensure_unique_constraints(self, safe=True):
        meta = self.model._meta
        table = meta.table_name
        for field in meta.sorted_fields:
            if not field.unique or field.primary_key:
                continue
            name = ModelIndex(self.model, (field,), unique=True)._name
            legacy_name = _catalog_identifier(
                '%s_%s_key' % (table, field.column_name))
            if safe and (_schema_constraint_exists(self, name, 'u') or
                         _schema_constraint_exists(self, legacy_name, 'u')):
                continue
            sql = self._unique_constraint_sql(table, name, field.column_name)
            try:
                _execute_with_ddl_savepoint(
                    self.database, lambda: self.database.execute_sql(sql), safe)
            except DatabaseError:
                if safe:
                    try:
                        if _schema_constraint_exists(self, name, 'u'):
                            continue
                    except DatabaseError:
                        pass  # Preserve the original DDL error.
                raise

    def create_deferred_foreign_keys(self, safe=True):
        for field in self._foreign_key_fields():
            name = _catalog_foreign_key_name(field)
            if safe and _schema_constraint_exists(self, name, 'f'):
                continue
            try:
                _execute_with_ddl_savepoint(
                    self.database, lambda: self.create_foreign_key(field), safe)
            except DatabaseError:
                if safe:
                    try:
                        if _schema_constraint_exists(self, name, 'f'):
                            continue
                    except DatabaseError:
                        pass  # Preserve the original DDL error.
                raise

    def create_indexes(self, safe=True, skip_field_uniques=False):
        _create_kingbase_indexes(self, safe, skip_field_uniques)

    def create_all(self, safe=True, **table_options):
        self.create_sequences()
        self.create_table(safe, **table_options)
        self.create_indexes(safe=safe, skip_field_uniques=True)
        self.ensure_unique_constraints(safe=safe)
        self.create_deferred_foreign_keys(safe=safe)


class KingbaseQuotedSchemaManager(KingbaseDeferredSchemaManager):
    """Shared quoted-identifier DDL for Oracle and SQL Server modes."""

    def _unique_constraint_sql(self, table, name, column):
        meta = self.model._meta
        def quote(value):
            return '"%s"' % str(value).replace('"', '""')
        table_sql = ((quote(meta.schema) + '.') if meta.schema else '')
        table_sql += quote(table)
        return 'ALTER TABLE %s ADD CONSTRAINT %s UNIQUE (%s)' % (
            table_sql, quote(name), quote(column))


def create_kingbase_tables(database, models, options):
    """Keep Peewee's Model.create_table hook while selecting dialect DDL.

    Plain ``Meta.database`` models start with Peewee's neutral SchemaManager.
    Use the dialect manager for this call, then restore the model's original
    manager. Application-provided managers and create_table overrides remain
    in control, as they are with Peewee's Database.create_tables().
    """
    for model in sort_models(models):
        original = model._schema
        if type(original) is SchemaManager:
            model._schema = database.schema_class(model, database=database)
        try:
            model.create_table(**options)
        finally:
            model._schema = original


class KingbasePgWireJSONMethods(PostgresqlJSONMethods):
    def update(self, field, value):
        # Oracle mode resolves JSONB || JSONB as varchar concatenation. For
        # JSON objects, apply the same shallow, last-key-wins merge with
        # jsonb_set(), which is available in this compatibility mode.
        if not isinstance(value, Mapping):
            return super(KingbasePgWireJSONMethods, self).update(field, value)
        result = field
        for key, item in value.items():
            result = self.set(result, (key,), item)
        return result
