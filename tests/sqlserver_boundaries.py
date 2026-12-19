"""SQL Server compatibility-mode probes for official failure triage."""

import datetime
import unittest

from peewee import (AutoField, CharField, CompositeKey, DateTimeField,
                    IntegerField, IntegrityError, JSONField, Model, SQL,
                    TextField)
from playhouse.migrate import migrate
from peewee_kingbase.playhouse.kingbase_migrate import migrator_for


class SQLServerBoundaryTests(unittest.TestCase):
    database = None

    def make_model(self, table_name, meta_options=None, **fields):
        options = {'database': self.database, 'table_name': table_name}
        options.update(meta_options or {})
        attrs = dict(fields, Meta=type('Meta', (), options))
        if 'primary_key' not in options:
            attrs['id'] = AutoField()
        return type('SQLServerProbeModel', (Model,), attrs)

    def test_distinct_on_with_explicit_order(self):
        item = self.make_model('ss_probe_distinct', owner=IntegerField(),
                               ordinal=IntegerField(), content=CharField())
        self.database.create_tables([item])
        try:
            for owner, ordinal, content in ((1, 1, 'first'),
                                            (1, 2, 'second'),
                                            (1, 3, 'third'),
                                            (2, 1, 'other')):
                item.create(owner=owner, ordinal=ordinal, content=content)
            query = item.select(item.owner, item.content).distinct(
                item.owner).order_by(item.owner, item.ordinal)
            self.assertEqual(list(query.tuples()),
                             [(1, 'first'), (2, 'other')])
        finally:
            self.database.drop_tables([item])

    def test_returning_server_datetime_default_with_native_expression(self):
        item = self.make_model(
            'ss_probe_default',
            recorded=DateTimeField(constraints=[SQL('default (sysdatetime())')]))
        self.database.create_tables([item])
        try:
            result = list(item.insert().returning(
                item.id, item.recorded).dicts())
            self.assertEqual(len(result), 1)
            self.assertIsInstance(result[0]['recorded'], datetime.datetime)
            self.assertEqual(item.get_by_id(result[0]['id']).recorded,
                             result[0]['recorded'])
        finally:
            self.database.drop_tables([item])

    def test_migration_alter_and_readback(self):
        item = self.make_model('ss_probe_alter', payload=CharField())
        self.database.create_tables([item])
        try:
            row = item.create(payload='123')
            migrate(migrator_for(self.database).alter_column_type(
                item._meta.table_name, 'payload', IntegerField()))
            column = next(c for c in self.database.get_columns(
                item._meta.table_name) if c.name == 'payload')
            self.assertIn(column.data_type.lower(), ('int', 'integer'))
            self.assertEqual(self.database.execute_sql(
                'SELECT payload FROM ss_probe_alter WHERE id = %s',
                (row.id,)).fetchone()[0], 123)
        finally:
            self.database.drop_tables([item])

    def test_migration_json_column_and_index(self):
        item = self.make_model('ss_probe_jsonidx', name=CharField())
        self.database.create_tables([item])
        try:
            migrate(migrator_for(self.database).add_column(
                item._meta.table_name, 'metadata', JSONField(
                    index=True, null=True)))
            self.assertIn('metadata', [c.name for c in self.database.get_columns(
                item._meta.table_name)])
            self.assertTrue(any('metadata' in idx.columns for idx in
                                self.database.get_indexes(item._meta.table_name)))
        finally:
            self.database.drop_tables([item])

    def test_composite_key_with_bounded_columns(self):
        item = self.make_model('ss_probe_compkey',
                               {'primary_key': CompositeKey('first', 'last')},
                               first=CharField(max_length=30),
                               last=CharField(max_length=30),
                               title=CharField())
        self.database.create_tables([item])
        try:
            item.create(first='a', last='b', title='hello')
            self.assertEqual(item.get((item.first == 'a') &
                                      (item.last == 'b')).title, 'hello')
        finally:
            self.database.drop_tables([item])

    def test_json_path_readback_not_parameter_spelling(self):
        item = self.make_model('ss_probe_jsonpath', data=JSONField())
        self.database.create_tables([item])
        try:
            item.create(data={'k': {'value': 7}})
            result = item.select(item.data['k']['value']).tuples()[0][0]
            self.assertEqual(result, 7)
        finally:
            self.database.drop_tables([item])

    def test_explicit_target_upsert_with_quoted_constraint(self):
        item = self.make_model('ss_probe_upsert',
                               {'indexes': ((('key', 'value'), True),)},
                               key=CharField(), value=CharField(),
                               extra=CharField())
        self.database.create_tables([item])
        try:
            row = item.create(key='k1', value='v1', extra='old')
            item.insert(key='k1', value='v1', extra='new').on_conflict(
                conflict_target=(item.key, item.value),
                preserve=(item.extra,)).execute()
            self.assertEqual(item.select().count(), 1)
            self.assertEqual(item.get_by_id(row.id).extra, 'new')
        finally:
            self.database.drop_tables([item])

    def test_conflict_target_scope_with_quoted_bounded_keys(self):
        item = self.make_model(
            'ss_probe_conflict_scope',
            {'constraints': [
                SQL('CONSTRAINT ss_probe_key_uniq UNIQUE ("key")'),
                SQL('CONSTRAINT ss_probe_value_uniq UNIQUE ("value")')]},
            key=CharField(max_length=30), value=CharField(max_length=30))
        self.database.create_tables([item])
        try:
            item.create(key='k1', value='v1')
            with self.assertRaises(IntegrityError):
                with self.database.atomic():
                    item.insert(key='k2', value='v1').on_conflict(
                        action='nothing', conflict_target=[item.key]).execute()
            item.insert(key='k1', value='v2').on_conflict(
                action='nothing', conflict_target=[item.key]).execute()
            self.assertEqual(list(item.select(item.key, item.value).tuples()),
                             [('k1', 'v1')])
        finally:
            self.database.drop_tables([item])

    def test_named_conflict_constraint_with_quoted_bounded_keys(self):
        item = self.make_model(
            'ss_probe_named_conflict',
            {'constraints': [
                SQL('CONSTRAINT ss_probe_named_key UNIQUE ("key")'),
                SQL('CONSTRAINT ss_probe_named_value UNIQUE ("value")')]},
            key=CharField(max_length=30), value=CharField(max_length=30))
        self.database.create_tables([item])
        try:
            item.create(key='k1', value='v1')
            with self.assertRaises(IntegrityError):
                with self.database.atomic():
                    item.insert(key='k2', value='v1').on_conflict(
                        action='nothing',
                        conflict_constraint='ss_probe_named_key').execute()
            item.insert(key='k1', value='v2').on_conflict(
                action='nothing',
                conflict_constraint='ss_probe_named_key').execute()
            self.assertEqual(list(item.select(item.key, item.value).tuples()),
                             [('k1', 'v1')])
        finally:
            self.database.drop_tables([item])

    def test_named_constraint_upsert_preserves_existing_id(self):
        item = self.make_model(
            'ss_probe_named_update',
            {'constraints': [SQL(
                'CONSTRAINT ss_probe_key_value UNIQUE ("key", "value")')]},
            key=CharField(max_length=30), value=CharField(max_length=30),
            extra=CharField(max_length=30))
        self.database.create_tables([item])
        try:
            old = item.create(key='k1', value='v1', extra='old')
            item.insert(key='k1', value='v1', extra='new').on_conflict(
                conflict_constraint='ss_probe_key_value',
                preserve=(item.extra,)).execute()
            self.assertEqual(item.select().count(), 1)
            self.assertEqual(item.get_by_id(old.id).extra, 'new')
        finally:
            self.database.drop_tables([item])

    def test_insert_from_upsert_where_with_quoted_bounded_keys(self):
        source = self.make_model(
            'ss_probe_upsert_source',
            key=CharField(max_length=30), value=CharField(max_length=30),
            extra=CharField(max_length=30))
        target = self.make_model(
            'ss_probe_upsert_target',
            {'indexes': ((('key', 'value'), True),)},
            key=CharField(max_length=30), value=CharField(max_length=30),
            extra=CharField(max_length=30))
        self.database.create_tables([source, target])
        try:
            for key, extra in (('k1', 'e1'), ('k2', 'e2'), ('k3', 'e3')):
                source.create(key=key, value='v' + key[-1], extra=extra)
            target.create(key='k1', value='v1', extra='old1')
            target.create(key='k2', value='v2', extra='old2')
            subq = source.select(source.key, source.value, source.extra)
            target.insert_from(subq, [target.key, target.value,
                                      target.extra]).on_conflict(
                conflict_target=[target.key, target.value],
                preserve=[target.extra],
                where=(target.key != 'k2')).execute()
            self.assertEqual(
                list(target.select(target.key, target.extra)
                     .order_by(target.key).tuples()),
                [('k1', 'e1'), ('k2', 'old2'), ('k3', 'e3')])
        finally:
            self.database.drop_tables([target, source])

    def test_integrity_error_then_explicit_rollback_and_reuse(self):
        item = self.make_model('ss_probe_txn_state',
                               payload=CharField(null=False))
        self.database.create_tables([item])
        try:
            with self.database.atomic() as transaction:
                with self.assertRaises(IntegrityError):
                    item.insert(payload=None).execute()
                self.assertFalse(self.database.is_closed())
                transaction.rollback()
                self.assertEqual(item.select().count(), 0)
            with self.database.atomic():
                item.create(payload='valid')
            self.assertEqual(item.get().payload, 'valid')
        finally:
            self.database.drop_tables([item])
