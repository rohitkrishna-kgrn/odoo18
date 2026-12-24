"""Pure helpers (no env): month / year lists, masking, bank number clean-up.
Do not call _() here - there is no env to pick a language from."""
import calendar
import re

MONTHS = [(str(m), calendar.month_name[m]) for m in range(1, 13)]
YEARS = [(str(y), str(y)) for y in range(2024, 2041)]

GENERIC_IBAN_RE = re.compile(r'^[A-Z]{2}\d{2}[A-Z0-9]{10,30}$')


def month_label(month):
    return calendar.month_name[int(month)] if month else ''


def clean(value):
    return re.sub(r'\s+', '', value or '').upper()


def mask(value, keep=4):
    value = clean(value)
    if not value:
        return ''
    if len(value) <= keep:
        return value
    return 'X' * (len(value) - keep) + value[-keep:]


def esi_term_start(year, month):
    """First month (year, month) of the ESI contribution period a (year, month) falls in:
    April - September or October - March."""
    year, month = int(year), int(month)
    if 4 <= month <= 9:
        return year, 4
    return (year, 10) if month >= 10 else (year - 1, 10)


def esi_term_keys(start_year, start_month):
    """The six period keys 'YYYY-MM' of the contribution period starting (start_year, start_month)."""
    keys, y, m = [], int(start_year), int(start_month)
    for _i in range(6):
        keys.append('%s-%02d' % (y, m))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return keys


def esi_term_label(start_year, start_month):
    if int(start_month) == 4:
        return 'Apr - Sep %s' % start_year
    return 'Oct %s - Mar %s' % (start_year, int(start_year) + 1)
