"""Kingbase-specific schema migration DDL and legacy factory alias."""

from peewee import ForeignKeyField
from peewee import Index
from peewee import SQL
from peewee import Table
import re

from playhouse.migrate import PostgresqlMigrator
from playhouse.migrate import SchemaMigrator as PeeweeSchemaMigrator
from playhouse.migrate import make_index_name
from playhouse.migrate import operation


class _KingbaseCatalogMigrator(PostgresqlMigrator):
    """Share catalog-compatible DDL without inheriting another mode."""

    explicit_create_foreign_key = True

    def add_inline_fk_sql(self, ctx, field):
        # This mode uses the explicit foreign-key operation.
        pass

    @operation
    def add_index(self, table, columns, unique=False, using=None):
        ctx = self.make_context()
        index_name = make_index_name(table, columns)
        table_obj = Table(table)
        cols = [getattr(table_obj.c, column) for column in columns]
        index = Index(index_name, table_obj, cols, unique=unique, using=using)
        with ctx(index_using_precedes_table=False):
            ctx.sql(index)
        return ctx

    @operation
    def rename_table(self, old_name, new_name):
        # Do not attempt to rename a PostgreSQL sequence with the table.
        return PeeweeSchemaMigrator.rename_table(
            self, old_name, new_name, with_context=True)


class KingbaseMySQLMigrator(_KingbaseCatalogMigrator):
    """Use the shared catalog DDL in MySQL compatibility mode."""


class KingbaseSQLServerMigrator(_KingbaseCatalogMigrator):
    """Use SQL Server's ADD syntax for the public migration entrypoint."""

    @operation
    def alter_column_type(self, table, column, field, cast=None):
        if cast is not None:
            raise ValueError('SQL Server ALTER COLUMN does not support USING.')
        ctx = self.make_context()
        return (self._alter_column(ctx, table, column)
                .literal(' ')
                .sql(field.ddl_datatype(ctx))
                .literal(' NULL' if field.null else ' NOT NULL'))

    @operation
    def alter_add_column(self, table, column_name, field):
        ctx = self.make_context()
        old_null, field.null = field.null, True
        try:
            if field.column_name != column_name:
                field.name = field.column_name = column_name
            self._alter_table(ctx, table).literal(' ADD ').sql(field.ddl(ctx))
            if any(isinstance(item, SQL) and
                   re.match(r'\s*(?:CONSTRAINT\s+(?:"[^"]+"|\w+)\s+)?'
                            r'DEFAULT\b', item.sql, re.I) for item in
                   (field.constraints or ())):
                ctx.literal(' WITH VALUES')
            if isinstance(field, ForeignKeyField):
                self.add_inline_fk_sql(ctx, field)
        finally:
            field.null = old_null
        return ctx


class KingbaseSchemaMigrator(PeeweeSchemaMigrator):
    """Compatibility alias for callers of the previous Kingbase entrypoint."""

    @classmethod
    def from_database(cls, database):
        return migrator_for(database)


def migrator_for(database):
    """Select a migration implementation without modifying Playhouse dispatch."""
    from peewee import Proxy
    if isinstance(database, Proxy):
        if database.obj is None:
            if getattr(database, '_async', False):
                raise TypeError('await aconnect() before async migration')
            database.connect()
        database = database.obj
    from peewee_kingbase.playhouse.dialects import (
        KingbaseMySQLDatabase, KingbaseOracleDatabase,
        KingbaseSQLServerDatabase)

    if isinstance(database, KingbaseMySQLDatabase):
        return KingbaseMySQLMigrator(database)
    if isinstance(database, KingbaseOracleDatabase):
        return PostgresqlMigrator(database)
    if isinstance(database, KingbaseSQLServerDatabase):
        return KingbaseSQLServerMigrator(database)
    raise TypeError('migrator_for requires a KingbaseES database')


class KingbaseMigrator(KingbaseSchemaMigrator):
    """Peewee-style constructor returning the selected mode migrator.

    Dialect-specific migrators retain their own classes and methods; this
    constructor is a dispatch entrypoint, not another DDL implementation.
    """

    def __new__(cls, database):
        if cls is KingbaseMigrator:
            return migrator_for(database)
        return super().__new__(cls)


# Keep Peewee's tool name and from_database() call while routing through the
# plugin's mode-specific migrators. The old name remains a compatibility alias.
SchemaMigrator = KingbaseSchemaMigrator


__all__ = ['KingbaseMigrator', 'KingbaseMySQLMigrator',
           'KingbaseSQLServerMigrator',
           'KingbaseSchemaMigrator', 'SchemaMigrator', 'migrator_for']
