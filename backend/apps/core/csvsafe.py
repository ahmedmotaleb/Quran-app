"""CSV cells that spreadsheets never evaluate as formulas (OWASP CSV injection)."""

FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def safe_text(v) -> str:
    """A cell that starts with = + - @ (or a tab/CR) is kept as text with a leading apostrophe."""
    v = "" if v is None else str(v)
    return "'" + v if v[:1] in FORMULA_PREFIXES else v


def safe_row(values) -> list[str]:
    return [safe_text(v) for v in values]
