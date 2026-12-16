"""Regression checks for the plugin's Peewee-compatible public entry points."""

import datetime
import unittest
from unittest.mock import patch

from peewee import BlobField, IntegerField, TextField

from peewee_kingbase import (AsyncKingbaseDatabase, KingbaseDatabase,
                            create_database)
from peewee_kingbase.playhouse._placeholders import translate_placeholders


class PublicEntryRegressions(unittest.TestCase):
    def test_deferred_async_transaction_protocol(self):
        db = AsyncKingbaseDatabase('unused', mode='oracle')
        for method in ('atomic', 'transaction', 'savepoint'):
            context = getattr(db, method)()
            self.assertTrue(callable(context))
            self.assertTrue(hasattr(context, '__enter__'))
            self.assertTrue(hasattr(context, '__exit__'))
            self.assertTrue(hasattr(context, '__aenter__'))

    def test_async_binary_type_does_not_load_sync_driver(self):
        db = create_database('unused', mode='mysql', async_=True)
        with patch('peewee_kingbase.dialects.base._load_kingbase_driver',
                   side_effect=AssertionError('sync driver loaded')):
            self.assertIs(db.get_binary_type(), bytes)

            class Payload(db.Model):
                data = BlobField()

            self.assertEqual(Payload.data.db_value(b'\x00abc'), b'\x00abc')

    def test_deferred_metadata_forwarding(self):
        db = KingbaseDatabase('unused')
        concrete = create_database('unused', mode='oracle')
        with patch.object(db, '_resolve_sync', return_value=concrete):
            for name in ('table_exists', 'get_tables', 'get_columns',
                         'get_indexes', 'get_primary_keys',
                         'get_foreign_keys'):
                self.assertTrue(callable(getattr(db, name)))
            self.assertIsInstance(db.truncate_table, bool)

    def test_direct_async_model_uses_dialect_schema(self):
        db = create_database('unused', mode='sqlserver', async_=True)

        class Entry(db.Model):
            value = IntegerField()

        self.assertIsInstance(Entry._schema, db.schema_class)

    def test_sqlserver_datetime_params_preserve_mapping_and_timezone(self):
        db = create_database('unused', mode='sqlserver')
        naive = datetime.datetime(2026, 1, 1)
        aware = naive.replace(tzinfo=datetime.timezone.utc)
        captured = []

        def capture(self, sql, params):
            captured.append(params)

        from peewee import PostgresqlDatabase
        with patch.object(PostgresqlDatabase, 'execute_sql', capture):
            db.execute_sql('SELECT %(dt)s, %(n)s', {'dt': aware, 'n': 1})
            db.execute_sql('SELECT %s, %s', (naive, 1))
        self.assertIsInstance(captured[0], dict)
        self.assertEqual(captured[0]['n'], 1)
        self.assertNotIn('datetime2tz', str(captured[0]['dt']))
        self.assertIn('::datetime2', str(captured[1][0]))

    def test_placeholder_quoted_path_and_percent(self):
        self.assertEqual(
            translate_placeholders("SELECT 'C:\\' AS p, %s, 'ok'", (1,),
                                   kes_mode='oracle'),
            "SELECT 'C:\\' AS p, $1, 'ok'")
        self.assertEqual(
            translate_placeholders("SELECT 'it''s', E'a\\'b', %s", (1,),
                                   kes_mode='oracle'),
            "SELECT 'it''s', E'a\\'b', $1")
        self.assertEqual(
            translate_placeholders('SELECT 10 %% 3, %s', (1,),
                                   kes_mode='oracle'),
            'SELECT 10 % 3, $1')

    def test_merge_query_is_classified_as_insert(self):
        for mode in ('oracle', 'sqlserver'):
            with self.subTest(mode=mode):
                db = create_database('unused', mode=mode)

                class Entry(db.Model):
                    id = IntegerField(primary_key=True)
                    value = TextField()

                query = Entry.replace(id=1, value='first').on_conflict(
                    'REPLACE', conflict_target=[Entry.id])
                query.sql()
                self.assertEqual(query._query_type, query.SIMPLE)


if __name__ == '__main__':
    unittest.main()
