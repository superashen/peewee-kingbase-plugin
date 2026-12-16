"""Shared quoted-mode MERGE and PostgreSQL-wire JSONB behavior."""

from collections.abc import Iterable, Mapping

from peewee import (Context, Field, Insert, ModelIndex, Node,
                    PostgresqlJSONMethods, SQL, SelectBase, Value)


class KingbasePgWireJSONMethods(PostgresqlJSONMethods):
    def update(self, field, value):
        # Oracle mode resolves JSONB || JSONB as varchar concatenation. For
        # JSON objects, apply the same shallow, last-key-wins merge with
        # jsonb_set(), which is available in this compatibility mode.
        if not isinstance(value, Mapping):
            return super(KingbasePgWireJSONMethods, self).update(field, value)
        result = field
        for key, item in value.items():
            result = self.set(result, (key,), item)
        return result


class KingbaseMergeCompiler(Context):
    """MERGE rendering shared by the quoted-identifier modes."""

    merge_mode = 'KingbaseES'
    merge_source_suffix = ' FROM DUAL'
    merge_output_clause = False

    def sql(self, obj):
        if isinstance(obj, Insert) and getattr(obj, '_on_conflict', None) is not None:
            if self._is_replace_insert(obj):
                return self._sql_merge_insert(obj)
        return super(KingbaseMergeCompiler, self).sql(obj)

    @staticmethod
    def _is_replace_insert(query):
        on_conflict = getattr(query, '_on_conflict', None)
        return bool(on_conflict and (on_conflict._action or '').upper() == 'REPLACE')

    @staticmethod
    def _merge_alias_name(column):
        if isinstance(column, Field):
            # A quoted identifier may legitimately contain a dot or quote.
            return column.column_name
        name = getattr(column, 'column_name', None) or getattr(column, 'name', None) or str(column)
        if '.' in name:
            name = name.rsplit('.', 1)[-1]
        return name.strip('"')

    @staticmethod
    def _merge_field(meta, key):
        if isinstance(key, Field):
            return key if meta.columns.get(key.column_name) is key else None
        return meta.combined.get(key) if isinstance(key, str) else None

    @staticmethod
    def _quoted_name(name):
        return '"%s"' % name.replace('"', '""')

    def _merge_unique_targets(self, table):
        """Return model-declared keys that can identify an entire MERGE row.

        A partial or expression-based unique index does not establish that
        equality on the inserted columns identifies a row unconditionally.
        """
        meta = table._meta
        candidates = []
        seen = set()

        def add(fields):
            if not fields or not all(
                    isinstance(field, Field) and
                    meta.columns.get(field.column_name) is field
                    for field in fields):
                return
            names = tuple(field.column_name for field in fields)
            key = frozenset(names)
            if len(key) != len(names) or key in seen:
                return
            candidates.append(names)
            seen.add(key)

        add(meta.get_primary_keys())
        for index in meta.fields_to_index():
            if (isinstance(index, ModelIndex) and index._unique and
                    index._where is None):
                add(index._expressions)
        return candidates

    def _render_merge_source(self, rows, columns, defaults):
        row_sqls = []
        row_params = []
        for row in rows:
            select_parts = []
            for i, col in enumerate(columns):
                from_default = False
                if isinstance(row, Mapping):
                    for key in (col, getattr(col, 'name', None),
                                getattr(col, 'column_name', None)):
                        if key in row:
                            value = row[key]
                            break
                    else:
                        if col in defaults:
                            value = defaults[col]
                            from_default = True
                        elif getattr(col, 'null', False):
                            value = None
                        else:
                            raise ValueError('Missing value for %s.' % col.name)
                else:
                    if i < len(row):
                        value = row[i]
                    elif col in defaults:
                        value = defaults[col]
                        from_default = True
                    elif getattr(col, 'null', False):
                        value = None
                    else:
                        raise ValueError('Missing value for %s.' % col.name)
                if from_default and callable(value):
                    value = value()
                alias = self._merge_alias_name(col)
                value_ctx = self.as_new()
                converter = col.db_value if isinstance(col, Field) else None
                value_ctx.sql(value if isinstance(value, Node) else Value(
                    value, converter=converter, unpack=False))
                select_parts.append(''.join(value_ctx._sql) + ' AS ' +
                                    self._quoted_name(alias))
                row_params.extend(value_ctx._values)
            row_sqls.append('SELECT ' + ', '.join(select_parts) +
                            self.merge_source_suffix)
        if len(row_sqls) == 1:
            return row_sqls[0], row_params
        return ' UNION ALL '.join(row_sqls), row_params

    def _sql_merge_insert(self, query):
        query._query_type = (Insert.SIMPLE if isinstance(query._insert, Mapping)
                             else Insert.MULTI)
        conflict = query._on_conflict
        for option in ('_update', '_preserve', '_conflict_where', '_where'):
            if getattr(conflict, option, None) is not None:
                raise ValueError('%s MERGE does not support %s with REPLACE.' %
                                 (self.merge_mode, option[1:]))
        explicit_returning = (getattr(query, '_returning', None) and
                              query._return_cursor)
        if explicit_returning and not self.merge_output_clause:
            raise ValueError('%s MERGE does not support explicit returning().' %
                             self.merge_mode)
        if not self.merge_output_clause and not query._return_cursor:
            # Oracle MERGE has no result set. Suppress the implicit PK
            # RETURNING added by ModelInsert and return its rowcount.
            query._returning = ()
            query._as_rowcount = True
        table = query.table
        if getattr(table, '_meta', None) is None:
            raise ValueError('%s MERGE requires a Model table.' %
                             self.merge_mode)
        rows = query._insert
        if isinstance(rows, Mapping):
            rows = [rows]
        elif isinstance(rows, (SQL, SelectBase)):
            raise ValueError('%s MERGE does not support INSERT from a query.' %
                             self.merge_mode)
        elif isinstance(rows, Iterable) and not isinstance(rows, (list, tuple, str, bytes)):
            rows = list(rows)
        elif not isinstance(rows, (list, tuple)):
            rows = [rows]
        if not rows:
            raise ValueError('%s MERGE requires at least one row.' %
                             self.merge_mode)

        defaults = query.get_default_data()
        columns = query._columns
        if not columns and rows and all(isinstance(row, Mapping) for row in rows):
            # get_default_columns() also contains fields absent from a sparse
            # replace(). Such fields must not become NULL-valued MERGE input or
            # count as inferable conflict targets.
            meta = table._meta
            def column_names(row):
                names = set()
                for key in row:
                    field = self._merge_field(meta, key)
                    if field is None:
                        raise ValueError('%s MERGE column %r is not a field of '
                                         'the target model.' % (self.merge_mode, key))
                    names.add(field.column_name)
                return names
            row_names = column_names(rows[0])
            names = row_names | {field.column_name for field in defaults}
            if any(column_names(row) != row_names
                   for row in rows[1:]):
                raise ValueError('%s MERGE rows must use the same columns.' %
                                 self.merge_mode)
            columns = [field for field in table._meta.sorted_fields
                       if field.column_name in names]
        elif columns:
            columns = [getattr(table, col) if isinstance(col, str) else col
                       for col in columns]
            supplied = {self._merge_alias_name(col) for col in columns}
            columns.extend(field for field in defaults
                           if self._merge_alias_name(field) not in supplied)
        if not columns:
            columns = query.get_default_columns()
        if not columns:
            raise ValueError('%s MERGE rewrite requires explicit columns.' %
                             self.merge_mode)

        target_columns = None
        meta = table._meta
        candidates = self._merge_unique_targets(table)
        inserted_names = {self._merge_alias_name(col) for col in columns}
        if conflict is not None and getattr(conflict, '_conflict_target', None):
            target = []
            for col in conflict._conflict_target:
                if isinstance(col, str):
                    col = meta.combined.get(col)
                if (not isinstance(col, Field) or
                        meta.columns.get(col.column_name) is not col):
                    raise ValueError(
                        '%s MERGE conflict target must reference fields '
                        'of the target model.' % self.merge_mode)
                target.append(col.column_name)
            if not all(name in inserted_names for name in target):
                raise ValueError(
                    '%s MERGE conflict target must be present in inserted '
                    'columns.' % self.merge_mode)
            if (len(set(target)) != len(target) or
                    frozenset(target) not in
                    {frozenset(candidate) for candidate in candidates}):
                raise ValueError(
                    '%s MERGE conflict target must match a model-declared '
                    'primary key or non-partial unique index.' % self.merge_mode)
            target_columns = target

        if target_columns is None:
            matching = []
            for candidate in candidates:
                if all(name in inserted_names for name in candidate):
                    matching.append(candidate)

            if len(matching) > 1:
                raise ValueError(
                    '%s MERGE rewrite has multiple inferable conflict targets; '
                    'specify conflict_target explicitly.' % self.merge_mode)
            if not matching:
                raise ValueError(
                    '%s MERGE rewrite requires an explicit or inferable '
                    'conflict target.' % self.merge_mode)
            target_columns = matching[0]

        source_sql, source_params = self._render_merge_source(
            rows, columns, defaults)
        target = self._quoted_name(meta.table_name)
        if meta.schema:
            target = self._quoted_name(meta.schema) + '.' + target
        self.literal('MERGE INTO ').literal(target).literal(' t USING (').literal(source_sql).literal(') src ON (')
        self.literal(' AND '.join('t.%s = src.%s' %
                                  (self._quoted_name(name),
                                   self._quoted_name(name))
                                  for name in target_columns))
        self.literal(') ')
        self._values.extend(source_params)
        blocked = set(target_columns)
        updates = []
        for col in columns:
            alias = self._merge_alias_name(col)
            if alias in blocked:
                continue
            updates.append('t.%s = src.%s' %
                           (self._quoted_name(col.column_name),
                            self._quoted_name(alias)))
        if updates:
            self.literal('WHEN MATCHED THEN UPDATE SET ')
            self.literal(', '.join(updates))
            self.literal(' ')
        self.literal('WHEN NOT MATCHED THEN INSERT (')
        self.literal(', '.join(self._quoted_name(self._merge_alias_name(col))
                               for col in columns))
        self.literal(') VALUES (')
        self.literal(', '.join('src.%s' % self._quoted_name(
            self._merge_alias_name(col)) for col in columns))
        self.literal(')')
        if query._returning and self.merge_output_clause:
            returning = []
            for field in query._returning:
                if (not isinstance(field, Field) or
                        meta.columns.get(field.column_name) is not field):
                    raise ValueError('%s MERGE OUTPUT supports only fields '
                                     'of the target model.' % self.merge_mode)
                returning.append('inserted.%s' %
                                 self._quoted_name(field.column_name))
            self.literal(' OUTPUT ').literal(', '.join(returning))
        return self
