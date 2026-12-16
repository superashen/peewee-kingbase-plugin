"""MySQL compatibility-mode dialect implementation."""

from peewee import (Case, ColumnMetadata, CompositeKey, Context, Expression,
                    Field, Insert, IndexMetadata, ImproperlyConfigured, Join,
                    Model, MySQLDatabase, MySQLJSONMethods, OP,
                    PostgresqlDatabase, ViewMetadata, fn, is_model, sort_models)

from .base import (_catalog_column_details, _catalog_foreign_keys,
                   _mysql_reflected_full_type, _preload_kingbase_client_libs)
from .schema import KingbaseDeferredSchemaManager


class KingbaseMySQLCompiler(Context):
    """
    Kingbase MySQL mode compiler for CONCAT and JOIN syntax differences.
    Bare CAST(... AS CHAR) uses Peewee's native renderer so values longer than
    255 characters are not truncated by a fixed-length cast.
    """

    def sql(self, obj):
        if isinstance(obj, Expression) and obj.op in (OP.REGEXP, OP.IREGEXP):
            # This instance ignores BINARY on REGEXP. Use an explicit regex
            # flag so Peewee's regexp()/iregexp() return different row sets.
            flag = 'c' if obj.op == OP.REGEXP else 'i'
            return self.sql(fn.regexp_match(obj.lhs, obj.rhs, flag).is_null(False))
        if isinstance(obj, Expression) and obj.op == OP.CONCAT:
            return (self.literal('CONCAT(').sql(obj.lhs)
                    .literal(', ').sql(obj.rhs).literal(')'))
        if isinstance(obj, Join):
            return self._sql_join(obj)
        return super(KingbaseMySQLCompiler, self).sql(obj)

    def _sql_join(self, join_node):
        self.sql(join_node.lhs)
        self.literal(' %s ' % join_node.join_type)
        self.sql(join_node.rhs)
        if join_node._on is not None:
            self.literal(' ON ').sql(join_node._on)
        return self


class KingbaseMySQLSchemaManager(KingbaseDeferredSchemaManager):
    """Use MySQL quoting for the shared deferred-FK schema lifecycle."""

    def _unique_constraint_sql(self, table, name, column):
        schema = self.model._meta.schema
        target = ('`%s`.' % schema.replace('`', '``') if schema else '')
        target += '`%s`' % table.replace('`', '``')
        return 'ALTER TABLE %s ADD CONSTRAINT `%s` UNIQUE (`%s`)' % (
            target, name.replace('`', '``'), column.replace('`', '``'))


class KingbaseMySQLJSONMethods(MySQLJSONMethods):
    def set(self, field, keys, value):
        # V9R3C18's JSON_SET writes a nested missing key at the root when
        # its parent is absent. MySQL leaves the document unchanged.
        result = super(KingbaseMySQLJSONMethods, self).set(field, keys, value)
        if len(keys) < 2:
            return result
        parent_exists = fn.JSON_CONTAINS_PATH(field, 'one',
                                               self._path(keys[:-1]))
        return Case(None, ((parent_exists, result),), field)


class KingbaseMySQLDatabase(MySQLDatabase):
    # The PostgreSQL wire cursor's lastrowid is an OID, while the MySQL-mode
    # LAST_INSERT_ID() does not report explicitly supplied primary keys.
    # Kingbase supports RETURNING for both explicit and generated keys.
    # Keep Peewee's MySQL return contract for bulk inserts and SQL generation.
    # Private RETURNING supplies reliable keys for INSERT and REPLACE while
    # Peewee retains its usual handling of the result.
    returning_clause = False
    # The PostgreSQL wire driver returns VARBINARY as an encoded string,
    # whereas BYTEA comes back as a memoryview understood by BinaryUUIDField.
    field_types = dict(MySQLDatabase.field_types, UUIDB='BYTEA')
    json_methods = KingbaseMySQLJSONMethods
    # The server accepts OFFSET without LIMIT; Peewee's MySQL limit_max is
    # 2**64-1 and overflows the server's signed BIGINT parser.
    limit_max = None
    # The inherited MySQL default is not a KingbaseES session policy.
    sql_mode = None
    # 挂载定制的 DDL 引擎，解决外键约束报错
    # （Peewee 原生不读 schema_class；create_tables/bind 会实际使用它）
    schema_class = KingbaseMySQLSchemaManager
    # 挂载定制的语法树编译器，解决 CAST 等问题
    context_class = KingbaseMySQLCompiler

    @property
    def schema_migrator_class(self):
        # Resolve on demand: kingbase_migrate imports playhouse.migrate.
        from peewee_kingbase.playhouse.migrate import KingbaseMySQLMigrator
        return KingbaseMySQLMigrator

    def init(self, database, **kwargs):
        if 'sql_mode' in kwargs:
            raise ImproperlyConfigured(
                'KingbaseMySQLDatabase does not configure sql_mode; '
                'configure it on the KingbaseES server or explicitly '
                'on a session.')
        super(KingbaseMySQLDatabase, self).init(database, **kwargs)
        # MySQLDatabase injects its own default sql_mode as a driver option.
        # ksycopg2 does not accept it, and this adapter leaves the server's
        # session SQL mode unchanged.
        self.connect_params.pop('sql_mode', None)

    def execute_sql(self, sql, params=None):
        return super(KingbaseMySQLDatabase, self).execute_sql(sql, params)

    def execute(self, query, **context_options):
        ctx = self.get_sql_context(**context_options)
        sql, params = ctx.sql(query).query()
        if (isinstance(query, Insert) and
                query._query_type in (Insert.SIMPLE, Insert.MULTI) and
                query._returning is None and not query._as_rowcount and
                (query._on_conflict is None or
                 (query._on_conflict._action or '').upper() == 'REPLACE' or
                 query._on_conflict._update or
                 query._on_conflict._preserve) and
                getattr(query.table, '_meta', None) is not None):
            pk = query.table._meta.primary_key
            if isinstance(pk, Field) and not isinstance(pk, CompositeKey):
                sql += ' RETURNING `%s`' % pk.column_name.replace('`', '``')
        return self.execute_sql(sql, params)

    def _install_schema(self, model):
        """将模型的 SchemaManager 替换为金仓延后 FK 版本。"""
        model._schema = self.schema_class(model, database=self)

    def bind(self, models, bind_refs=True, bind_backrefs=True):
        """绑定模型时替换 SchemaManager，保证单表 create_table 也走延后 FK。"""
        super(KingbaseMySQLDatabase, self).bind(
            models, bind_refs=bind_refs, bind_backrefs=bind_backrefs)
        for model in models:
            self._install_schema(model)

    def create_tables(self, models, **options):
        """Create in dependency order through each model's Peewee hook."""
        from .schema import create_kingbase_tables
        create_kingbase_tables(self, models, options)

    @property
    def Model(self):
        """通过 db.Model 定义的模型默认使用延后 FK 的 Schema 管理器。"""
        if not hasattr(self, '_KingbaseMySQLModel'):
            class Meta:
                database = self
                schema_manager_class = KingbaseMySQLSchemaManager
            self._KingbaseMySQLModel = type(
                'BaseModel', (Model,), {'Meta': Meta})
        return self._KingbaseMySQLModel

    def _connect(self):
        """1. 过滤 DSN 参数，建立纯净底层连接"""
        try:
            _preload_kingbase_client_libs()
            import ksycopg2
        except ImportError as exc:
            raise ImproperlyConfigured(
                'ksycopg2 is required for synchronous KingbaseMySQLDatabase '
                'connections but is not installed in this environment.') from exc

        conn_kwargs = self.connect_params.copy()
        # Peewee 库名在 self.database；ksycopg2 需要 dbname。
        if 'dbname' not in conn_kwargs and self.database:
            conn_kwargs['dbname'] = self.database
        conn_kwargs.pop('database', None)

        # 清理 ksycopg2 不认识的 MySQL 专属参数
        for key in ['charset', 'use_unicode',
                    'client_flag', 'compress', 'interactive']:
            conn_kwargs.pop(key, None)

        conn = ksycopg2.connect(**conn_kwargs)
        conn.autocommit = True
        return conn

    def _set_server_version(self, conn):
        """2. 【版本伪造补丁】跳过 ksycopg2 的整数版本导致 .lower() 报错"""
        self.server_version = (8, 0, 0)

    def _normalize_schema_name(self, schema=None):
        # MySQL calls the current database a schema; the wire-protocol
        # catalog stores its objects in the PostgreSQL ``public`` namespace.
        if schema is None or str(schema).lower() in (
                'public', str(self.database).lower()):
            return 'public'
        return schema

    def get_tables(self, schema=None):
        schema = self._normalize_schema_name(schema)
        cursor = self.execute_sql(
            'SELECT c.relname FROM pg_catalog.pg_class AS c '
            'JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace '
            "WHERE n.nspname = %s AND c.relkind IN ('r', 'p') "
            'ORDER BY c.relname',
            (schema,))
        return [table for table, in cursor.fetchall()]

    def get_views(self, schema=None):
        schema = self._normalize_schema_name(schema)
        cursor = self.execute_sql(
            'SELECT v.table_name, v.view_definition '
            'FROM information_schema.views v '
            'JOIN pg_catalog.pg_views p ON p.schemaname = v.table_schema '
            'AND p.viewname = v.table_name '
            "WHERE v.table_schema = %s AND LOWER(p.viewowner) <> 'system' "
            'ORDER BY v.table_name',
            (schema,))
        return [ViewMetadata(name, sql) for name, sql in cursor.fetchall()]

    def get_indexes(self, table, schema=None):
        # The MySQL parent issues SHOW INDEX, which is not accepted by the
        # Kingbase server even in MySQL compatibility mode. Its metadata
        # contract also has no SQL definition, unlike PostgreSQL metadata.
        indexes = PostgresqlDatabase.get_indexes(
            self, table, self._normalize_schema_name(schema))
        return [IndexMetadata(index.name, None, index.columns, index.unique,
                              index.table) for index in indexes]

    def _reflection_indexes(self, table, schema=None):
        return PostgresqlDatabase.get_indexes(
            self, table, self._normalize_schema_name(schema))

    def get_primary_keys(self, table, schema=None):
        schema = self._normalize_schema_name(schema)
        cursor = self.execute_sql(
            'SELECT kc.column_name FROM information_schema.table_constraints tc '
            'JOIN information_schema.key_column_usage kc ON '
            'tc.constraint_name = kc.constraint_name AND '
            'tc.table_schema = kc.table_schema AND '
            'tc.table_name = kc.table_name '
            'WHERE tc.constraint_type = %s AND tc.table_schema = %s '
            'AND tc.table_name = %s ORDER BY kc.ordinal_position',
            ('PRIMARY KEY', schema, table))
        return [name for name, in cursor.fetchall()]

    def get_foreign_keys(self, table, schema=None):
        return _catalog_foreign_keys(
            self, table, self._normalize_schema_name(schema))

    def get_columns(self, table, schema=None):
        schema = self._normalize_schema_name(schema)
        query = (
            'SELECT column_name, data_type, is_nullable, column_default, '
            'character_maximum_length, numeric_precision, numeric_scale '
            'FROM information_schema.columns '
            'WHERE table_schema = %s AND table_name = %s '
            'ORDER BY ordinal_position')
        cursor = self.execute_sql(query, (schema, table))
        rows = cursor.fetchall()
        primary_keys = set(self.get_primary_keys(table, schema))
        catalog = _catalog_column_details(self, table, schema)
        columns = []
        for (name, data_type, null, default, char_length, precision,
             scale) in rows:
            _, identity = catalog.get(name, (None, False))
            columns.append(ColumnMetadata(
                name=name,
                data_type=data_type,
                null=(str(null).upper() == 'YES'),
                primary_key=name in primary_keys,
                table=table,
                default=default,
                full_type=_mysql_reflected_full_type(
                    data_type, char_length, precision, scale),
                identity=identity or bool(default and str(default).startswith(
                    ('nextval(', 'unique_rowid(')))))
        return columns

    def last_insert_id(self, cursor, query_type):
        """Read the key from a private RETURNING clause without extra SQL."""
        if cursor.description:
            row = cursor.fetchone()
            if row is not None:
                return row[0]
        return cursor.lastrowid

    def table_exists(self, table_name, schema=None):
        """Check a table in the target schema without reading size metadata."""
        if is_model(table_name):
            schema = table_name._meta.schema
            table_name = table_name._meta.table_name
        schema = self._normalize_schema_name(schema)
        # information_schema.tables invokes sys_freespace on this KingbaseES
        # version, which is unavailable to ordinary database roles.
        query = """
            SELECT 1 FROM pg_catalog.pg_class AS c
            JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
            WHERE c.relname = %s AND n.nspname = %s
              AND c.relkind IN ('r', 'p')
        """
        cursor = self.execute_sql(query, (table_name, schema))
        return cursor.fetchone() is not None

    def get_binary_type(self):
        """
        官方 tests 在加载 BlobField 时会调用 database.get_binary_type()。
        MySQLDatabase 默认返回 PyMySQL 的 mysql.Binary；金仓走 ksycopg2 时需改用
        ksycopg2.extensions.Binary，否则在未安装 pymysql 时导入 tests 包即报错。
        """
        try:
            from ksycopg2.extensions import Binary
            return Binary
        except ImportError:
            return bytes
