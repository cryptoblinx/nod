class CliError(Exception):
    """A user-facing command failure; printed without a traceback, exit code 1."""
