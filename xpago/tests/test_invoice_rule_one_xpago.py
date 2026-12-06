from odoo import Command
from odoo.tests import tagged

from odoo.addons.account_payment.tests.common import AccountPaymentCommon


@tagged('post_install', '-at_install')
class TestInvoiceRuleAndOneXpago(AccountPaymentCommon):
    """A subscription renewal goes to the account of invoiced sales; a company with its own XPago sees it alone."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.xpago = cls._prepare_provider('xpago', update_values={'xpago_api_key': 'xpk_test_key'})
        cls.xpago.journal_id = cls.company_data['default_journal_bank']

    def make_invoice(self):
        return self.env['account.move'].create({
            'move_type': 'out_invoice',
            'partner_id': self.partner.id,
            'currency_id': self.env.company.currency_id.id,
            'invoice_line_ids': [Command.create({'name': 'Mensualidad', 'quantity': 1, 'price_unit': 500.0, 'tax_ids': []})],
        })

    def tx_for(self, move):
        return self._create_transaction('redirect', provider_id=self.xpago.id, amount=move.amount_total,
                                        currency_id=move.currency_id.id, invoice_ids=[Command.set(move.ids)],
                                        reference=f'XP-361-{move.id}')

    def test_draft_invoice_of_a_renewal_counts_as_invoiced(self):
        """Odoo charges the saved card of a subscription on the draft invoice and posts it once paid."""
        draft = self.make_invoice()
        self.assertTrue(self.tx_for(draft)._xpago_wants_invoice())
        cancelled = self.make_invoice()
        cancelled.button_cancel()
        self.assertFalse(self.tx_for(cancelled)._xpago_wants_invoice(), 'a cancelled invoice is not invoiced')

    def test_company_with_its_own_xpago_sees_only_it(self):
        main = self.env.company
        main.write({'child_ids': [Command.create({'name': 'Con XPago propio'}), Command.create({'name': 'Sin XPago propio'})]})
        self.env.cr.precommit.run()
        own_branch, plain_branch = main.child_ids[-2:]
        self.env.user.company_ids |= own_branch | plain_branch
        # Odoo 20 copies the providers into every new company; start the branches without any.
        self.env['payment.provider'].sudo().search([('company_id', 'in', (own_branch | plain_branch).ids)]).unlink()
        own = self.xpago.copy({'name': 'XPago de la sucursal', 'company_id': own_branch.id, 'xpago_api_key': 'xpk_test_branch'})
        if 'state' in own._fields:  # Odoo 20 has no state, only active
            own.state = self.xpago.state

        def offered(company):
            provider_model = self.env['payment.provider'].sudo()
            # Odoo 20 renamed the search of the providers a payment may use.
            find = getattr(provider_model, '_find_available_providers', None) or provider_model._get_compatible_providers
            providers = find(company.id, self.partner.id, 500.0)
            return providers.filtered(lambda provider: provider.code == 'xpago')

        self.assertEqual(offered(own_branch), own, 'the branch pays with its own XPago, not also the main one')
        # Odoo offers a branch without its own the XPago of the main company (saas-18.3 offers it none).
        self.assertIn(offered(plain_branch), (self.xpago, self.xpago.browse()))
        self.assertEqual(offered(main), self.xpago)
