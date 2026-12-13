"""Public schema migration entrypoint."""

from .playhouse.migrate import migrator_for

__all__ = ['migrator_for']
