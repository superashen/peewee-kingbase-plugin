"""DataSet integration using Kingbase reflection and Peewee migration dispatch."""

from peewee import Model, Proxy
from playhouse.dataset import DataSet as PeeweeDataSet
from peewee_kingbase.playhouse.dialects import KingbaseMySQLDatabase
from peewee_kingbase.playhouse.dialects import KingbaseOracleDatabase
from peewee_kingbase.playhouse.dialects import KingbaseSQLServerDatabase
from peewee_kingbase.playhouse.kingbase_reflection import KingbaseIntrospector
from peewee_kingbase.playhouse.kingbase_migrate import migrator_for


class KingbaseDataSet(PeeweeDataSet):
    def __init__(self, url=None, include_views=False, *, database=None,
                 **kwargs):
        # Peewee accepts a Database object or URL; retain database= for users
        # of the original plugin entrypoint.
        if database is not None:
            if url is not None:
                raise TypeError('specify either url or database, not both')
            url = database
        if isinstance(url, str):
            from peewee_kingbase.playhouse.kingbase_db_url import connect
            url = connect(url)
        database = url
        if isinstance(database, Proxy):
            if database.obj is None:
                if getattr(database, '_async', False):
                    raise ValueError('DataSet requires a synchronous database')
                database.connect()
            database = database.obj
        if getattr(database, '_async', False) or hasattr(database, 'aconnect'):
            raise ValueError('DataSet requires a synchronous database')
        if not isinstance(database, (KingbaseMySQLDatabase,
                                     KingbaseOracleDatabase,
                                     KingbaseSQLServerDatabase)):
            raise ValueError('KingbaseDataSet requires a Kingbase database')
        self._url = None
        self._database = database
        self._database_path = database.database
        database.connect(reuse_if_open=True)
        self._introspector = KingbaseIntrospector.from_database(database)
        self._include_views = include_views
        self._models = self._introspector.generate_models(
            skip_invalid=True,
            literal_column_names=True,
            include_views=include_views,
            **kwargs)
        self._migrator = migrator_for(database)

        class BaseModel(Model):
            class Meta:
                database = self._database

        self._base_model = BaseModel
        self._export_formats = self.get_export_formats()
        self._import_formats = self.get_import_formats()


DataSet = KingbaseDataSet


__all__ = ['KingbaseDataSet', 'DataSet']
