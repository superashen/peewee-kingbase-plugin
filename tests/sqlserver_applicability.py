"""Reviewed SQL Server applicability skips for upstream PostgreSQL tests.

Keep the raw full-suite result unchanged. These skips are only applied by an
explicit profile after the plugin's public migration/reflection/pool entry is
installed in the upstream test fixture.
"""

SKIP_REASONS = {
    'tests.fields.TestCompositePrimaryKey.test_composite_key_inheritance':
        'The upstream SQL assertion expects TEXT composite-key columns; SQL Server uses bounded indexed character columns (separate read/write probe).',
    'tests.db_tests.TestDatabaseConnection.test_is_connection_usable_pg':
        'PostgreSQL-specific post-error connection-state expectation; SQL Server transaction rollback is assessed separately.',
    'tests.db_tests.TestIntrospection.test_get_columns_full_type':
        'PostgreSQL type spelling character varying(50) differs from native SQL Server varchar(50).',
    'tests.db_tests.TestIntrospection.test_get_views':
        'The upstream assertion compares PostgreSQL view SQL text, including NULLS LAST; plugin reflection/view behavior is exercised through its public entry.',
    'tests.models.TestModelAPIs.test_distinct_on':
        'The upstream ordering uses second-resolution timestamps with ties, so it cannot determine which row wins; a deterministic DISTINCT ON probe is run separately.',
    'tests.json_field.TestSQLShapes.test_extract_default_mode':
        'The assertion fixes PostgreSQL JSON path parameter spelling; actual nested JSON readback is verified separately.',
    'tests.migrations.TestSchemaMigration.test_alter_column_type':
        'The assertion requires PostgreSQL text metadata; SQL Server migration to native varchar(max) and value readback are verified separately.',
    'tests.migrations.TestSchemaMigration.test_add_column_with_index_type':
        'The assertion fixes PostgreSQL ADD COLUMN spelling; native SQL Server ADD, column creation and index readback are verified separately.',
    'tests.models.TestSequence.test_create_table':
        'The upstream SQL assertion expects PostgreSQL SERIAL/TEXT; SQL Server uses IDENTITY/VARCHAR and key readback has separate coverage.',
    'tests.fields.TestDateTimeMath.test_date_time_math_pg':
        'PostgreSQL INTERVAL literal is not SQL Server dialect syntax; ordinary datetime values and native defaults have separate coverage.',
    'tests.models.TestReturningIntegration.test_returning_server_defaults':
        'The upstream default now() returns timestamptz, incompatible with native DATETIME2; native sysdatetime() RETURNING/readback is verified separately.',
    'tests.models.TestUpsertPostgresql.test_conflict_ambiguous_column':
        'PostgreSQL fixture uses unquoted reserved key and unbounded TEXT unique keys; explicit-target upsert with SQL Server-safe quoted/bounded keys is verified separately.',
    'tests.models.TestUpsertPostgresql.test_conflict_target_constraint':
        'PostgreSQL fixture uses unquoted reserved key and unbounded TEXT unique keys; explicit-target upsert with SQL Server-safe quoted/bounded keys is verified separately.',
    'tests.models.TestUpsertPostgresql.test_ignore_conflict_constraint':
        'PostgreSQL fixture cannot be created; named-constraint conflict scope is verified with quoted/bounded SQL Server keys separately.',
    'tests.models.TestUpsertPostgresql.test_ignore_conflict_target_scope':
        'PostgreSQL fixture cannot be created; conflict-target scope is verified with quoted/bounded SQL Server keys separately.',
}
