# core/astro/names.py
"""Object names that end up verbatim in GMAT scripts."""
import re


def check_identifier(name: str) -> None:
    """
    GMAT object names end up verbatim in the exported .script and .py files:
    they must be valid identifiers there (no spaces, dashes...).
    """
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", name or ""):
        raise ValueError(
            f"Invalid name '{name}': use letters, digits and underscores only, "
            f"starting with a letter (e.g. 'Sat_1')."
        )
