from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    # The default terms were stored in English only; give them every language.
    env = api.Environment(cr, SUPERUSER_ID, {})
    env["res.company"].search([])._xb_fill_default_terms_translations()
