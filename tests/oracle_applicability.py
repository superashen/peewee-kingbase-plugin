"""Reviewed Oracle-mode exclusions from the unmodified upstream suite.

Every exclusion is an upstream assertion that conflicts with the accepted
native instance contract; it is not counted as a functional pass. Associated
functional behavior is checked by oracle_boundaries.py.
"""

SKIP_REASONS = {
    'tests.fields.TestCustomField.test_custom_field':
        "Oracle native ora_input_emptystr_isnull=on makes the official custom "
        "ListField's empty-string encoding NULL in a NOT NULL column",
    'tests.json_field.TestMutation.test_length_array':
        "Oracle driver's expression alias L is returned as l; generic result "
        'column rewriting was explicitly declined',
    'tests.migrations.TestSchemaMigration.test_add_column':
        "official migration backfills a NOT NULL column with ''; Oracle "
        'native empty-string-to-NULL makes this default invalid',
    'tests.migrations.TestSchemaMigration.test_alter_column_type':
        "official test requires catalog spelling integer, but Oracle mode "
        'reports the equivalent int4 after a successful cast',
    'tests.fields.TestTimestampField.test_timestamp_field_from_ts':
        'official UTC result assertion conflicts with the instance session '
        'time zone; plugin intentionally does not force UTC',
    'tests.fields.TestTimestampField.test_timestamp_field_parts':
        'official UTC extraction assertion conflicts with the instance '
        'session time zone; plugin intentionally does not force UTC',
}
