from unittest.mock import patch

from odoo import Command
from odoo.tests import tagged

from odoo.addons.account_payment.tests.common import AccountPaymentCommon

SELLER = 'odoo.addons.xpago.models.payment_transaction.PaymentTransaction._xpago_seller'


@tagged('post_install', '-at_install')
class TestBranchPayment(AccountPaymentCommon):
    """The XPago connection belongs to the main company; a sale of a branch (e.g. Anello) is paid into the branch."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # Odoo 20 skips the payment processing in tests unless told otherwise: these tests are about its outcome.
        cls.enable_process_patcher = cls.enable_post_process_patcher = False
        cls.xpago = cls._prepare_provider('xpago', update_values={'xpago_api_key': 'xpk_test_key'})
        cls.xpago.journal_id = cls.company_data['default_journal_bank']
        # As Odoo's own branch tests: a child company, then the chart of accounts it shares with its parent.
        cls.env.company.write({'child_ids': [Command.create({'name': 'Sucursal Anello'})]})
        cls.cr.precommit.run()
        cls.branch = cls.env.company.child_ids[-1:]
        cls.env.user.company_ids |= cls.branch

    def paid_tx(self, partner, invoice_company=None):
        tx = self._create_transaction('redirect', provider_id=self.xpago.id, partner_id=partner.id,
                                      payment_method_id=self.xpago.payment_method_ids[:1].id,
                                      provider_reference='chk-1', state='draft')
        safe = tx.with_context(payment_safe_write=True)
        safe._process({'id': 'chk-1', 'status': 'paid', 'amount': tx.amount,
                       'currency': tx.currency_id.name, 'reference': tx.reference})
        self.assertEqual(tx.state, 'done')
        # The seller is the company of the order or invoice the transaction pays (see _xpago_seller).
        with patch(SELLER, return_value=invoice_company or tx.company_id):
            safe._post_process()
        return tx

    def test_customer_of_the_branch_only_is_paid_into_the_branch(self):
        """Anello's website makes its customers for Anello only: in the main company the payment could not name them
        and the order would never be confirmed."""
        customer = self.env['res.partner'].create({'name': 'Cliente del sitio', 'company_id': self.branch.id})
        tx = self.paid_tx(customer, self.branch)
        self.assertTrue(tx.payment_id, 'the payment is recorded')
        self.assertEqual(tx.payment_id.company_id, self.branch)
        self.assertEqual(tx.payment_id.journal_id, self.company_data['default_journal_bank'])
        self.assertEqual(tx.payment_id.partner_id, customer)

    def test_sale_of_the_main_company_stays_in_the_main_company(self):
        tx = self.paid_tx(self.partner)
        self.assertTrue(tx.payment_id)
        self.assertEqual(tx.payment_id.company_id, self.env.company)
