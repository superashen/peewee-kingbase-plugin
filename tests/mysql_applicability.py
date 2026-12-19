"""Explicit MySQL-mode exclusions for the broad upstream PostgreSQL run.

These exclusions apply only to the opt-in applicability run. They do not
change upstream tests or the preserved raw regression result.
"""


SKIP_REASONS = {}


def _register(test_class, methods, reason):
    for method in methods.split():
        test_id = '%s.%s' % (test_class, method)
        if test_id in SKIP_REASONS:
            raise ValueError('duplicate MySQL applicability entry: ' + test_id)
        SKIP_REASONS[test_id] = reason


_register(
    'tests.models.TestUpsertPostgresql',
    '''test_conflict_ambiguous_column test_conflict_target_constraint
       test_conflict_target_constraint_where test_conflict_update_excluded
       test_conflict_update_excluded2 test_ignore_conflict_constraint
       test_ignore_conflict_target_scope test_ignore_conflict_where
       test_update test_update_atomic test_update_ignore_with_conflict_target
       test_update_where_clause test_upsert_preserves_existing
       test_upsert_update_expression''',
    '官方 PostgreSQL ON CONFLICT 目标、约束名及 EXCLUDED 语义；MySQL 模式按 Peewee MySQL 冲突接口另测。')

_register(
    'tests.model_sql.TestOnConflictSQL',
    '''test_atomic_update test_atomic_update_subquery_in_function
       test_conflict_target_constraint_where test_on_conflict_named_constraint
       test_preserve_and_update test_preserve_with_where
       test_update_where_clause test_on_conflict_do_nothing''',
    '官方 PostgreSQL ON CONFLICT/RETURNING 的 SQL 字面断言；MySQL 模式使用 INSERT IGNORE/REPLACE/UPDATE 等价用例。')

_register(
    'tests.models.TestReturningIntegration',
    '''test_delete_returning test_update_returning test_no_return
       test_non_int_pk_returning test_returning_multi test_returning_query
       test_returning_server_defaults test_simple_returning''',
    '官方整类 requires_postgresql，要求默认 RETURNING 契约；MySQL 模式另测普通增删改和单条插入主键回填。')

_register(
    'tests.models.TestSequence',
    'test_create_table test_sequence',
    '官方 requires_pglike 的显式 SEQUENCE/SERIAL；MySQL 模式以 AUTO_INCREMENT 自增主键验证。')

_register(
    'tests.db_tests.TestDatabaseConnection',
    'test_is_connection_usable_pg',
    '官方 requires_postgresql 的事务异常后连接状态预期；MySQL 模式另测连接和显式事务边界。')
_register(
    'tests.models.TestDataModifyingCTEIntegration',
    'test_data_modifying_cte_delete',
    '官方仅在 PostgreSQL 下执行的数据修改 CTE 与 RETURNING 联动；不属于 MySQL 模式已承诺语义。')
_register(
    'tests.models.TestCTEIntegration',
    'test_recursive_cte test_recursive_cte2 test_recursive_cte_docs_example',
    '原版官方测试以 IS_MYSQL 跳过这三个递归 CTE 场景；测试运行器按 PostgreSQL '
    '协议加载时使其运行。金仓 MySQL 模式需在具体查询中显式统一递归列类型，'
    '该能力另由 CAST 专项验证。')
_register(
    'tests.migrations.TestSchemaMigration',
    'test_add_column_with_index_type',
    '原版官方方法标为 requires_pglike，断言 PostgreSQL 双引号 SQL；'
    'MySQL 模式生成反引号。列和索引的实际创建由插件迁移专项验证。')
_register(
    'tests.fields.TestDateTimeMath',
    'test_date_time_math_pg',
    '官方 PostgreSQL INTERVAL SQL 写法；MySQL 模式应使用其 date_add 专项而非 PG 语法。')
_register(
    'tests.json_field.TestPathExtract',
    'test_negative_index',
    '官方在 IS_MYSQL 下原本跳过的 JSON 负索引，不作为 MySQL 模式必交能力。')
_register(
    'tests.models.TestBulkCreateWithFK',
    'test_bulk_create_related_objects',
    '官方 requires_postgresql，依赖批量插入后每个对象回填主键；MySQL 模式另测批量写入及关联读取。')
_register(
    'tests.db_tests.TestAttachDatabase',
    'test_sqlite_schema_support',
    'SQLite ATTACH 与内存库 schema 专项；与金仓 MySQL 兼容模式无关。')

# The adapter intentionally preserves the instance time zone. These are
# environment-specific exclusions for the current non-UTC test instance.
_register(
    'tests.fields.TestDateFields',
    'test_to_timestamp',
    '当前实例会话为 Asia/Shanghai；原断言隐含 UTC，插件按已确认边界不默认改写时区。')
_register(
    'tests.fields.TestTimestampField',
    'test_timestamp_field_from_ts test_timestamp_field_parts',
    '当前实例会话为 Asia/Shanghai；原断言隐含 UTC，插件按已确认边界不默认改写时区。')

assert len(SKIP_REASONS) == 45
