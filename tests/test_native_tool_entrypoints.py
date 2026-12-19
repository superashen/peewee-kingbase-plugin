"""Peewee 4.2.6 migration and native URL entrypoint contracts."""

import unittest
from unittest.mock import patch

from playhouse import db_url as peewee_db_url

from peewee_kingbase import (KingbaseDatabase, PooledKingbaseDatabase,
                             create_database)
from peewee_kingbase.playhouse.kingbase_db_url import (connect as plugin_connect,
                                   register_database)
from peewee_kingbase.playhouse.kingbase_migrate import (KingbaseMigrator, SchemaMigrator,
                                    migrator_for)


class NativeToolEntrypoints(unittest.TestCase):
    def setUp(self):
        self.original_schemes = dict(peewee_db_url.schemes)

    def tearDown(self):
        peewee_db_url.schemes.clear()
        peewee_db_url.schemes.update(self.original_schemes)

    def test_direct_migrator_matches_existing_dispatch(self):
        for mode in ('mysql', 'oracle', 'sqlserver'):
            with self.subTest(mode=mode):
                db = create_database('unused', mode=mode)
                direct = KingbaseMigrator(db)
                self.assertIs(type(direct), type(migrator_for(db)))
                self.assertIs(type(direct),
                              type(SchemaMigrator.from_database(db)))
                self.assertIs(direct.database, db)

                proxy = KingbaseDatabase('unused', mode=mode)
                self.assertIs(type(KingbaseMigrator(proxy)), type(direct))

        with self.assertRaises(TypeError):
            KingbaseMigrator(object())

    def test_native_registration_is_opt_in_and_preserves_plugin_url(self):
        self.assertEqual(peewee_db_url.schemes, self.original_schemes)
        register_database()
        register_database()  # Repeated explicit registration is harmless.
        cases = (
            ('kingbase://user:pw@localhost/unused?mode=mysql',
             KingbaseDatabase, 'mysql'),
            ('kingbase://user:pw@localhost/unused?mode=oracle&pooled=true',
             PooledKingbaseDatabase, 'oracle'),
            ('kingbase+pool://user:pw@localhost/unused?mode=sqlserver',
             PooledKingbaseDatabase, 'sqlserver'),
        )
        for url, cls, mode in cases:
            with self.subTest(url=url):
                db = peewee_db_url.connect(url)
                self.assertIsInstance(db, cls)
                self.assertEqual(db.kes_mode, mode)
                self.assertTrue(db.is_closed())

        legacy = plugin_connect(
            'kingbase://user:pw@localhost/unused?mode=oracle')
        self.assertEqual(legacy.kes_mode, 'oracle')

    def test_native_implicit_mode_and_encoded_credentials(self):
        register_database()
        db = peewee_db_url.connect(
            'kingbase://user:p%40ss@localhost/unused',
            unquote_password=True)
        self.assertIsNone(db.kes_mode)
        self.assertEqual(db._options['password'], 'p@ss')
        with patch('peewee_kingbase.playhouse.kingbase_db_url._probe_sync',
                   return_value='oracle'):
            db._resolve_sync()
        self.assertEqual(db.kes_mode, 'oracle')

    def test_native_registration_rejects_collisions_and_invalid_pool(self):
        peewee_db_url.schemes['kingbase'] = object()
        before = dict(peewee_db_url.schemes)
        with self.assertRaisesRegex(ValueError, 'already registered'):
            register_database()
        self.assertEqual(peewee_db_url.schemes, before)

        register_database(replace=True)
        with self.assertRaisesRegex(ValueError, 'requires pooled=true'):
            peewee_db_url.connect(
                'kingbase+pool://user@localhost/unused?pooled=false')
        with self.assertRaisesRegex(ValueError, 'pooled must be true or false'):
            peewee_db_url.connect(
                'kingbase://user@localhost/unused?pooled=maybe')


if __name__ == '__main__':
    unittest.main()
