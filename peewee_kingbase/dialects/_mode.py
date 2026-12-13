"""Per-physical-connection mode validation without changing Peewee core."""


VALID_MODES = ('mysql', 'oracle', 'sqlserver')


class ModeMismatchError(ValueError):
    """The selected dialect does not match the connected Kingbase instance."""


def normalize_mode(mode):
    if not isinstance(mode, str) or mode.lower() not in VALID_MODES:
        raise ValueError('mode must be mysql, oracle or sqlserver')
    return mode.lower()


class ModeValidationMixin:
    """Validate each physical session before its dialect-specific setup."""

    kes_mode = None

    def _initialize_connection(self, conn):
        cursor = None
        try:
            cursor = conn.cursor()
            cursor.execute('SHOW database_mode')
            row = cursor.fetchone()
            actual = str(row[0]).lower().strip() if row else None
            if actual != self.kes_mode:
                raise ModeMismatchError(
                    'selected mode %r does not match instance mode %r' %
                    (self.kes_mode, actual))
            cursor.close()
            cursor = None
            super()._initialize_connection(conn)
        except BaseException:
            if cursor is not None:
                cursor.close()
            conn.close()
            self._state.reset()
            raise
