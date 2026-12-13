"""KingbaseES SQL Server-mode database."""

from ._mode import ModeValidationMixin
from ._sqlserver_impl import KingbaseSQLServerDatabase as _KingbaseSQLServerDatabase


class KingbaseSQLServerDatabase(ModeValidationMixin, _KingbaseSQLServerDatabase):
    kes_mode = 'sqlserver'
