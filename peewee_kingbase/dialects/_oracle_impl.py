"""Oracle compatibility-mode dialect implementation."""

import re

from peewee import (ColumnMetadata, Expression, Field, JOIN, Join, OP,
                    PostgresqlDatabase, SelectBase, ViewMetadata, is_model,
                    sort_models)

from .base import (KingbasePsycopgAdapter, _catalog_column_details,
                   _catalog_foreign_keys, _reflected_full_type)
from .schema import KingbaseQuotedSchemaManager
from .shared_sql import KingbaseMergeCompiler, KingbasePgWireJSONMethods


class KingbaseOracleJSONMethods(KingbasePgWireJSONMethods):
    """Oracle mode uses PostgreSQL JSONB operations with a merge fallback."""


class KingbaseOracleCompiler(KingbaseMergeCompiler):
    """Oracle mode renders explicit REPLACE targets as MERGE."""

    merge_mode = 'Oracle'


class KingbaseOracleSchemaManager(KingbaseQuotedSchemaManager):
    """Oracle mode uses shared quoted DDL, not MySQL schema behavior."""


class KingbaseOracleDatabase(PostgresqlDatabase):
    """KingbaseES Oracle-mode dialect over the PostgreSQL wire protocol.

    Empty-string handling follows the Oracle instance's native setting.
    """

    context_class = KingbaseOracleCompiler
    schema_class = KingbaseOracleSchemaManager
    json_methods = KingbaseOracleJSONMethods
    psycopg2_adapter = psycopg3_adapter = KingbasePsycopgAdapter

    @staticmethod
    def _guard_nullable_inner_join(source):
        if not isinstance(source, Join):
            return source, False
        lhs, lhs_changed = KingbaseOracleDatabase._guard_nullable_inner_join(
            source.lhs)
        rhs, rhs_changed = KingbaseOracleDatabase._guard_nullable_inner_join(
            source.rhs)
        on = source._on
        guarded = False
        if (source.join_type == JOIN.INNER and isinstance(on, Expression) and
                on.op == OP.EQ):
            for operand in (on.lhs, on.rhs):
                if isinstance(operand, Field) and operand.null:
                    on = on & operand.is_null(False)
                    guarded = True
        if not (lhs_changed or rhs_changed or guarded):
            return source, False
        return Join(lhs, rhs, source.join_type, on, alias=source._alias), True

    def _prepare_nullable_inner_join(self, query):
        if isinstance(query, SelectBase) and getattr(query, '_from_list', None):
            sources = [self._guard_nullable_inner_join(source)
                       for source in query._from_list]
            if any(changed for _, changed in sources):
                # V9R2C16 can return NULL-key rows from an INNER JOIN.
                # Add the logically implied guard only to a compiled clone;
                # the caller's query remains untouched.
                query = query.clone()
                query._from_list = [source for source, _ in sources]
        return query

    def execute(self, query, **context_options):
        query = self._prepare_nullable_inner_join(query)
        cursor = super(KingbaseOracleDatabase, self).execute(
            query, **context_options)
        return cursor

    def create_tables(self, models, **options):
        from .schema import create_kingbase_tables
        create_kingbase_tables(self, models, options)

    def _normalize_schema_name(self, schema=None):
        # Peewee models commonly use the underlying PostgreSQL namespace
        # "public". Oracle's ALL_* views expose the same objects under the
        # session user instead of an owner named PUBLIC.
        if schema is None or str(schema).lower() == 'public':
            return self.get_current_user()
        return schema

    def get_current_user(self):
        cursor = self.execute_sql('SELECT USER FROM DUAL')
        row = cursor.fetchone()
        return row[0] if row else None

    def _oracle_owner(self, schema=None):
        return str(self._normalize_schema_name(schema) or '').upper()

    @staticmethod
    def _oracle_catalog_table_name(table):
        # Oracle's ALL_* views fold lowercase identifiers to uppercase, but
        # retain the spelling of quoted mixed-case identifiers.
        table = str(table)
        return table.upper() if table == table.lower() else table

    @staticmethod
    def _oracle_metadata_name(name):
        name = str(name)
        return name.lower() if name == name.upper() else name

    def get_tables(self, schema=None):
        if schema is not None and str(schema).lower() != 'public':
            return super(KingbaseOracleDatabase, self).get_tables(schema)
        owner = self._oracle_owner(schema)
        cursor = self.execute_sql(
            'SELECT tablename FROM pg_catalog.pg_tables '
            'WHERE LOWER(tableowner) = LOWER(%s) AND schemaname = %s '
            'ORDER BY tablename',
            (owner, 'public'))
        return [table for table, in cursor.fetchall()]

    def get_views(self, schema=None):
        if schema is not None and str(schema).lower() != 'public':
            return super(KingbaseOracleDatabase, self).get_views(schema)
        owner = self._oracle_owner(schema)
        cursor = self.execute_sql(
            'SELECT viewname, definition FROM pg_catalog.pg_views '
            'WHERE LOWER(viewowner) = LOWER(%s) AND schemaname = %s '
            'ORDER BY viewname',
            (owner, 'public'))
        return [ViewMetadata(name, sql.strip(' \t;'))
                for name, sql in cursor.fetchall()]

    def get_primary_keys(self, table, schema=None):
        if schema is not None and str(schema).lower() != 'public':
            return super(KingbaseOracleDatabase, self).get_primary_keys(
                table, schema)
        owner = self._oracle_owner(schema)
        cursor = self.execute_sql(
            'SELECT cc.column_name FROM all_constraints c '
            'JOIN all_cons_columns cc ON LOWER(c.owner) = LOWER(cc.owner) '
            'AND LOWER(c.constraint_name) = LOWER(cc.constraint_name) '
            'AND LOWER(c.table_name) = LOWER(cc.table_name) '
            'WHERE c.owner = UPPER(%s) AND c.table_name = %s '
            "AND c.constraint_type = 'P' ORDER BY cc.position",
            (owner, self._oracle_catalog_table_name(table)))
        return [self._oracle_metadata_name(name)
                for name, in cursor.fetchall()]

    def get_foreign_keys(self, table, schema=None):
        catalog_schema = (schema if schema is not None and
                          str(schema).lower() != 'public' else 'public')
        return _catalog_foreign_keys(self, table, catalog_schema)

    def get_indexes(self, table, schema=None):
        catalog_schema = ('public' if schema is None or
                          str(schema).lower() == 'public' else schema)
        return super(KingbaseOracleDatabase, self).get_indexes(
            table, catalog_schema)

    def get_columns(self, table, schema=None):
        if schema is not None and str(schema).lower() != 'public':
            return super(KingbaseOracleDatabase, self).get_columns(
                table, schema)
        owner = self._oracle_owner(schema)
        query = (
            'SELECT column_name, data_type, nullable, data_default, '
            'char_length, data_precision, data_scale '
            'FROM all_tab_columns '
            'WHERE owner = UPPER(%s) AND table_name = %s '
            'ORDER BY column_id')
        cursor = self.execute_sql(
            query, (owner, self._oracle_catalog_table_name(table)))
        columns = []
        primary_keys = set(self.get_primary_keys(table, schema))
        catalog = _catalog_column_details(self, table, 'public')
        for (name, data_type, nullable, default, char_length, precision,
             scale) in cursor.fetchall():
            normalized_name = self._oracle_metadata_name(name)
            physical_type, identity = catalog.get(
                normalized_name, (None, False))
            full_type = (physical_type or _reflected_full_type(
                data_type, char_length, precision, scale))
            # format_type() includes Oracle's CHAR-length qualifier, which
            # Peewee's full_type contract does not expose.
            full_type = re.sub(r'(\d+) char\)', r'\1)', full_type)
            reflected_type = (str(data_type).lower() if
                              str(data_type).lower() == 'int4' else
                              physical_type.split('(', 1)[0]
                              if physical_type else data_type)
            columns.append(ColumnMetadata(
                name=normalized_name,
                data_type=reflected_type,
                null=(str(nullable).upper() == 'Y'),
                primary_key=normalized_name in primary_keys,
                table=table,
                default=default,
                full_type=full_type,
                identity=identity or bool(default and str(default).startswith(
                    ('nextval(', 'unique_rowid(')))))
        return columns

    def table_exists(self, table_name, schema=None):
        if is_model(table_name):
            schema = table_name._meta.schema
            table_name = table_name._meta.table_name
        if schema is not None and str(schema).lower() != 'public':
            return super(KingbaseOracleDatabase, self).table_exists(
                table_name, schema)
        owner = self._oracle_owner(schema)
        cursor = self.execute_sql(
            'SELECT 1 FROM all_tables WHERE owner = UPPER(%s) AND table_name = %s',
            (owner, self._oracle_catalog_table_name(table_name)))
        return cursor.fetchone() is not None
