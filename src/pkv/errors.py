class PKVError(Exception):
    """A known failure with a message safe for local diagnostics."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


EXIT_CODES = {
    "INVALID_INPUT": 2,
    "BUDGET_EXCEEDED": 2,
    "BUDGET_EXCEEDED": 2,
    "NOT_FOUND": 3,
    "UNSUPPORTED_FORMAT": 3,
    "CONFLICT": 4,
    "FORBIDDEN": 4,
    "STALE_INDEX": 4,
    "BACKEND_UNAVAILABLE": 5,
    "INTERNAL": 5,
}
