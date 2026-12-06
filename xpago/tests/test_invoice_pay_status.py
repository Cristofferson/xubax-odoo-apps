from unittest.mock import patch

from odoo import Command
from odoo.tests import tagged

from odoo.addons.account_payment.tests.common import AccountPaymentCommon


@tagged('post_install', '-at_install')
class TestInvoicePayStatus(AccountPaymentCommon):
    """What the invoice PDF says about paying online follows the state of its payment."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.xpago = cls._prepare_provider('xpago', update_values={'xpago_api_key': 'xpk_test_key'})
        cls.xpago.journal_id = cls.company_data['default_journal_bank']
        cls.switch(True)

    @classmethod
    def switch(cls, on):
        # Odoo 19 and later keep the switch in Odoo's own field; 17 and 18 in XPago's.
        field = 'link_qr_code' if 'link_qr_code' in cls.env.company._fields else 'xpago_invoice_pay_qr'
        cls.env.company[field] = on

    def make_invoice(self, amount=250.0):
        move = self.env['account.move'].create({
            'move_type': 'out_invoice',
            'partner_id': self.partner.id,
            'currency_id': self.env.company.currency_id.id,
            'invoice_line_ids': [(0, 0, {'name': 'Servicio', 'quantity': 1, 'price_unit': amount, 'tax_ids': []})],
        })
        move.action_post()
        return move

    def pay(self, move, amount):
        self.env['account.payment.register'].with_context(active_model='account.move', active_ids=move.ids).create({
            'amount': amount, 'journal_id': self.company_data['default_journal_bank'].id,
        })._create_payments()

    def test_due(self):
        status = self.make_invoice()._xpago_pay_status()
        self.assertEqual(status['state'], 'due')
        self.xpago.xpago_offer_bank_transfer = True
        self.assertTrue(self.make_invoice()._xpago_pay_status()['transfer'], '250 reaches the SPEI minimum')
        self.assertFalse(self.make_invoice(150.0)._xpago_pay_status()['transfer'], 'below the minimum, card only')

    def test_partial(self):
        move = self.make_invoice(1000.0)
        self.pay(move, 400.0)
        status = move._xpago_pay_status()
        self.assertEqual(status['state'], 'partial')
        self.assertAlmostEqual(status['paid_amount'], 400.0)
        self.assertAlmostEqual(status['residual'], 600.0)

    def test_paid(self):
        move = self.make_invoice()
        self.pay(move, 250.0)
        status = move._xpago_pay_status()
        self.assertEqual(status['state'], 'paid')
        self.assertTrue(status['date'], 'the date it was paid')
        self.assertFalse(status['card'])

    def test_pending_transfer(self):
        move = self.make_invoice()
        self._create_transaction(flow='redirect', state='pending', invoice_ids=[Command.set(move.ids)])
        self.assertEqual(move._xpago_pay_status()['state'], 'pending')

    def test_automatic_charge(self):
        move = self.make_invoice()
        cls = type(self.env['account.move'])
        with patch.object(cls, '_xpago_subscription_card', lambda self: '•••• 4242'):
            status = move._xpago_pay_status()
            self.assertEqual((status['state'], status['card']), ('auto', '•••• 4242'))
            self._create_transaction(flow='direct', state='error', invoice_ids=[Command.set(move.ids)])
            move.invalidate_recordset()
            self.assertEqual(move._xpago_pay_status()['state'], 'auto_failed')
            self.pay(move, 250.0)
            status = move._xpago_pay_status()
            self.assertEqual((status['state'], status['card']), ('paid', '•••• 4242'))

    def test_nothing_when_off_draft_vendor_bill_or_without_xpago(self):
        move = self.make_invoice()
        self.switch(False)
        self.assertEqual(move._xpago_pay_status(), {})
        self.switch(True)
        draft = self.env['account.move'].create({
            'move_type': 'out_invoice', 'partner_id': self.partner.id,
            'invoice_line_ids': [(0, 0, {'name': 'X', 'quantity': 1, 'price_unit': 10, 'tax_ids': []})]})
        self.assertEqual(draft._xpago_pay_status(), {})
        bill = self.env['account.move'].create({
            'move_type': 'in_invoice', 'partner_id': self.partner.id, 'invoice_date': '2026-12-01',
            'invoice_line_ids': [(0, 0, {'name': 'X', 'quantity': 1, 'price_unit': 10, 'tax_ids': []})]})
        bill.action_post()
        self.assertEqual(bill._xpago_pay_status(), {}, 'a vendor bill is not paid by our customer')
        if 'state' in self.xpago._fields:
            self.xpago.state = 'disabled'
        else:  # Odoo 20
            self.xpago.active = False
        self.assertEqual(move._xpago_pay_status(), {})
