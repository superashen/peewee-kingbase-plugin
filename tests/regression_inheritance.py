"""Live three-mode regression for shared schema and conflict handling.

Run with the same environment as smoke_clean_peewee.py.  Each case creates
randomly named tables and removes them after the assertions.
"""

import os
from pathlib import Path
from uuid import uuid4

import peewee
from peewee import CharField, ForeignKeyField, IntegerField, Model

from peewee_kingbase import create_database
from peewee_kingbase.playhouse.kingbase_migrate import migrator_for
from peewee_kingbase.playhouse.kingbase_reflection import introspect

from smoke_clean_peewee import settings


def run_mode(mode):
    database, options = settings(mode)
    db = create_database(database, mode=mode, **options)
    suffix = uuid4().hex[:10]

    class Base(Model):
        class Meta:
            database = db

    class Parent(Base):
        id = IntegerField(primary_key=True)
        code = CharField(unique=True)

        class Meta:
            table_name = 'kb_inh_p_' + suffix

    class Child(Base):
        id = IntegerField(primary_key=True)
        parent = ForeignKeyField(Parent, field=Parent.code)
        note = CharField()

        class Meta:
            table_name = 'kb_inh_c_' + suffix

    try:
        db.connect()
        db.create_tables([Parent, Child], safe=True)
        db.create_tables([Parent, Child], safe=True)
        unique_indexes = [index for index in db.get_indexes(
            Parent._meta.table_name) if index.unique and
            index.columns == ['code']]
        assert len(unique_indexes) == 1, (mode, unique_indexes)
        foreign_keys = db.get_foreign_keys(Child._meta.table_name)
        assert len(foreign_keys) == 1, (mode, foreign_keys)

        Parent.create(id=1, code='before')
        if mode == 'mysql':
            Parent.replace(id=1, code='after').execute()
        else:
            (Parent.insert(id=1, code='after')
             .on_conflict(conflict_target=[Parent.id], preserve=[Parent.code])
             .execute())
        assert Parent.get_by_id(1).code == 'after'
        if mode in ('oracle', 'sqlserver'):
            (Parent.insert_many([{'id': 1, 'code': 'after'},
                                 {'id': 2, 'code': 'second'}])
             .on_conflict(conflict_target=[Parent.id], preserve=[Parent.code])
             .execute())
            assert Parent.select().count() == 2
        Child.create(id=1, parent='after', note='linked')
        assert (Child.select(Child, Parent).join(Parent)
                .where(Parent.code == 'after').get().note == 'linked')

        reflected = introspect(db)
        assert Parent._meta.table_name in reflected.model_names
        assert Child._meta.table_name in reflected.model_names
        assert migrator_for(db).database is db
    finally:
        if not db.is_closed():
            db.drop_tables([Child, Parent], safe=True)
            db.close()
    print(mode, 'unique/FK, safe repeat, conflict handling, reflection: PASS')


if __name__ == '__main__':
    expected = os.environ.get('PEEWEE_CLEAN_SOURCE')
    if expected and Path(peewee.__file__).resolve() != (Path(expected) /
                                                        'peewee.py').resolve():
        raise RuntimeError('Peewee was not loaded from the pristine source')
    for mode_name in ('mysql', 'oracle', 'sqlserver'):
        run_mode(mode_name)
