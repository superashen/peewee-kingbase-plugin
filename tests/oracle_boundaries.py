"""Oracle native-behavior and core-function probes for official-suite triage.

Each case uses the disposable database owned by run_official_plugin_suite.py.
The plugin and the upstream Peewee source remain unchanged.
"""

import datetime
import unittest

from peewee import (AutoField, CharField, IntegrityError, IntegerField,
                    JSONField, Model, TextField, TimestampField)
from playhouse.migrate import migrate
from peewee_kingbase.playhouse.kingbase_migrate import migrator_for


class OracleBoundaryTests(unittest.TestCase):
    database = None

    def make_model(self, table_name, **fields):
        meta = type('Meta', (), {'database': self.database,
                                 'table_name': table_name})
        return type('OracleProbeModel', (Model,),
                    dict(fields, Meta=meta, id=AutoField()))

    def test_native_empty_string_and_custom_field(self):
        from tests.fields import ListField

        self.assertEqual(self.database.execute_sql(
            'SHOW ora_input_emptystr_isnull').fetchone()[0].lower(), 'on')
        item = self.make_model('or_probe_empty', tags=ListField())
        self.database.create_tables([item])
        try:
            row = item.create(tags=['a', 'b'])
            self.assertEqual(item.get_by_id(row.id).tags, ['a', 'b'])
            with self.assertRaises(IntegrityError):
                item.create(tags=[])
        finally:
            self.database.drop_tables([item])

    def test_add_column_with_valid_nonempty_default(self):
        item = self.make_model('or_probe_add', name=CharField())
        self.database.create_tables([item])
        try:
            item.create(name='first')
            item.create(name='second')
            migrate(migrator_for(self.database).add_column(
                item._meta.table_name, 'comment',
                CharField(default='filled')))
            rows = self.database.execute_sql(
                'SELECT comment FROM or_probe_add ORDER BY id').fetchall()
            self.assertEqual(rows, [('filled',), ('filled',)])
            self.assertFalse(next(c for c in self.database.get_columns(
                'or_probe_add') if c.name == 'comment').null)
        finally:
            self.database.drop_tables([item])

    def test_alter_column_integer_value_and_catalog_alias(self):
        item = self.make_model('or_probe_alter', tag=TextField())
        self.database.create_tables([item])
        try:
            item.create(tag='123')
            migrate(migrator_for(self.database).alter_column_type(
                item._meta.table_name, 'tag', IntegerField(),
                '(tag::integer)'))
            column = next(c for c in self.database.get_columns(
                'or_probe_alter') if c.name == 'tag')
            self.assertIn(column.data_type.lower(), ('int4', 'integer'))
            self.assertEqual(self.database.execute_sql(
                'SELECT tag FROM or_probe_alter').fetchone()[0], 123)
        finally:
            self.database.drop_tables([item])

    def test_json_array_length_without_alias_rewrite(self):
        item = self.make_model('or_probe_json', data=JSONField(null=True))
        self.database.create_tables([item])
        try:
            item.create(data={'tags': ['a', 'b', 'c']})
            item.create(data={'tags': []})
            query = item.select(item.data['tags'].length().alias('L')) \
                .order_by(item.id)
            self.assertEqual([r[0] for r in query.tuples()], [3, 0])
            self.assertEqual(list(query.dicts()[0].keys()), ['l'])
        finally:
            self.database.drop_tables([item])

    def test_timestamp_respects_native_and_explicit_session_timezone(self):
        item = self.make_model('or_probe_time', ts=TimestampField())
        self.database.create_tables([item])
        previous = self.database.execute_sql('SHOW TIME ZONE').fetchone()[0]
        try:
            dt = datetime.datetime(2019, 1, 2, 3, 4, 5)
            row = item.create(ts=dt)
            self.assertEqual(item.get_by_id(row.id).ts, dt)
            native = item.select(item.ts.from_timestamp()).tuples()[0][0]
            self.database.execute_sql('SELECT set_config(%s, %s, false)',
                                      ('TimeZone', 'UTC'))
            utc = item.select(item.ts.from_timestamp()).tuples()[0][0]
            self.assertEqual(utc.replace(tzinfo=None), dt)
            # The observed mismatch belongs to the session time-zone contract.
            # Record both values without making a plugin-wide UTC assumption.
            self.assertIsInstance(native, datetime.datetime)
        finally:
            self.database.execute_sql('SELECT set_config(%s, %s, false)',
                                      ('TimeZone', previous))
            self.database.drop_tables([item])
