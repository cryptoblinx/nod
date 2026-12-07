"""Helpers shared by the models' CHECK constraints."""


def one_of(column: str, values: tuple[str, ...], *, nullable: bool = False) -> str:
    """SQL for `column IN (...)`, optionally letting NULL through."""
    listed = ", ".join(f"'{value}'" for value in values)
    rule = f"{column} IN ({listed})"
    return f"{column} IS NULL OR {rule}" if nullable else rule
