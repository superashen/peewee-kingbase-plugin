"""Three-mode acceptance for plain Peewee models and plugin tool entry points.

Run against disposable test databases with the normal KINGBASE_* environment.
"""

import os
from uuid import uuid4

from peewee import AutoField, CharField, ForeignKeyField, IntegrityError, Model
from playhouse.migrate import migrate

from peewee_kingbase import KingbaseDatabase, create_database
from peewee_kingbase.playhouse.kingbase_migrate import KingbaseMigrator
from peewee_kingbase.playhouse.kingbase_reflection import Introspector
from smoke_auto_mode import settings


def exercise(mode, deferred):
    database, options = settings(mode)
    db = (KingbaseDatabase(database, **options) if deferred else
          create_database(database, mode=mode, **options))
    suffix = uuid4().hex[:8]
    parent_table = 'kbarch_p_' + suffix
    child_table = 'kbarch_c_' + suffix

    class Parent(Model):
        id = AutoField()
        code = CharField(max_length=24, unique=True)

        class Meta:
            database = db
            table_name = parent_table

    class Child(Model):
        id = AutoField()
        parent = ForeignKeyField(Parent, field=Parent.code,
                                 backref='children')
        label = CharField(max_length=24, unique=True)

        class Meta:
            database = db
            table_name = child_table

    if not deferred:
        db.bind([Parent, Child])
    db.connect()
    try:
        schema_type = (type(Parent._schema).__name__,
                       type(Child._schema).__name__)
        assert all('Kingbase' in name for name in schema_type), schema_type
        # Standard Peewee Model.create_table(): implicit proxy needs no bind;
        # the concrete database explicitly binds ordinary Peewee models.
        Parent.create_table(safe=False)
        Child.create_table(safe=False)
        parent = Parent.create(code='A')
        Child.create(parent=parent, label='first')
        assert Child.get().parent.code == 'A'
        assert len(db.get_foreign_keys(child_table)) == 1
        try:
            with db.atomic():
                Child.create(parent=parent, label='first')
        except IntegrityError:
            pass
        else:
            raise AssertionError('unique constraint did not reject duplicate')
        migrator = KingbaseMigrator(db)
        from peewee import TextField
        migrate(migrator.add_column(child_table, 'memo', TextField(null=True)))
        assert any(c.name.lower() == 'memo' for c in
                   db.get_columns(child_table))
        catalog = Introspector.from_database(db).introspect()
        assert child_table.lower() in (name.lower() for name in
                                       catalog.model_names)
        return {'schema': schema_type, 'fk': 'present',
                'unique': 'enforced', 'migration': 'pass',
                'reflection': 'pass'}
    finally:
        try:
            Child.drop_table(safe=True)
            Parent.drop_table(safe=True)
        finally:
            db.close()


if __name__ == '__main__':
    for _mode in os.environ.get('ARCH_MODES', 'mysql,oracle,sqlserver').split(','):
        for _deferred in (True, False):
            print(_mode, 'deferred' if _deferred else 'concrete',
                  exercise(_mode, _deferred), flush=True)
