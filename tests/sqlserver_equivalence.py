"""Test-only public-entry profile for SQL Server official failures."""

import re


ENTRY_PREFIXES = (
    'tests.migrations.', 'tests.reflection.',
    'tests.pool.TestPooledDatabaseIntegration.',
)
_CREATED_POOLS = []


def target_ids(raw):
    ids = []
    for label in raw['failed_tests'] + raw['error_tests']:
        match = re.fullmatch(r'(\w+) \((tests\.[\w.]+)\)', label)
        if not match:
            raise ValueError('unexpected raw test label: ' + label)
        test_id = '%s.%s' % (match.group(2), match.group(1))
        if test_id.startswith(ENTRY_PREFIXES):
            ids.append(test_id)
    if len(ids) != 36 or len(set(ids)) != 36:
        raise RuntimeError('expected 36 distinct SQL Server entry cases')
    return ids


def apply_entry_profile(db):
    from tests import kv, migrations, pool, reflection
    from peewee_kingbase import KingbaseKeyValue, create_database
    from peewee_kingbase.playhouse.kingbase_migrate import KingbaseSchemaMigrator
    from peewee_kingbase.playhouse.kingbase_reflection import (
        KingbaseIntrospector, generate_models)

    original_migrator = migrations.SchemaMigrator

    class TestOnlyMigratorDispatch(original_migrator):
        @classmethod
        def from_database(cls, database):
            if isinstance(database, type(db)):
                return KingbaseSchemaMigrator.from_database(database)
            return original_migrator.from_database(database)

    # Upstream also runs SQLite-specific migration tests in the same suite.
    # Keep their original factory; redirect only the Kingbase fixture.
    migrations.SchemaMigrator = TestOnlyMigratorDispatch
    kv.KeyValue = KingbaseKeyValue
    reflection.Introspector = KingbaseIntrospector
    reflection.generate_models = generate_models
    original_loader = pool.db_loader

    def plugin_pool_loader(engine, name='peewee_test', db_class=None,
                           **params):
        if db_class is pool.PooledPostgresqlDatabase:
            options = dict(db.connect_params)
            options.update(params)
            instance = create_database(db.database, mode='sqlserver',
                                       pooled=True, **options)
            _CREATED_POOLS.append(instance)
            return instance
        return original_loader(engine, name, db_class=db_class, **params)

    pool.db_loader = plugin_pool_loader


def close_entry_pools():
    for instance in _CREATED_POOLS:
        instance.close_all()
    _CREATED_POOLS.clear()
