"""Test-only public-entry reruns for Oracle's official-suite failures."""

ENTRY_IDS = (
    'tests.reflection.TestReflection.test_col_types',
    'tests.reflection.TestReflection.test_get_field',
    'tests.pool.TestPooledDatabaseIntegration.test_pool_with_models',
    'tests.pool.TestPooledDatabaseIntegration.test_pooled_database_integration',
    'tests.models.TestUpsertPostgresql.test_conflict_target_constraint',
)


def apply_entry_profile(db):
    from tests import models, pool, reflection
    from peewee_kingbase import create_database
    from peewee_kingbase.playhouse.reflection import KingbaseIntrospector

    reflection.Introspector = KingbaseIntrospector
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
