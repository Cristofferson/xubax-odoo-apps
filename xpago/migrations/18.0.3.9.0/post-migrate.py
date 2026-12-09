from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    """XPago now charges sales priced in US dollars (in pesos, at Odoo's rate): the providers offer it for them."""
    env = api.Environment(cr, SUPERUSER_ID, {})
    usd = env.ref('base.USD', raise_if_not_found=False)
    if not usd:
        return
    for provider in env['payment.provider'].with_context(active_test=False).search([('code', '=', 'xpago')]):
        if provider.available_currency_ids and usd not in provider.available_currency_ids:
            provider.available_currency_ids = [(4, usd.id)]
