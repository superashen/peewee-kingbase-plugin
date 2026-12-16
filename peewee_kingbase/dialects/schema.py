"""Schema operations shared by Kingbase compatibility modes.

Peewee's SchemaManager has no hook for omitting inline foreign keys from
CREATE TABLE.  The table renderer below is the only copied upstream method;
the remaining lifecycle methods extend SchemaManager's public operations.
"""

from peewee import DatabaseError
from peewee import EnclosedNodeList
from peewee import ForeignKeyField
from peewee import ModelIndex
from peewee import NodeList
from peewee import SQL
from peewee import SchemaManager
from peewee import ensure_tuple
from peewee import sort_models

from .base import _catalog_foreign_key_name
from .base import _catalog_identifier
from .base import _create_kingbase_indexes
from .base import _execute_with_ddl_savepoint
from .base import _schema_constraint_exists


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
