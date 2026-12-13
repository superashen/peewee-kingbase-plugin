"""KingbaseES MySQL-mode database."""

from ._mode import ModeValidationMixin
from ._mysql_impl import KingbaseMySQLDatabase as _KingbaseMySQLDatabase


class KingbaseMySQLDatabase(ModeValidationMixin, _KingbaseMySQLDatabase):
    kes_mode = 'mysql'
