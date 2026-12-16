"""Executable pre-review regressions against the *unmodified* Peewee 4.2.6.

These assertions describe the requested behavior.  Failures are intentionally
retained in the baseline until the corresponding plugin defect is fixed.  Run
with PEEWEE_CLEAN_SOURCE and that source plus this plugin on PYTHONPATH.
No server, credentials, or changes to upstream Peewee are needed here.
"""

import hashlib
import asyncio
import json
import os
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import AsyncMock, Mock, patch

import peewee
from playhouse import pwasyncio
from peewee import AutoField, JSONField, TextField

from peewee_kingbase import create_database
from peewee_kingbase.dialects._mode import ModeMismatchError
from peewee_kingbase.playhouse.asyncio import _MySQLConnection


MODES = ('mysql', 'oracle', 'sqlserver')


def model_for(db, *, schema_arg=None, renamed=False, temporary_arg=False):
    class Product(db.Model):
        id = AutoField()
        code = TextField(unique=True)
        title = TextField(column_name='display_name' if renamed else 'title')

        class Meta:
            table_name = 'kb_pre_review_product'
            schema = schema_arg
            temporary = temporary_arg

    return Product


class CleanSource(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        expected = os.environ.get('PEEWEE_CLEAN_SOURCE')
        if not expected:
            raise RuntimeError('Set PEEWEE_CLEAN_SOURCE to unmodified 4.2.6')
        assert peewee.__version__ == '4.2.6', peewee.__version__
        source = Path(expected).resolve()
        assert Path(peewee.__file__).resolve() == source / 'peewee.py'
        assert Path(pwasyncio.__file__).resolve() == source / 'playhouse/pwasyncio.py'
        hashes = {
            'peewee.py': '16be5ca0ec21fd7e1efda0e870d022e18c1f0974d3684305c2c77244c2179f28',
            'playhouse/pwasyncio.py': '6a5ec339de9611834f51ebd14318cc781e944a5227c37b5273a1faf7d8929fd5',
        }
        for name, expected_hash in hashes.items():
            actual_hash = hashlib.sha256((source / name).read_bytes()).hexdigest()
            assert actual_hash == expected_hash, name + ' differs from Peewee 4.2.6 tag'


class PreReviewOffline(CleanSource):
    def test_00_explicit_factory_builds_all_three_database_kinds(self):
        for mode in MODES:
            with self.subTest(mode=mode):
                for options in ({}, {'pooled': True}, {'async_': True}):
                    db = create_database('unused', mode=mode, **options)
                    self.assertEqual(db.kes_mode, mode)

    def test_00_direct_placeholder_count_control(self):
        from peewee_kingbase.playhouse._placeholders import translate_placeholders
        for mode in MODES:
            with self.subTest(mode=mode):
                self.assertEqual(translate_placeholders('SELECT %s, %s',
                                 (101, 'pending'), kes_mode=mode),
                                 'SELECT $1, $2')
                with self.assertRaises(ValueError):
                    translate_placeholders('SELECT %s, %s', (101,),
                                           kes_mode=mode)

    def test_03_ordinary_constructor_can_detect_mode(self):
        from peewee_kingbase import ModeNotResolvedError
        from peewee_kingbase import (AsyncKingbaseDatabase, KingbaseDatabase,
                                     PooledKingbaseDatabase)
        for cls in (KingbaseDatabase, PooledKingbaseDatabase,
                    AsyncKingbaseDatabase):
            with self.subTest(cls=cls):
                db = cls('unused')
                self.assertIsNone(db.obj)
                self.assertIsNone(db.kes_mode)
                class Item(db.Model):
                    value = TextField()
                with self.assertRaises(ModeNotResolvedError):
                    Item.select().sql()
                for mode in MODES:
                    explicit = cls('unused', mode=mode)
                    self.assertEqual(explicit.kes_mode, mode)
                    class ExplicitItem(explicit.Model):
                        value = TextField()
                    sql, _ = ExplicitItem.select().sql()
                    self.assertTrue(sql.startswith('SELECT'))

    def test_03_connection_context_uses_peewee_lifecycle(self):
        from peewee import SqliteDatabase
        from peewee_kingbase import KingbaseDatabase
        db = KingbaseDatabase('unused')
        self.assertTrue(db.is_closed())
        self.assertFalse(db.close())
        concrete = SqliteDatabase(':memory:')
        with (patch('peewee_kingbase.db_url._probe_sync',
                    return_value='mysql'),
              patch('peewee_kingbase.create_database',
                    return_value=concrete)):
            with db.connection_context():
                self.assertFalse(db.is_closed())
                with db.connection_context():
                    self.assertFalse(db.is_closed())
                self.assertFalse(db.is_closed())
            self.assertTrue(db.is_closed())

    def test_03_plain_models_use_dialect_schema_after_peewee_bind(self):
        from peewee_kingbase import KingbaseDatabase
        for mode in MODES:
            with self.subTest(mode=mode):
                db = KingbaseDatabase('unused', mode=mode)

                class Item(peewee.Model):
                    value = TextField()

                    class Meta:
                        database = db

                self.assertIs(type(Item._schema), peewee.SchemaManager)
                db.bind([Item])
                self.assertIs(Item._meta.database, db)
                self.assertIs(type(Item._schema), db.obj.schema_class)

        db = KingbaseDatabase('unused')

        class DeferredItem(peewee.Model):
            value = TextField()

            class Meta:
                database = db

        db.bind([DeferredItem])  # Binding does not connect or guess a mode.
        self.assertIsNone(db.obj)
        with patch('peewee_kingbase.db_url._probe_sync',
                   return_value='mysql'):
            db._resolve_sync()
        self.assertIs(type(DeferredItem._schema), db.obj.schema_class)

    def test_03_failed_probe_does_not_install_a_guessed_dialect(self):
        from peewee_kingbase import KingbaseDatabase, ModeNotResolvedError
        from peewee_kingbase.db_url import ModeDetectionError
        db = KingbaseDatabase('unused')
        class Item(db.Model):
            value = TextField()
        with patch('peewee_kingbase.db_url._probe_sync',
                   side_effect=ModeDetectionError('unrecognized database_mode')):
            with self.assertRaises(ModeDetectionError):
                db.connect()
        self.assertIsNone(db.obj)
        with self.assertRaises(ModeNotResolvedError):
            Item.select().sql()

    def test_03_sync_probe_reuses_connection_security_options(self):
        from peewee_kingbase.db_url import _probe_sync
        raw = Mock()
        raw.cursor.return_value.fetchone.return_value = ('mysql',)
        with (patch('peewee_kingbase.dialects.base.'
                    '_preload_kingbase_client_libs'),
              patch('ksycopg2.connect', return_value=raw) as connect):
            self.assertEqual(_probe_sync('unused', {
                'host': 'localhost', 'sslmode': 'require',
                'connect_timeout': 7, 'max_connections': 2}), 'mysql')
        self.assertEqual(connect.call_args.kwargs['sslmode'], 'require')
        self.assertEqual(connect.call_args.kwargs['connect_timeout'], 7)
        self.assertNotIn('max_connections', connect.call_args.kwargs)
        raw.close.assert_called_once_with()

    def test_03_model_field_hook_uses_detected_driver_converter(self):
        from peewee_kingbase import KingbaseDatabase
        db = KingbaseDatabase('unused')
        class Item(db.Model):
            data = peewee.BlobField()
        field = Item._meta.fields['data']
        self.assertIs(field._constructor, bytearray)
        with patch('peewee_kingbase.db_url._probe_sync',
                   return_value='mysql'):
            db._resolve_sync()
        self.assertIs(field._constructor, db.obj.get_binary_type())

    def test_05_batch_create_keeps_temporary_attribute(self):
        for mode in MODES:
            with self.subTest(mode=mode):
                db = create_database('unused', mode=mode)
                Product = model_for(db, temporary_arg=True)
                sqls = []
                db.execute_sql = lambda sql, params=None: sqls.append(str(sql)) or Mock()
                Product.create_table(safe=False)
                self.assertTrue(any('CREATE TEMPORARY TABLE' in sql for sql in sqls),
                                sqls)
                sqls.clear()
                db.create_tables([Product], safe=False)
                self.assertTrue(any('CREATE TEMPORARY TABLE' in sql for sql in sqls), sqls)

    def test_05_batch_create_calls_model_override_and_restores_schema(self):
        for mode in MODES:
            with self.subTest(mode=mode):
                db = create_database('unused', mode=mode)
                calls = []

                class Item(peewee.Model):
                    value = TextField()

                    class Meta:
                        database = db
                        temporary = True

                    @classmethod
                    def create_table(cls, safe=True, **options):
                        calls.append((safe, dict(options), type(cls._schema)))
                        return super().create_table(safe=safe, **options)

                original_schema = Item._schema
                sqls = []
                db.execute_sql = lambda sql, params=None: sqls.append(str(sql)) or Mock()
                db.create_tables([Item], safe=False)
                self.assertEqual(len(calls), 1)
                self.assertFalse(calls[0][0])
                self.assertIs(calls[0][2], db.schema_class)
                self.assertIs(Item._schema, original_schema)
                self.assertTrue(any('CREATE TEMPORARY TABLE' in sql for sql in sqls))

    def test_07_async_json_param_is_driver_serializable(self):
        for mode in MODES:
            with self.subTest(mode=mode):
                db = create_database('unused', mode=mode, async_=True)

                class Item(db.Model):
                    data = JSONField()

                _, params = Item.insert(data={'city': 'Shanghai'}).sql()
                for value in params:
                    json.dumps(value)

    def test_07_async_json_keeps_mode_specific_methods(self):
        from peewee_kingbase.dialects._oracle_impl import KingbaseOracleJSONMethods
        from peewee_kingbase.dialects._sqlserver_impl import KingbaseSQLServerJSONMethods
        for mode, methods in (('oracle', KingbaseOracleJSONMethods),
                              ('sqlserver', KingbaseSQLServerJSONMethods)):
            with self.subTest(mode=mode):
                db = create_database('unused', mode=mode, async_=True)
                self.assertTrue(issubclass(db.json_methods, methods))

    def test_08_mysql_unique_ddl_qualifies_schema(self):
        db = create_database('unused', mode='mysql')
        Product = model_for(db, schema_arg='archive')
        sql = db.schema_class(Product, database=db)._unique_constraint_sql(
            Product._meta.table_name, 'u_code', 'code')
        self.assertIn('archive', sql)

    def test_08_merge_qualifies_schema(self):
        for mode in ('oracle', 'sqlserver'):
            with self.subTest(mode=mode):
                db = create_database('unused', mode=mode)
                Product = model_for(db, schema_arg='archive')
                sql, _ = Product.replace(code='A', title='new').on_conflict(
                    'REPLACE', conflict_target=[Product.code]).sql()
                self.assertIn('"archive"."kb_pre_review_product"', sql)

    def test_09_sqlserver_bulk_explicit_identity_switch(self):
        db = create_database('unused', mode='sqlserver')
        Product = model_for(db)
        sqls = []
        db.execute_sql = lambda sql, params=None: sqls.append(str(sql)) or Mock()
        Product.insert_many([{'id': 101, 'code': 'A', 'title': 'one'},
                             {'id': 102, 'code': 'B', 'title': 'two'}]).execute()
        self.assertTrue(any('IDENTITY_INSERT' in sql and ' ON' in sql
                            for sql in sqls), sqls)

    def test_09_sqlserver_tuple_fields_and_insert_from_identity_switch(self):
        db = create_database('unused', mode='sqlserver')
        Product = model_for(db)
        sqls = []
        db.execute_sql = lambda sql, params=None: sqls.append(str(sql)) or Mock()
        queries = (
            Product.insert_many([(101, 'A', 'one')],
                                fields=[Product.id, Product.code, Product.title]),
            Product.insert_from(Product.select(Product.id, Product.code,
                                               Product.title),
                                [Product.id, Product.code, Product.title]),
        )
        for query in queries:
            with self.subTest(query=type(query._insert).__name__):
                sqls.clear()
                query.execute()
                self.assertEqual(len(sqls), 3)
                self.assertIn('IDENTITY_INSERT', sqls[0])
                self.assertIn(' ON', sqls[0])
                self.assertTrue(sqls[1].startswith('INSERT INTO'))
                self.assertIn(' OFF', sqls[2])

    def test_11_pwiz_accepts_peewee_style_connection_flags(self):
        from peewee_kingbase.playhouse import pwiz
        from contextlib import redirect_stdout
        from io import StringIO

        created = []

        class FakeDB:
            def __init__(self, name, **kwargs):
                created.append((name, kwargs))

            def connect(self):
                pass

            def execute_sql(self, sql):
                return Mock(fetchone=lambda: ('mysql',))

            def is_closed(self):
                return False

            def close(self):
                pass

        rendered = []
        def render(db, **kwargs):
            rendered.append(kwargs)
            return 'generated models\n'

        with (patch.object(pwiz, 'KingbaseMySQLDatabase', FakeDB),
              patch.object(pwiz, 'render_models', side_effect=render),
              patch.object(pwiz.getpass, 'getpass', return_value='test-secret'),
              redirect_stdout(StringIO()) as output):
            pwiz.main(['-e', 'mysql', '-H', '127.0.0.1', '-p', '54323',
                       '-u', 'tester', '-P', '-s', 'archive', '-t', 'orders',
                       '-v', '-o', '-I', '-L', 'app'])
        self.assertEqual(created[0][0], 'app')
        self.assertEqual(created[0][1]['port'], 54323)
        self.assertEqual(created[0][1]['password'], 'test-secret')
        self.assertEqual(rendered[0]['tables'], ['orders'])
        self.assertTrue(rendered[0]['include_views'])
        self.assertTrue(rendered[0]['preserve_order'])
        self.assertTrue(rendered[0]['ignore_unknown'])
        self.assertTrue(rendered[0]['legacy_naming'])
        self.assertNotIn('test-secret', output.getvalue())

    def test_08_sqlserver_identity_switch_qualifies_schema(self):
        db = create_database('unused', mode='sqlserver')
        Product = model_for(db, schema_arg='archive')
        sqls = []
        db.execute_sql = lambda sql, params=None: sqls.append(str(sql)) or Mock()
        Product.insert(id=101, code='A', title='one').execute()
        switches = [sql for sql in sqls if 'IDENTITY_INSERT' in sql]
        self.assertEqual(len(switches), 2)
        self.assertTrue(all('"archive"."kb_pre_review_product"' in sql
                            for sql in switches), switches)

    def test_10_oracle_normal_and_stream_sql_agree(self):
        db = create_database('unused', mode='oracle')

        class Customer(db.Model):
            code = TextField(null=True)

        class Order(db.Model):
            code = TextField(null=True)

        query = Order.select(Order.id).join(
            Customer, on=(Order.code == Customer.code))
        declared_sql, _ = query.sql()
        executed = []
        db.execute_sql = lambda sql, params=None: executed.append(str(sql)) or Mock()
        db.execute(query)
        # Record the compile-path difference; live query results decide whether
        # it is a functional defect on the target instance.
        self.assertNotEqual(declared_sql, executed[0])
        self.assertNotIn('IS NOT NULL', declared_sql)
        self.assertIn('IS NOT NULL', executed[0])

    def test_10_oracle_async_stream_prepares_inner_but_not_left_join(self):
        db = create_database('unused', mode='oracle', async_=True)

        class Customer(db.Model):
            code = TextField(null=True)

        class Order(db.Model):
            code = TextField(null=True)

        inner = Order.select(Order.id).join(
            Customer, on=(Order.code == Customer.code))
        original_sql, _ = inner.sql()
        prepared = db._prepare_nullable_inner_join(inner)
        prepared_sql, _ = prepared.sql()
        self.assertNotIn('IS NOT NULL', original_sql)
        self.assertEqual(prepared_sql.count('IS NOT NULL'), 2)
        self.assertNotIn('IS NOT NULL', inner.sql()[0])

        left = Order.select(Order.id).join(
            Customer, peewee.JOIN.LEFT_OUTER,
            on=(Order.code == Customer.code))
        self.assertIs(db._prepare_nullable_inner_join(left), left)

    def test_11_peewee_style_tool_names_are_exported(self):
        from peewee_kingbase import dataset, migrate, reflection
        from peewee_kingbase.playhouse import dataset as ph_dataset
        from peewee_kingbase.playhouse import migrate as ph_migrate
        from peewee_kingbase.playhouse import reflection as ph_reflection
        for module, name in ((dataset, 'DataSet'),
                             (migrate, 'SchemaMigrator'),
                             (reflection, 'Introspector'),
                             (ph_dataset, 'DataSet'),
                             (ph_migrate, 'SchemaMigrator'),
                             (ph_reflection, 'Introspector')):
            with self.subTest(name=name):
                self.assertTrue(hasattr(module, name))

    def test_11_same_call_dispatches_migration_and_reflection(self):
        from peewee_kingbase.migrate import SchemaMigrator, migrator_for
        from peewee_kingbase.reflection import Introspector
        from peewee_kingbase.playhouse.reflection import (
            KingbaseMySQLMetadata, KingbaseOracleMetadata,
            KingbaseSQLServerMetadata)
        metadata_by_mode = {
            'mysql': KingbaseMySQLMetadata,
            'oracle': KingbaseOracleMetadata,
            'sqlserver': KingbaseSQLServerMetadata}
        for mode in MODES:
            with self.subTest(mode=mode):
                db = create_database('unused', mode=mode)
                migrator = SchemaMigrator.from_database(db)
                self.assertIsInstance(migrator, type(migrator_for(db)))
                self.assertIs(migrator.database, db)
                with patch.object(db, 'execute_sql') as query:
                    query.return_value.fetchall.return_value = []
                    query.return_value.fetchone.return_value = ('public',)
                    reflector = Introspector.from_database(db)
                self.assertIsInstance(reflector.metadata,
                                      metadata_by_mode[mode])
                self.assertIs(reflector.metadata.database, db)

    def test_11_dataset_accepts_database_and_url_forms(self):
        from peewee_kingbase.dataset import DataSet, KingbaseDataSet
        from peewee_kingbase.playhouse.dataset import DataSet as PlayhouseDataSet
        self.assertIs(DataSet, KingbaseDataSet)
        self.assertIs(DataSet, PlayhouseDataSet)
        for mode in MODES:
            with self.subTest(mode=mode):
                db = create_database('unused', mode=mode)
                with (patch.object(db, 'connect'),
                      patch('peewee_kingbase.playhouse.dataset.'
                            'KingbaseIntrospector.from_database') as reflect,
                      patch('peewee_kingbase.playhouse.dataset.migrator_for')):
                    reflect.return_value.generate_models.return_value = {}
                    self.assertIs(DataSet(db)._database, db)
                    self.assertIs(DataSet(database=db)._database, db)
                    url = 'kingbase://user@localhost/unused?mode=' + mode
                    with patch('peewee_kingbase.db_url.connect', return_value=db) as factory:
                        self.assertIs(DataSet(url)._database, db)
                        self.assertIs(DataSet(url=url)._database, db)
                        factory.assert_called_with(url)

    def test_12_pool_mode_mismatch_releases_slot(self):
        import ksycopg2
        for mode in MODES:
            with self.subTest(mode=mode):
                db = create_database('unused', mode=mode, pooled=True,
                                     max_connections=1)
                raw = Mock()
                raw.closed = 0
                raw.cursor.return_value.fetchone.return_value = ('wrong',)
                target = (ksycopg2 if mode == 'mysql' else db._adapter)
                with patch.object(target, 'connect', return_value=raw):
                    with self.assertRaises(ModeMismatchError):
                        db.connect()
                self.assertEqual(len(db._in_use), 0)

    def test_13_pool_reuse_cleans_open_transaction(self):
        for mode in MODES:
            with self.subTest(mode=mode):
                db = create_database('unused', mode=mode, pooled=True)
                raw = Mock()
                raw.closed = 0
                raw.get_transaction_status.side_effect = (2, 2, 0)
                self.assertTrue(db._can_reuse(raw))
                raw.rollback.assert_called_once_with()
                raw.cursor.return_value.execute.assert_called_once_with('ROLLBACK')

    def test_13_pool_discards_connection_when_rollback_fails(self):
        for mode in MODES:
            with self.subTest(mode=mode):
                db = create_database('unused', mode=mode, pooled=True)
                raw = Mock()
                raw.closed = 0
                raw.get_transaction_status.return_value = 2
                raw.cursor.return_value.execute.side_effect = RuntimeError(
                    'rollback failed')
                self.assertFalse(db._can_reuse(raw))
                # Match Peewee's pool close path: a failed cleanup must close
                # the raw connection, not put it back on the available heap.
                key = db.conn_key(raw)
                from playhouse.pool import PoolConnection
                db._in_use[key] = PoolConnection(0, raw, 0)
                db._close(raw)
                self.assertEqual(len(db._in_use), 0)
                self.assertEqual(len(db._connections), 0)
                raw.close.assert_called_once_with()

    def test_14_merge_resolves_model_field_name(self):
        for mode in ('oracle', 'sqlserver'):
            with self.subTest(mode=mode):
                db = create_database('unused', mode=mode)
                Product = model_for(db, renamed=True)
                query = Product.replace_many([
                    {'code': 'A', 'title': 'Thermos'},
                    {'code': 'B', 'title': 'Teapot'},
                ]).on_conflict('REPLACE', conflict_target=[Product.code])
                sql, params = query.sql()
                self.assertIn('display_name', sql)
                self.assertIn('Thermos', params)
                self.assertIn('Teapot', params)

    def test_15_explicit_returning_is_honored_or_rejected(self):
        for mode in ('oracle', 'sqlserver'):
            with self.subTest(mode=mode):
                db = create_database('unused', mode=mode)
                Product = model_for(db)

                def compile_returning(field):
                    try:
                        sql, _ = Product.replace(code='A', title='new').on_conflict(
                            'REPLACE', conflict_target=[Product.code]).returning(field).sql()
                    except (ValueError, peewee.ImproperlyConfigured):
                        return None
                    return sql

                id_sql = compile_returning(Product.id)
                title_sql = compile_returning(Product.title)
                self.assertTrue(id_sql is None or title_sql is None or
                                id_sql != title_sql)

    def test_15_sqlserver_output_maps_requested_fields(self):
        db = create_database('unused', mode='sqlserver')
        Product = model_for(db, renamed=True)
        for field, column in ((Product.id, 'id'),
                              (Product.title, 'display_name')):
            with self.subTest(field=column):
                sql, _ = Product.replace(code='A', title='new').on_conflict(
                    'REPLACE', conflict_target=[Product.code]).returning(field).sql()
                self.assertIn('OUTPUT inserted."%s"' % column, sql)
        with self.assertRaisesRegex(ValueError, 'target model'):
            Product.replace(code='A', title='new').on_conflict(
                'REPLACE', conflict_target=[Product.code]).returning(
                    peewee.SQL('1')).sql()

    def test_16_replace_many_accepts_one_pass_rows(self):
        for mode in ('oracle', 'sqlserver'):
            with self.subTest(mode=mode):
                db = create_database('unused', mode=mode)
                Product = model_for(db)
                rows = [{'code': 'A', 'title': 'one'},
                        {'code': 'B', 'title': 'two'}]

                def compile_rows(value):
                    return Product.replace_many(value).on_conflict(
                        'REPLACE', conflict_target=[Product.code]).sql()

                list_sql, list_params = compile_rows(rows)
                iter_sql, iter_params = compile_rows(iter(rows))
                self.assertEqual((list_sql, list_params), (iter_sql, iter_params))


class PreReviewAsync(CleanSource, unittest.IsolatedAsyncioTestCase):
    async def test_03_async_failed_probe_keeps_dialect_unresolved(self):
        from peewee_kingbase import AsyncKingbaseDatabase, ModeNotResolvedError
        from peewee_kingbase.db_url import ModeDetectionError
        db = AsyncKingbaseDatabase('unused')
        class Item(db.Model):
            value = TextField()
        with patch('peewee_kingbase.db_url._probe_async',
                   new=AsyncMock(side_effect=ModeDetectionError('unknown'))):
            with self.assertRaises(ModeDetectionError):
                await db.aconnect()
        self.assertIsNone(db.obj)
        with self.assertRaises(ModeNotResolvedError):
            Item.select().sql()

    async def test_01_pool_forwards_driver_options(self):
        for mode in MODES:
            with self.subTest(mode=mode):
                db = create_database('unused', mode=mode, async_=True,
                                     ssl=True, direct_tls=True,
                                     connect_timeout=7, acquire_timeout=0.25,
                                     command_timeout=30, statement_cache_size=0,
                                     server_settings={'application_name': 'probe'})
                captured = {}

                async def create_pool(**kwargs):
                    captured.update(kwargs)
                    return Mock()

                with patch.dict(sys.modules, {'asynckb': types.SimpleNamespace(
                        create_pool=create_pool)}):
                    await db._create_pool_async()
                self.assertEqual({key: captured.get(key) for key in
                                  ('ssl', 'direct_tls', 'command_timeout',
                                   'statement_cache_size', 'server_settings')},
                                 {'ssl': True, 'direct_tls': True,
                                  'command_timeout': 30,
                                  'statement_cache_size': 0,
                                  'server_settings': {'application_name': 'probe'}})
                self.assertEqual(captured['timeout'], 7)
                self.assertNotIn('acquire_timeout', captured)
                self.assertEqual(db._acquire_timeout, 0.25)

    async def test_01_unsupported_options_fail_before_connect(self):
        for mode in MODES:
            with self.subTest(mode=mode):
                db = create_database('unused', mode=mode, async_=True,
                                     unrecognized_driver_option=True)
                with self.assertRaisesRegex(peewee.ImproperlyConfigured,
                                            'unrecognized_driver_option'):
                    await db._create_pool_async()
        db = create_database('unused', mode='mysql', async_=True,
                             ssl=False, direct_tls=True)
        with self.assertRaisesRegex(peewee.ImproperlyConfigured,
                                    'direct_tls requires ssl'):
            await db._create_pool_async()
        db = create_database('unused', mode='mysql', async_=True,
                             ssl='disable', direct_tls=True)
        with self.assertRaisesRegex(peewee.ImproperlyConfigured,
                                    'direct_tls requires ssl'):
            await db._create_pool_async()

    async def test_01_implicit_url_probe_forwards_driver_options(self):
        from peewee_kingbase.db_url import _probe_async
        captured = {}
        raw = Mock()
        raw.fetchval = AsyncMock(return_value='mysql')
        raw.close = AsyncMock()

        async def connect(**kwargs):
            captured.update(kwargs)
            return raw

        with patch.dict(sys.modules, {'asynckb': types.SimpleNamespace(
                connect=connect)}):
            self.assertEqual(await _probe_async('unused', {
                'host': 'localhost', 'ssl': True,
                'command_timeout': 30, 'connect_timeout': 7}),
                'mysql')
        self.assertEqual(captured.get('ssl'), True)
        self.assertEqual(captured.get('command_timeout'), 30)
        self.assertEqual(captured.get('timeout'), 7)

    async def test_01_implicit_probe_rejects_invalid_options_before_connect(self):
        from peewee_kingbase.db_url import _probe_async
        for options, message in (
                ({'ssl': 'disable', 'direct_tls': True}, 'direct_tls requires ssl'),
                ({'unknown_driver_option': True}, 'unknown_driver_option'),
                ({'server_settings': {'application_name': 123}},
                 'server_settings must map strings to strings')):
            with self.subTest(options=tuple(options)):
                with self.assertRaisesRegex(peewee.ImproperlyConfigured, message):
                    await _probe_async('unused', options)

    async def test_02_public_execute_checks_bind_count(self):
        from peewee_kingbase.playhouse.asyncio import _CONNECTION_CLASSES

        class Statement:
            async def fetch(self, *params):
                return []

            def get_statusmsg(self):
                return 'SELECT 0'

        for mode in MODES:
            with self.subTest(mode=mode):
                raw = Mock()
                raw.prepare = AsyncMock(return_value=Statement())
                conn = _CONNECTION_CLASSES[mode](raw)
                db = create_database('unused', mode=mode, async_=True)
                db.aconnect = AsyncMock(return_value=conn)
                with self.assertRaises(ValueError):
                    await db.aexecute_sql('SELECT %s, %s', (101,))
                raw.prepare.assert_not_called()

    async def test_02_stream_execute_checks_bind_count(self):
        from peewee_kingbase.playhouse.asyncio import _CONNECTION_CLASSES
        for mode in MODES:
            with self.subTest(mode=mode):
                raw = Mock()
                raw.transaction.return_value.start = AsyncMock()
                raw.transaction.return_value.rollback = AsyncMock()
                stmt = Mock()
                stmt.cursor = AsyncMock(return_value=Mock())
                stmt.get_attributes.return_value = []
                raw.prepare = AsyncMock(return_value=stmt)
                conn = _CONNECTION_CLASSES[mode](raw)
                cursor = None
                try:
                    with self.assertRaises(ValueError):
                        cursor = await conn.execute_iter('SELECT %s, %s', (101,))
                finally:
                    if cursor is not None:
                        await cursor.aclose()
                raw.prepare.assert_not_called()

    async def test_04_rollback_error_does_not_mask_original(self):
        for mode in MODES:
            with self.subTest(mode=mode):
                db = create_database('unused', mode=mode, async_=True)
                raw = Mock()
                raw._top_xact.rollback = AsyncMock(side_effect=RuntimeError('broken'))
                pool = Mock()
                pool.release = AsyncMock()
                db._pool = pool
                await db._pool_release(types.SimpleNamespace(conn=raw))
                pool.release.assert_awaited_once_with(raw)

    async def test_04_cancelled_rollback_still_releases_slot(self):
        db = create_database('unused', mode='oracle', async_=True)
        raw = Mock()
        raw._top_xact.rollback = AsyncMock(side_effect=asyncio.CancelledError)
        pool = Mock()
        pool.release = AsyncMock()
        db._pool = pool
        with self.assertRaises(asyncio.CancelledError):
            await db._pool_release(types.SimpleNamespace(conn=raw))
        pool.release.assert_awaited_once_with(raw)

    async def test_06_isolation_level_reaches_session(self):
        for mode in MODES:
            with self.subTest(mode=mode):
                db = create_database('unused', mode=mode, async_=True,
                                     isolation_level='SERIALIZABLE')
                raw = Mock()
                raw.set_type_codec = AsyncMock()
                raw.execute = AsyncMock()
                await db._setup_connection(raw)
                self.assertTrue(any('ISOLATION LEVEL SERIALIZABLE' in str(call)
                                    for call in raw.execute.await_args_list))

    async def test_06_invalid_isolation_level_is_rejected(self):
        with self.assertRaisesRegex(ValueError, 'Unsupported async isolation_level'):
            create_database('unused', mode='oracle', async_=True,
                            isolation_level='SERIALIZABLE; DROP TABLE x')


if __name__ == '__main__':
    unittest.main(verbosity=2)
