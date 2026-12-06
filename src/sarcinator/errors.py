"""Core exceptions for Sarcinator."""


class SarcinatorError(Exception):
    """Base exception for all Sarcinator errors."""


class ProjectNotFoundError(SarcinatorError):
    """Raised when a Sarcinator project directory cannot be located."""


class ProjectAlreadyExistsError(SarcinatorError):
    """Raised when initializing a project where one already exists."""


class ValidationError(SarcinatorError):
    """Raised when input payloads, schemas, or parameters are invalid."""


class ConflictError(SarcinatorError):
    """Raised on duplicate IDs or conflicting state updates."""


class NotFoundError(SarcinatorError):
    """Raised when a requested scope, unit, flag, or record does not exist."""


class PermissionDeniedError(SarcinatorError):
    """Raised when a role lacks capability for an operation."""
