def migrate(cr, version):
    """ESI term continuation (2026-12-05): payroll lines calculated before it get 'ESI Covered This
    Month' from the ESI actually deducted, so the next months of the same term continue it."""
    cr.execute("""UPDATE payroll_country_line SET esi_covered = TRUE
                  WHERE COALESCE(esi, 0) > 0 OR COALESCE(calc_esi, 0) > 0""")
