"""Regression cases for SQL rendering, write results and failure cleanup.

Run against the unmodified Peewee 4.2.6 source. These cases do not need a
database server or either Kingbase driver.
"""

from types import SimpleNamespace
import unittest
from unittest.mock import patch

from peewee import (AutoField, IntegrityError, IntegerField, OperationalError,
                    Database, TextField, fn)

from peewee_kingbase import create_database
from peewee_kingbase.playhouse.dialects import sqlserver as _sqlserver_impl
from peewee_kingbase.playhouse import kingbase_base as schema_module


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


class ConflictValidationTests(unittest.TestCase):
    def test_replace_is_rejected_without_rewriting_query(self):
        for mode in ('oracle', 'sqlserver'):
            _, Item = make_model(mode)
            queries = (
                Item.replace(id=1, code='a'),
                Item.replace_many([{'id': 1, 'code': 'a'}]),
                Item.insert(id=1, code='a').on_conflict('REPLACE'),
                Item.insert(id=1, code='a').on_conflict(
                    action='REPLACE', conflict_target=[Item.id],
                    update={Item.note: 'changed'}),
            )
            for query in queries:
                with self.subTest(mode=mode, query=query):
                    with self.assertRaisesRegex(ValueError,
                                                'only supported actions'):
                        query.sql()

    def test_standard_on_conflict_keeps_expressions_returning_and_schema(self):
        for mode in ('oracle', 'sqlserver'):
            db, Item = make_model(mode, table_name='tbl"one', schema='s"a')
            query = Item.insert(id=1, code='a', note=fn.LOWER('ABC'))
            query = query.on_conflict(
                conflict_target=[Item.id], preserve=[Item.note],
                conflict_where=Item.code != 'locked').returning(Item.id,
                                                                Item.note)
            with self.subTest(mode=mode):
                sql, params = query.sql()
                self.assertIn('"s""a"."tbl""one"', sql)
                self.assertIn('ON CONFLICT', sql)
                self.assertIn('DO UPDATE', sql)
                self.assertIn('LOWER(', sql)
                self.assertIn('RETURNING', sql)
                self.assertEqual(params[:2], [1, 'a'])
                self.assertIn('ABC', params)
                self.assertIn('locked', params)
                ignore_sql, _ = Item.insert(id=2, code='a').on_conflict(
                    action='ignore', conflict_target=[Item.code]).sql()
                self.assertIn('DO NOTHING', ignore_sql)
                self.assertNotIn('MERGE INTO', sql + ignore_sql)

    def test_bulk_on_conflict_accepts_one_pass_rows(self):
        for mode in ('oracle', 'sqlserver'):
            _, Item = make_model(mode)
            rows = [{'id': 1, 'code': 'a', 'note': 'old'},
                    {'id': 2, 'code': 'b', 'note': 'new'}]
            def compile_rows(value):
                return Item.insert_many(value).on_conflict(
                    conflict_target=[Item.id], preserve=[Item.note]).sql()
            with self.subTest(mode=mode):
                self.assertEqual(compile_rows(rows), compile_rows(iter(rows)))

    def test_standard_conflict_escapes_identifiers(self):
        for mode in ('oracle', 'sqlserver'):
            db = create_database('unused', mode=mode)
            class Item(db.Model):
                id = IntegerField(primary_key=True)
                code = TextField(column_name='a.b', unique=True)
                note = TextField(column_name='say"hi')
                class Meta:
                    table_name = 'tbl"one'
            with self.subTest(mode=mode):
                sql, _ = Item.insert(id=1, code='a', note='b').on_conflict(
                    conflict_target=[Item.id], preserve=[Item.note]).sql()
                self.assertIn('"a.b"', sql)
                self.assertIn('"say""hi"', sql)
                self.assertIn('"tbl""one"', sql)
                self.assertNotIn('MERGE INTO', sql)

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
             patch.object(Database, 'execute', side_effect=failed_insert):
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
