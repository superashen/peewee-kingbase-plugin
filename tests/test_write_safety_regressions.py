"""Regression cases for SQL rendering, write results and failure cleanup.

Run against the unmodified Peewee 4.2.6 source. These cases do not need a
database server or either Kingbase driver.
"""

from types import SimpleNamespace
import unittest
from unittest.mock import patch

from peewee import (AutoField, IntegrityError, IntegerField, OperationalError,
                    PostgresqlDatabase, SQL, Table, TextField, fn)

from peewee_kingbase import create_database
from peewee_kingbase.dialects import _sqlserver_impl
from peewee_kingbase.dialects import schema as schema_module


def make_model(mode, *, table_name='write_safety', schema=None, auto=False):
    db = create_database('unused', mode=mode)
    meta = type('Meta', (), {'table_name': table_name, 'schema': schema})
    Item = type('Item', (db.Model,), {
        'id': AutoField() if auto else IntegerField(primary_key=True),
        'code': TextField(unique=True),
        'note': TextField(null=True),
        'Meta': meta,
    })
    return db, Item


class MergeValidationTests(unittest.TestCase):
    def test_replace_modifiers_are_not_silently_discarded(self):
        for mode in ('oracle', 'sqlserver'):
            db, Item = make_model(mode)
            modifiers = (
                {'update': {Item.note: 'different'}},
                {'preserve': [Item.note]},
                {'conflict_where': Item.note.is_null(False)},
                {'where': Item.note.is_null(False)},
            )
            for option in modifiers:
                with self.subTest(mode=mode, option=next(iter(option))):
                    query = Item.insert(id=1, code='a', note='old').on_conflict(
                        action='REPLACE', conflict_target=[Item.id], **option)
                    with self.assertRaisesRegex(ValueError, 'MERGE'):
                        query.sql()

    def test_bare_table_has_clear_error(self):
        db = create_database('unused', mode='oracle')
        table = Table('raw_users', columns=('id', 'name')).bind(db)
        with self.assertRaisesRegex(ValueError, 'Model'):
            table.insert(id=1, name='a').on_conflict_replace().sql()

    def test_sql_nodes_stay_expressions_for_text_columns(self):
        for mode in ('oracle', 'sqlserver'):
            _, Item = make_model(mode)
            for value, token in ((fn.LOWER('ABC'), 'LOWER('),
                                 (SQL('CURRENT_TIMESTAMP'), 'CURRENT_TIMESTAMP')):
                with self.subTest(mode=mode, token=token):
                    sql, params = Item.replace(
                        id=1, code='a', note=value).on_conflict(
                            'REPLACE', conflict_target=[Item.id]).sql()
                    self.assertIn(token, sql)
                    self.assertEqual(params[:2], [1, 'a'])
                    self.assertNotIn(str(value), params)
            bulk_sql, bulk_params = Item.replace_many([
                {'id': 1, 'code': 'a', 'note': fn.LOWER('ABC')},
                {'id': 2, 'code': 'b', 'note': SQL('CURRENT_TIMESTAMP')},
            ]).on_conflict('REPLACE', conflict_target=[Item.id]).sql()
            self.assertIn('LOWER(', bulk_sql)
            self.assertIn('CURRENT_TIMESTAMP', bulk_sql)
            self.assertNotIn('Function(', repr(bulk_params))

    def test_merge_uses_escaped_unchanged_identifiers(self):
        for mode in ('oracle', 'sqlserver'):
            db = create_database('unused', mode=mode)

            class Item(db.Model):
                id = IntegerField(primary_key=True)
                code = TextField(column_name='a.b', unique=True)
                note = TextField(column_name='say"hi')

                class Meta:
                    table_name = 'tbl"one'

            with self.subTest(mode=mode):
                sql, _ = Item.replace(id=1, code='a', note='b').on_conflict(
                    'REPLACE', conflict_target=[Item.id]).sql()
                self.assertIn('"a.b"', sql)
                self.assertIn('"say""hi"', sql)
                self.assertIn('"tbl""one"', sql)
                self.assertNotIn('"hi"', sql.replace('"say""hi"', ''))

    def test_quoted_unique_constraint_escapes_all_identifiers(self):
        for mode in ('oracle', 'sqlserver'):
            db, Item = make_model(mode, table_name='tbl"one', schema='s"a')
            sql = db.schema_class(Item, database=db)._unique_constraint_sql(
                'tbl"one', 'idx"one', 'col"one')
            with self.subTest(mode=mode):
                self.assertIn('"s""a"."tbl""one"', sql)
                self.assertIn('CONSTRAINT "idx""one"', sql)
                self.assertIn('UNIQUE ("col""one")', sql)


class ResultAndErrorTests(unittest.TestCase):
    def test_mysql_replace_returns_primary_key_from_private_returning(self):
        db, Item = make_model('mysql')
        captured = []

        class Cursor:
            description = [('id',)]

            def fetchone(self):
                return (7,)

        def execute_sql(sql, params=None):
            captured.append(sql)
            return Cursor()

        with patch.object(db, 'execute_sql', side_effect=execute_sql):
            query = Item.replace(id=7, code='a', note='b')
            result = db.execute(query)
            self.assertIn('RETURNING', captured[0])
            self.assertEqual(db.last_insert_id(result, query._query_type), 7)

    def test_sqlserver_bit_decoder_rejects_uppercase_false(self):
        registered = {}

        class Cursor:
            def execute(self, sql, params=None):
                return None

            def fetchone(self):
                return ('sqlserver',)

            def fetchall(self):
                return [('bit', 42)]

            def close(self):
                return None

        extensions = SimpleNamespace(
            new_type=lambda oids, name, reader: reader,
            register_type=lambda reader, conn: registered.update(bit=reader))
        db = create_database('unused', mode='sqlserver')
        with patch.object(_sqlserver_impl, '_load_kingbase_driver',
                          return_value=(None, extensions, None)):
            db._initialize_connection(SimpleNamespace(cursor=Cursor,
                                                      close=lambda: None))
        for text in ('0', 'F', 'FALSE', ' 0 '):
            with self.subTest(text=text):
                self.assertIs(registered['bit'](text, None), False)
        for text in ('1', 'T', 'TRUE'):
            with self.subTest(text=text):
                self.assertIs(registered['bit'](text, None), True)

    def test_identity_cleanup_preserves_insert_error(self):
        db, Item = make_model('sqlserver', auto=True)
        query = Item.insert(id=1, code='a', note='b')
        state = {'aborted': False}
        commands = []

        def execute_sql(sql, params=None):
            commands.append(sql)
            if sql.startswith('ROLLBACK TO SAVEPOINT'):
                state['aborted'] = False
            elif sql.startswith('SET IDENTITY_INSERT') and sql.endswith('OFF'):
                if state['aborted']:
                    raise OperationalError('current transaction is aborted')

        def failed_insert(*args, **kwargs):
            state['aborted'] = True
            raise IntegrityError('duplicate primary key')

        with patch.object(db, 'execute_sql', side_effect=execute_sql), \
             patch.object(db, 'in_transaction', return_value=True), \
             patch.object(PostgresqlDatabase, 'execute', side_effect=failed_insert):
            with self.assertRaisesRegex(IntegrityError, 'duplicate primary key'):
                db.execute(query)
        self.assertFalse(state['aborted'])
        self.assertTrue(any(sql.startswith('ROLLBACK TO SAVEPOINT')
                            for sql in commands))
        self.assertTrue(commands[-1].endswith('OFF'))

    def test_safe_unique_ddl_preserves_original_error(self):
        db, Item = make_model('oracle')
        state = {'aborted': False}
        commands = []

        def execute_sql(sql, params=None):
            commands.append(sql)
            if sql.startswith('ROLLBACK TO SAVEPOINT'):
                state['aborted'] = False
            elif sql.startswith('ALTER TABLE'):
                state['aborted'] = True
                raise IntegrityError('original unique DDL failure')

        def constraint_exists(*args):
            if state['aborted']:
                raise OperationalError('current transaction is aborted')
            return False

        with patch.object(db, 'execute_sql', side_effect=execute_sql), \
             patch.object(db, 'in_transaction', return_value=True), \
             patch.object(schema_module, '_schema_constraint_exists',
                          side_effect=constraint_exists):
            with self.assertRaisesRegex(IntegrityError,
                                        'original unique DDL failure'):
                db.schema_class(Item, database=db).ensure_unique_constraints()
        self.assertFalse(state['aborted'])
        self.assertTrue(any(sql.startswith('ROLLBACK TO SAVEPOINT')
                            for sql in commands))


if __name__ == '__main__':
    unittest.main(verbosity=2)
