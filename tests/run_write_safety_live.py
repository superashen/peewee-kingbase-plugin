"""Disposable-table live checks for write correctness and transaction cleanup.

Supply the existing KINGBASE_* environment; no credentials are printed.
Run against an unmodified Peewee 4.2.6 source on PYTHONPATH.
"""

import os
from uuid import uuid4

from peewee import (AutoField, DatabaseError, ForeignKeyField, IntegrityError,
                    IntegerField, TextField, fn)

from peewee_kingbase import create_database


def connection(mode):
    prefix = 'KINGBASE_' + mode.upper()
    return create_database(
        os.getenv(prefix + '_ADMIN_DB') or os.environ['KINGBASE_DB'],
        mode=mode,
        host=os.getenv(prefix + '_HOST') or os.environ['KINGBASE_HOST'],
        port=int(os.environ[prefix + '_PORT']),
        user=os.getenv(prefix + '_USER') or os.environ['KINGBASE_USER'],
        password=os.getenv(prefix + '_PASSWORD') or
                 os.environ['KINGBASE_PASSWORD'])


def unique_name():
    return 'kbws_' + uuid4().hex[:12]


def expression_case(mode):
    db = connection(mode)
    table = unique_name()

    class Item(db.Model):
        id = AutoField()
        code = TextField(unique=True)
        note = TextField(null=True)

        class Meta:
            table_name = table

    try:
        db.connect()
        db.create_tables([Item], safe=False)
        query = Item.replace(code='expr', note=fn.LOWER('ABC')).on_conflict(
            action='REPLACE', conflict_target=[Item.code])
        cursor = db.execute(query)
        if hasattr(cursor, 'close'):
            cursor.close()
        actual = Item.get(Item.code == 'expr').note
        assert actual == 'abc', repr(actual)
    finally:
        try:
            db.drop_tables([Item], safe=True)
        finally:
            db.close()


def unsupported_merge_option_case(mode):
    db = connection(mode)
    table = unique_name()

    class Item(db.Model):
        id = AutoField()
        code = TextField(unique=True)
        note = TextField(null=True)

        class Meta:
            table_name = table

    try:
        db.connect()
        db.create_tables([Item], safe=False)
        Item.create(code='one', note='original')
        caught = None
        try:
            Item.insert(code='one', note='source').on_conflict(
                action='REPLACE', conflict_target=[Item.code],
                update={Item.note: 'requested'},
                conflict_where=(Item.note == 'original')).execute()
        except Exception as exc:
            caught = exc
        assert isinstance(caught, ValueError), (
            type(caught).__name__ if caught else 'no exception')
        assert Item.get(Item.code == 'one').note == 'original'
    finally:
        try:
            db.drop_tables([Item], safe=True)
        finally:
            db.close()


def identifier_case(mode):
    db = connection(mode)
    table = unique_name() + '"x'

    class Item(db.Model):
        id = AutoField()
        code = TextField(column_name='a.b', unique=True)
        note = TextField(column_name='say"hi', null=True)

        class Meta:
            table_name = table

    try:
        db.connect()
        db.create_tables([Item], safe=False)
        Item.replace(code='a', note='first').on_conflict(
            action='REPLACE', conflict_target=[Item.code]).execute()
        Item.replace(code='a', note='second').on_conflict(
            action='REPLACE', conflict_target=[Item.code]).execute()
        assert Item.select().count() == 1
        assert Item.get(Item.code == 'a').note == 'second'
    finally:
        try:
            db.drop_tables([Item], safe=True)
        finally:
            db.close()


def mysql_replace_key_case():
    db = connection('mysql')
    table = unique_name()

    class Item(db.Model):
        id = AutoField()
        code = TextField(unique=True)

        class Meta:
            table_name = table

    try:
        db.connect()
        db.create_tables([Item], safe=False)
        result = Item.replace(id=7, code='first').execute()
        assert result == 7, repr(result)
        result = Item.replace(id=7, code='second').execute()
        assert result == 7, repr(result)
        assert Item.get_by_id(7).code == 'second'
        generated = Item.replace(code='generated').execute()
        assert isinstance(generated, int) and generated > 0, repr(generated)
        assert Item.get_by_id(generated).code == 'generated'
    finally:
        try:
            db.drop_tables([Item], safe=True)
        finally:
            db.close()


def identity_failure_case():
    db = connection('sqlserver')
    table = unique_name()

    class Item(db.Model):
        id = AutoField()
        code = TextField(unique=True)

        class Meta:
            table_name = table

    try:
        db.connect()
        db.create_tables([Item], safe=False)
        Item.insert(id=1, code='first').execute()
        with db.atomic():
            caught = None
            try:
                Item.insert(id=1, code='duplicate').execute()
            except Exception as exc:
                caught = exc
            assert isinstance(caught, IntegrityError), (
                type(caught).__name__ if caught else 'no exception')
            # A caught insert error must not leave IDENTITY_INSERT or the
            # transaction in a state that blocks a later statement.
            Item.insert(id=2, code='later').execute()
        assert [row.id for row in Item.select().order_by(Item.id)] == [1, 2]
    finally:
        try:
            db.drop_tables([Item], safe=True)
        finally:
            db.close()


def ddl_failure_case(mode):
    db = connection(mode)
    table = unique_name()

    class Item(db.Model):
        id = IntegerField(primary_key=True)
        code = TextField(unique=True)

        class Meta:
            table_name = table

    quote = '`' if mode == 'mysql' else '"'
    quoted = quote + table + quote
    try:
        db.connect()
        db.execute_sql('CREATE TABLE %s (id INTEGER PRIMARY KEY, '
                       'code VARCHAR(255))' % quoted)
        db.execute_sql('INSERT INTO %s (id, code) VALUES (1, %s), '
                       '(2, %s)' % (quoted, '%s', '%s'), ('same', 'same'))
        caught = None
        try:
            with db.atomic():
                if mode == 'mysql':
                    # Peewee's MySQLDatabase skips create_table(safe=True)
                    # entirely when the table exists, so exercise the plugin
                    # constraint helper directly for this mode.
                    db.schema_class(Item, database=db).ensure_unique_constraints(
                        safe=True)
                else:
                    db.create_tables([Item], safe=True)
        except Exception as exc:
            caught = exc
        assert isinstance(caught, IntegrityError), (
            type(caught).__name__ if caught else 'no exception')
        assert db.execute_sql('SELECT count(*) FROM %s' % quoted).fetchone()[0] == 2
    finally:
        try:
            db.execute_sql('DROP TABLE IF EXISTS %s' % quoted)
        finally:
            db.close()


def ddl_index_failure_case(mode):
    db = connection(mode)
    table = unique_name()

    class Item(db.Model):
        id = IntegerField(primary_key=True)
        code = TextField()

        class Meta:
            table_name = table
            indexes = ((('code',), True),)

    quote = '`' if mode == 'mysql' else '"'
    quoted = quote + table + quote
    try:
        db.connect()
        db.execute_sql('CREATE TABLE %s (id INTEGER PRIMARY KEY, '
                       'code VARCHAR(255))' % quoted)
        db.execute_sql('INSERT INTO %s (id, code) VALUES (1, %s), '
                       '(2, %s)' % (quoted, '%s', '%s'), ('same', 'same'))
        caught = None
        try:
            with db.atomic():
                db.schema_class(Item, database=db).create_indexes(safe=True)
        except Exception as exc:
            caught = exc
        assert isinstance(caught, DatabaseError), (
            '%s: %s' % (type(caught).__name__, caught) if caught else
            'no exception')
        assert 'current transaction is aborted' not in str(caught).lower()
        assert db.execute_sql('SELECT count(*) FROM %s' % quoted).fetchone()[0] == 2
    finally:
        try:
            db.execute_sql('DROP TABLE IF EXISTS %s' % quoted)
        finally:
            db.close()


def ddl_fk_failure_case(mode):
    db = connection(mode)
    suffix = uuid4().hex[:12]
    parent_table = 'kbws_parent_' + suffix
    child_table = 'kbws_child_' + suffix

    class Parent(db.Model):
        id = IntegerField(primary_key=True)

        class Meta:
            table_name = parent_table

    class Child(db.Model):
        id = IntegerField(primary_key=True)
        parent = ForeignKeyField(Parent)

        class Meta:
            table_name = child_table

    quote = '`' if mode == 'mysql' else '"'
    quoted = quote + child_table + quote
    try:
        db.connect()
        db.execute_sql('CREATE TABLE %s (id INTEGER PRIMARY KEY, '
                       'parent_id INTEGER)' % quoted)
        caught = None
        try:
            with db.atomic():
                db.schema_class(Child, database=db).create_deferred_foreign_keys(
                    safe=True)
        except Exception as exc:
            caught = exc
        assert isinstance(caught, DatabaseError), (
            '%s: %s' % (type(caught).__name__, caught) if caught else
            'no exception')
        assert 'current transaction is aborted' not in str(caught).lower()
        assert db.execute_sql('SELECT count(*) FROM %s' % quoted).fetchone()[0] == 0
    finally:
        try:
            db.execute_sql('DROP TABLE IF EXISTS %s' % quoted)
        finally:
            db.close()


def sqlserver_bit_case():
    db = connection('sqlserver')
    try:
        db.connect()
        values = [db.execute_sql('SELECT CAST(%s AS sys.bit)', (value,)).fetchone()[0]
                  for value in (0, 1)]
        assert values == [False, True], repr(values)
    finally:
        db.close()


def main():
    cases = []
    for mode in ('oracle', 'sqlserver'):
        cases += [('expression_' + mode, lambda mode=mode: expression_case(mode)),
                  ('unsupported_merge_' + mode,
                   lambda mode=mode: unsupported_merge_option_case(mode)),
                  ('identifiers_' + mode, lambda mode=mode: identifier_case(mode))]
    cases += [('mysql_replace_key', mysql_replace_key_case),
              ('sqlserver_identity_failure', identity_failure_case),
              ('sqlserver_bit', sqlserver_bit_case)]
    for mode in ('mysql', 'oracle', 'sqlserver'):
        cases.append(('ddl_failure_' + mode,
                      lambda mode=mode: ddl_failure_case(mode)))
        cases.append(('ddl_index_failure_' + mode,
                      lambda mode=mode: ddl_index_failure_case(mode)))
        cases.append(('ddl_fk_failure_' + mode,
                      lambda mode=mode: ddl_fk_failure_case(mode)))
    failed = 0
    for name, run in cases:
        try:
            run()
        except Exception as exc:
            failed += 1
            print('%s: FAIL %s: %s' % (
                name, type(exc).__name__, str(exc).splitlines()[0][:180]))
        else:
            print('%s: PASS' % name)
    print('passed=%s failed=%s' % (len(cases) - failed, failed))
    return bool(failed)


if __name__ == '__main__':
    raise SystemExit(main())
