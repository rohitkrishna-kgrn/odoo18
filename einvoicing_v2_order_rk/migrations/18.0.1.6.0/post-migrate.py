# -*- coding: utf-8 -*-
"""1.6.0: invoices and payments are posted to Accounting.

Creates the eInvoicing V2 journal and fills the Accounting settings. Every
existing invoice and payment starts as "Waiting" (the field default), so the
first cron run or Sync Now backfills them.
"""
from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    env["einv.v2.accounting.config"]._setup_defaults()
