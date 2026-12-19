"""Test-only public-entry reruns for Oracle's official-suite failures."""

ENTRY_IDS = (
    'tests.reflection.TestReflection.test_col_types',
    'tests.reflection.TestReflection.test_get_field',
    'tests.pool.TestPooledDatabaseIntegration.test_pool_with_models',
    'tests.pool.TestPooledDatabaseIntegration.test_pooled_database_integration',
    'tests.models.TestUpsertPostgresql.test_conflict_target_constraint',
)


def apply_entry_profile(db):
    from tests import kv, migrations, models, pool, reflection
    from peewee_kingbase import KingbaseKeyValue, create_database
    from peewee_kingbase.playhouse.kingbase_migrate import SchemaMigrator
    from peewee_kingbase.playhouse.kingbase_reflection import (
        KingbaseIntrospector, generate_models)
    from peewee_kingbase.playhouse.dialects import KingbaseOracleDatabase

    upstream_migrator = migrations.SchemaMigrator
    class PluginAwareSchemaMigrator(upstream_migrator):
        @classmethod
        def from_database(cls, database):
            if isinstance(database, KingbaseOracleDatabase):
                return SchemaMigrator.from_database(database)
            return upstream_migrator.from_database(database)

    migrations.SchemaMigrator = PluginAwareSchemaMigrator
    kv.KeyValue = KingbaseKeyValue
    reflection.Introspector = KingbaseIntrospector
    reflection.generate_models = generate_models
    original_loader = pool.db_loader

    def plugin_pool_loader(engine, name='peewee_test', db_class=None,
                           **params):
        if db_class is pool.PooledPostgresqlDatabase:
            options = dict(db.connect_params)
            options.update(params)
            return create_database(db.database, mode='oracle', pooled=True,
                                   **options)
        return original_loader(engine, name, db_class=db_class, **params)

    pool.db_loader = plugin_pool_loader
    # The upstream model's empty-string default becomes NULL on this Oracle
    # instance. Give the conflict-target test a valid nonempty default so it
    # can actually reach the upsert operation under review.
    extra = models.UKV._meta.fields['extra']
    extra.default = 'fixture-default'
    models.UKV._meta.defaults[extra] = 'fixture-default'
    models.UKV._meta._default_by_name['extra'] = 'fixture-default'
