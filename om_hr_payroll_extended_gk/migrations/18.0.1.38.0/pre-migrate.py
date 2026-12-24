def migrate(cr, version):
    """ESI 'Always' removed (2026-12-05): ESI never applies above the 21,000 limit after LOP.
    Contracts on it go back to the normal rule before the selection value disappears."""
    cr.execute("UPDATE hr_contract SET esi_applicable = 'auto' WHERE esi_applicable = 'yes'")
