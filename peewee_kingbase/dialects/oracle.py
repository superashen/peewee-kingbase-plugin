"""KingbaseES Oracle-mode database."""

from ._mode import ModeValidationMixin
from ._oracle_impl import KingbaseOracleDatabase as _KingbaseOracleDatabase


class KingbaseOracleDatabase(ModeValidationMixin, _KingbaseOracleDatabase):
    kes_mode = 'oracle'
