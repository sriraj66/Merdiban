"""Turn user-supplied ids / dates into objects or a default — never a server error."""
import datetime as dt

from django.core.exceptions import ValidationError

MIN_DATE, MAX_DATE = dt.date(2000, 1, 1), dt.date(2099, 12, 31)


def safe_get(model, pk, **filters):
    """The object, or None for a blank / malformed / unknown id."""
    if not pk:
        return None
    try:
        return model.objects.filter(pk=pk, **filters).first()
    except (ValidationError, ValueError, OverflowError):
        return None


def safe_date(value, default):
    """ISO date from a query string; anything odd (garbage, year 0001, 9999) gives the default."""
    try:
        d = dt.date.fromisoformat(value) if value else default
    except (ValueError, TypeError):
        return default
    if d is None:
        return default
    return d if MIN_DATE <= d <= MAX_DATE else default
