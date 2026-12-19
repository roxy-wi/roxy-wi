"""Stable connection profile codes, independent of the human-readable API fallback."""
from app.modules.roxywi.exception import RoxywiConflictError, RoxywiValidationError


class ProfileValidationError(RoxywiValidationError):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


class ProfileConflictError(RoxywiConflictError):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)
