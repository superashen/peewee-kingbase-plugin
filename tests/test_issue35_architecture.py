"""Architecture contract for the KingbaseES Peewee dialect package."""

import subprocess
import sys
import unittest
from importlib import import_module
from pathlib import Path

from peewee import Database, Model, MySQLDatabase, PostgresqlDatabase
from peewee import SchemaManager, TextField

from peewee_kingbase import create_database
from peewee_kingbase.playhouse.kingbase_base import KingbaseBaseDatabase
from peewee_kingbase.playhouse.dialects import (
    KingbaseMySQLDatabase, KingbaseOracleDatabase,
    KingbaseSQLServerDatabase)


class ArchitectureContract(unittest.TestCase):
    def test_plugin_layout_has_one_module_per_extension_and_mode(self):
        root = Path(__file__).resolve().parents[1] / 'peewee_kingbase'
        modules = {path.relative_to(root).as_posix()
                   for path in root.rglob('*.py')}
        expected = {'__init__.py', 'kingbase_peewee.py', 'kingbase_pwiz.py',
                    'playhouse/__init__.py', 'playhouse/kingbase_ext.py',
                    'playhouse/kingbase_base.py',
                    'playhouse/kingbase_async.py',
                    'playhouse/kingbase_pool.py',
                    'playhouse/kingbase_db_url.py',
                    'playhouse/kingbase_migrate.py',
                    'playhouse/kingbase_reflection.py',
                    'playhouse/kingbase_dataset.py',
                    'playhouse/dialects/__init__.py',
                    'playhouse/dialects/mysql.py',
                    'playhouse/dialects/oracle.py',
                    'playhouse/dialects/sqlserver.py'}
        self.assertEqual(modules, expected)

    def test_plain_model_binding_installs_each_dialect_schema(self):
        for mode in ('mysql', 'oracle', 'sqlserver'):
            with self.subTest(mode=mode):
                db = create_database('unused', mode=mode)

                class Item(Model):
                    value = TextField()

                    class Meta:
                        database = db

                self.assertIs(type(Item._schema), SchemaManager)
                db.bind([Item])
                self.assertIs(type(Item._schema), db.schema_class)

    def test_legacy_top_level_tool_imports_resolve_to_canonical_modules(self):
        for name in ('migrate', 'reflection', 'dataset', 'db_url'):
            with self.subTest(name=name):
                legacy = import_module('peewee_kingbase.' + name)
                canonical_name = 'peewee_kingbase.playhouse.kingbase_' + name
                self.assertIs(legacy, import_module(canonical_name))

    def test_dialects_share_database_base_without_claiming_upstream_dialect(self):
        for mode, cls in (('mysql', KingbaseMySQLDatabase),
                          ('oracle', KingbaseOracleDatabase),
                          ('sqlserver', KingbaseSQLServerDatabase)):
            with self.subTest(mode=mode):
                db = create_database('unused', mode=mode)
                self.assertIsInstance(db, cls)
                self.assertIsInstance(db, KingbaseBaseDatabase)
                self.assertIsInstance(db, Database)
                self.assertNotIsInstance(db, MySQLDatabase)
                self.assertNotIsInstance(db, PostgresqlDatabase)

    def test_synchronous_import_does_not_load_async_bridge(self):
        code = ('import sys, peewee_kingbase; '
                'from peewee_kingbase.kingbase_peewee import '
                'KingbaseMySQLDatabase; '
                'assert "playhouse.pwasyncio" not in sys.modules; '
                'assert "asynckb" not in sys.modules; '
                'assert "greenlet" not in sys.modules')
        subprocess.run([sys.executable, '-c', code], check=True)


if __name__ == '__main__':
    unittest.main()
