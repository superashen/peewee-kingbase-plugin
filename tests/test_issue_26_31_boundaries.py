"""Offline contracts for the issue #26/#28/#29/#30/#31 boundary fixes."""

import asyncio
import decimal
import io
import os
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import Mock, patch

from peewee import ImproperlyConfigured, SQL, TextField

from peewee_kingbase import AsyncKingbaseDatabase, create_database
from peewee_kingbase.playhouse.kingbase_db_url import _parse, _probe_async, connect
from peewee_kingbase.playhouse.dialects.sqlserver import _decode_money
from peewee_kingbase.playhouse.kingbase_base import KingbasePsycopgAdapter
from peewee_kingbase.playhouse.kingbase_dataset import DataSet
from peewee_kingbase.playhouse.kingbase_migrate import KingbaseSQLServerMigrator
from peewee_kingbase import pwiz
from peewee_kingbase.playhouse.kingbase_base import ModeMismatchError


class IssueBoundaries(unittest.TestCase):
    def test_money_locale_text_and_negative_parentheses(self):
        cases = {'$1,234.56': '1234.56', '￥100.00': '100.00',
                 '-￥50.00': '-50.00', '($50.00)': '-50.00'}
        for value, expected in cases.items():
            self.assertEqual(_decode_money(value), decimal.Decimal(expected))

    def test_dataset_rejects_concrete_and_resolved_async(self):
        concrete = create_database('unused', mode='mysql', async_=True)
        with self.assertRaisesRegex(ValueError, 'synchronous database'):
            DataSet(concrete)
        deferred = AsyncKingbaseDatabase('unused', mode='mysql')
        with self.assertRaisesRegex(ValueError, 'synchronous database'):
            DataSet(deferred)

    def test_async_reinit_consumes_pool_controls(self):
        db = create_database(None, mode='oracle', async_=True)
        db.init('unused', host='localhost', pool_size=20, pool_min_size=2,
                acquire_timeout=3.5)
        self.assertEqual((db._pool_size, db._pool_min_size,
                          db._acquire_timeout), (20, 2, 3.5))
        self.assertNotIn('pool_size', db.connect_params)
        self.assertNotIn('pool_min_size', db.connect_params)
        self.assertNotIn('acquire_timeout', db.connect_params)

    def test_url_pool_scheme_and_options(self):
        url = 'kingbase+pool://user:pw@localhost/unused?mode=mysql&stale_timeout=0.5'
        db = connect(url)
        self.assertEqual(db._stale_timeout, 0.5)
        with self.assertRaisesRegex(ValueError, 'require pooling'):
            connect('kingbase://user@localhost/unused?mode=mysql&max_connections=2')
        with self.assertRaisesRegex(ValueError, 'requires pooled=true'):
            _parse(url, None, False)

    def test_missing_sync_probe_driver_is_configuration_error(self):
        with patch('peewee_kingbase.playhouse.kingbase_base._load_kingbase_driver',
                   side_effect=ImproperlyConfigured('missing driver')):
            with self.assertRaises(ImproperlyConfigured):
                connect('kingbase://user@localhost/unused')

    def test_missing_async_probe_driver_is_configuration_error(self):
        with patch.dict(sys.modules, {'asynckb': None}):
            with self.assertRaisesRegex(ImproperlyConfigured, 'asynckb'):
                asyncio.run(_probe_async('unused', {}))

    def test_connection_is_closed_when_initialization_fails(self):
        conn = Mock()
        driver, extensions, extras = Mock(), Mock(), Mock()
        driver.connect.return_value = conn
        extensions.register_type.side_effect = ValueError('bad codec')
        db = Mock(database='unused', _register_unicode=True, _encoding=None)
        with patch('peewee_kingbase.playhouse.kingbase_base._load_kingbase_driver',
                   return_value=(driver, extensions, extras)):
            with self.assertRaisesRegex(ValueError, 'bad codec'):
                KingbasePsycopgAdapter().connect(db)
        conn.close.assert_called_once_with()

    def test_sqlserver_check_literal_does_not_trigger_with_values(self):
        db = create_database('unused', mode='sqlserver')
        migrator = KingbaseSQLServerMigrator(db)
        field = TextField(constraints=[SQL("CHECK (note <> 'default')")])
        statement = migrator.alter_add_column(
            'items', 'note', field, with_context=True)
        self.assertNotIn('WITH VALUES', statement.query()[0])
        with_default = TextField(constraints=[SQL("DEFAULT 'ready'")])
        statement = migrator.alter_add_column(
            'items', 'ready', with_default, with_context=True)
        self.assertIn('WITH VALUES', statement.query()[0])
        named_default = TextField(constraints=[
            SQL('CONSTRAINT df_ready DEFAULT \'ready\'')])
        statement = migrator.alter_add_column(
            'items', 'named', named_default, with_context=True)
        self.assertIn('WITH VALUES', statement.query()[0])

    def test_async_cold_start_probes_once(self):
        async def check():
            db = AsyncKingbaseDatabase('unused')
            fake = Mock()
            fake.aconnect = unittest.mock.AsyncMock(return_value=True)
            with patch('peewee_kingbase.playhouse.kingbase_db_url._probe_async',
                       new=unittest.mock.AsyncMock(return_value='mysql')) as probe:
                with patch.object(db, '_activate', return_value=fake) as activate:
                    # Activation normally publishes the concrete object.
                    activate.side_effect = lambda mode: db.initialize(fake)
                    await asyncio.gather(*(db.aconnect() for _ in range(8)))
                    self.assertEqual(probe.await_count, 1)
        asyncio.run(check())

    def test_pwiz_table_list_trims_whitespace_and_reports_mode_error(self):
        db = Mock()
        db.execute_sql.return_value.fetchone.return_value = ('mysql',)
        db.is_closed.return_value = False
        env = {'KINGBASE_HOST': 'localhost', 'KINGBASE_MYSQL_PORT': '54323',
               'KINGBASE_USER': 'user', 'KINGBASE_PASSWORD': 'placeholder'}
        with patch.dict(os.environ, env), patch.object(
                pwiz, 'KingbaseMySQLDatabase', return_value=db), patch.object(
                pwiz, 'render_models', return_value='models') as render:
            with redirect_stdout(io.StringIO()):
                pwiz.main(['--mode', 'mysql', '--database', 'unused',
                           '--tables', 'first, second'])
            self.assertEqual(render.call_args.kwargs['tables'],
                             ['first', 'second'])
            db.connect.side_effect = ModeMismatchError('wrong mode')
            stderr = io.StringIO()
            with redirect_stderr(stderr), self.assertRaises(SystemExit) as error:
                pwiz.main(['--mode', 'mysql', '--database', 'unused'])
            self.assertEqual(error.exception.code, 2)
            self.assertIn('wrong mode', stderr.getvalue())


if __name__ == '__main__':
    unittest.main()
