from unittest.mock import patch

from odoo.tests import tagged

from odoo.addons.point_of_sale.tests.common import TestPoSCommon

SEND = 'odoo.addons.xpago.models.payment_provider.PaymentProvider._send_api_request'


@tagged('post_install', '-at_install')
class TestPaymentNotices(TestPoSCommon):
    """«Notify every payment»: every sale, hand-registered payment and bank deposit is told once, with how it was
    paid and what it pays; XPago's own charges are told with their sale."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.provider = cls.env['payment.provider'].search([('code', '=', 'xpago')], limit=1)
        cls.provider.write({'xpago_api_key': 'xpk_test_key', 'state': 'test', 'company_id': cls.env.company.id})
        cls.boss = cls.env['res.users'].create({'name': 'Dueña', 'login': 'duena-avisos', 'email': 'duena@example.com',
                                                'group_ids': [(4, cls.env.ref('base.group_user').id)]})
        cls.provider.write({'xpago_notify_user_ids': [(6, 0, cls.boss.ids)], 'xpago_notify_all': True})
        cls.xpago_method = cls.env['pos.payment.method'].create({
            'name': 'Tarjeta XPago',
            'journal_id': cls.company_data['default_journal_bank'].id,
            'payment_method_type': 'terminal',
            'use_payment_terminal': 'xpago',
            'xpago_provider_id': cls.provider.id,
            'xpago_terminal_serial': 'N950-0001',
        })
        cls.config = cls.basic_config
        cls.config.payment_method_ids |= cls.xpago_method
        cls.ring = cls.create_product('Anillo oro 14k', cls.categ_basic, 950.0, tax_ids=[])
        cls.case = cls.create_product('Estuche', cls.categ_basic, 50.0, tax_ids=[])

    def notices(self):
        self.env.cr.flush()  # what a commit does: the notices go out just before it
        return self.env['mail.message'].sudo().search(
            [('notified_partner_ids', 'in', self.boss.partner_id.ids)], order='id')

    def sell(self, payments, lines=None, customer=False):
        if not self.config.current_session_id:
            self.open_new_session()
        data = self.create_ui_order_data(lines or [(self.ring, 1), (self.case, 1)], customer=customer, payments=payments)
        ids = [order['id'] for order in self.env['pos.order'].sync_from_ui([data])['pos.order']]
        return self.env['pos.order'].browse(ids)

    # === Point of sale === #

    def test_cash_sale_is_told_once_with_its_products(self):
        order = self.sell([(self.cash_pm1, 1000)], customer=self.partner_a)
        notices = self.notices()
        self.assertEqual(len(notices), 1)
        self.assertIn('Payment received', notices.subject)
        self.assertEqual((notices.model, notices.res_id), ('pos.order', order.id), 'the notice opens the sale')
        for text in (self.cash_pm1.name, 'Anillo oro 14k', 'Estuche', self.config.name, self.partner_a.name, 'Total'):
            self.assertIn(text, notices.body)
        order.action_pos_order_paid()  # paid again (a retry): still one notice
        self.assertEqual(len(self.notices()), 1)

    def test_sale_paid_with_two_methods_lists_both(self):
        self.sell([(self.cash_pm1, 400), (self.bank_pm1, 600)])
        notices = self.notices()
        self.assertEqual(len(notices), 1)
        self.assertIn(self.cash_pm1.name, notices.body)
        self.assertIn(self.bank_pm1.name, notices.body)

    def test_cash_change_is_not_money_received(self):
        self.sell([(self.cash_pm1, 1200), (self.cash_pm1, -200)])
        notices = self.notices()
        self.assertEqual(len(notices), 1)
        self.assertIn('1,000.00', notices.subject, 'the change given back is not money received')
        self.assertNotIn('1,200.00', notices.subject)
        self.assertIn('handed over', notices.body)
        self.assertIn('1,200.00', notices.body)
        self.assertIn('200.00', notices.body)

    def test_switched_off_tells_only_xpago(self):
        self.provider.xpago_notify_all = False
        self.sell([(self.cash_pm1, 1000)])
        self.assertFalse(self.notices())

    def test_only_the_chosen_register_methods(self):
        self.provider.xpago_notify_pos_method_ids = self.bank_pm1
        self.sell([(self.cash_pm1, 1000)])
        self.assertFalse(self.notices(), 'cash is not among the chosen methods')
        self.sell([(self.bank_pm1, 1000)])
        self.assertEqual(len(self.notices()), 1)

    def test_customer_account_is_not_money_received(self):
        self.sell([(self.pay_later_pm, 1000)], customer=self.partner_a)
        self.assertFalse(self.notices())

    def test_branch_without_its_own_xpago_uses_the_main_company_one(self):
        branch = self.env['res.company'].create({'name': 'Sucursal', 'parent_id': self.env.company.id})
        provider = self.env['payment.provider']._xpago_notice_provider(branch)
        self.assertEqual(provider, self.provider)

    def test_users_get_it_in_their_language(self):
        self.env['res.lang']._activate_lang('es_MX')
        other = self.env['res.users'].create({'name': 'Socio', 'login': 'socio-avisos', 'lang': 'es_MX',
                                              'group_ids': [(4, self.env.ref('base.group_user').id)]})
        self.provider.xpago_notify_user_ids |= other
        self.sell([(self.cash_pm1, 1000)])
        self.env.cr.flush()
        messages = self.env['mail.message'].sudo().search([('notified_partner_ids', 'in', (self.boss | other).partner_id.ids)])
        self.assertEqual(len(messages), 2, 'one message per language')

    # === XPago terminal === #

    def approved(self):
        return {'id': 'pi-1', 'status': 'paid', 'expires_at': '2099-01-01T00:10:00.000Z',
                'terminal_app_url': 'xpago-terminal://charge/pi-1',
                'payment': {'id': 'pay-1', 'operation_code': '123456', 'authorization_code': 'A1B2C3',
                            'charged_amount': 1000, 'installments': 3,
                            'card': {'funding': 'CREDIT', 'brand': 'VISA', 'last4': '4242', 'issuer': 'BBVA',
                                     'entry_mode': 'CHIP'}}}

    def charge(self):
        with patch(SEND, return_value={'id': 'pi-1', 'status': 'pending', 'expires_at': '2099-01-01T00:10:00.000Z',
                                       'terminal_app_url': 'xpago-terminal://charge/pi-1'}):
            view = self.xpago_method.xpago_create_charge({'amount': 1000, 'order_uuid': 'abcdef12-3456'})
        with patch(SEND, return_value=self.approved()):
            self.xpago_method.xpago_charge_status(view['id'])
        return self.env['pos.xpago.charge'].browse(view['id'])

    def test_terminal_charge_is_told_with_its_sale(self):
        charge = self.charge()
        self.assertFalse(self.notices(), 'the charge waits for its sale')
        if not self.config.current_session_id:
            self.open_new_session()
        data = self.create_ui_order_data([(self.ring, 1), (self.case, 1)], payments=[(self.xpago_method, 1000)])
        data['payment_ids'][0][2].update({'transaction_id': 'pay-1', 'card_brand': 'VISA', 'card_no': '4242'})
        self.env['pos.order'].sync_from_ui([data])
        notices = self.notices()
        self.assertEqual(len(notices), 1)
        self.assertIn('VISA •••• 4242', notices.body)
        self.assertIn('Anillo oro 14k', notices.body)
        self.assertTrue(charge.notified)
        self.env['pos.xpago.charge']._xpago_notify_orphans()
        self.assertEqual(len(self.notices()), 1, 'told once')

    def test_terminal_charge_without_a_sale_is_told_alone_later(self):
        charge = self.charge()
        self.env['pos.xpago.charge']._xpago_notify_orphans()
        self.assertFalse(self.notices(), 'still within the wait')
        self.env.cr.execute("UPDATE pos_xpago_charge SET create_date = now() - interval '11 minutes' WHERE id = %s",
                            [charge.id])
        charge.invalidate_recordset(['create_date'])
        self.env['pos.xpago.charge']._xpago_notify_orphans()
        notices = self.notices()
        self.assertEqual(len(notices), 1)
        self.assertIn('VISA •••• 4242', notices.body)

    def test_terminal_charge_told_at_once_when_switched_off(self):
        self.provider.xpago_notify_all = False
        self.charge()
        self.assertEqual(len(self.notices()), 1)

    # === Payments and deposits === #

    def invoice(self, amount=1000.0):
        return self.init_invoice('out_invoice', partner=self.partner_a, amounts=[amount], post=True, taxes=[])

    def test_payment_registered_by_hand_tells_the_invoice(self):
        invoice = self.invoice()
        self.env['account.payment.register'].with_context(active_model='account.move', active_ids=invoice.ids).create({
            'journal_id': self.company_data['default_journal_bank'].id,
        })._create_payments()
        notices = self.notices()
        self.assertEqual(len(notices), 1)
        self.assertIn(invoice.name, notices.body)
        self.assertIn(self.company_data['default_journal_bank'].name, notices.body)
        self.assertEqual((notices.model, notices.res_id), ('account.move', invoice.id))

    def test_payment_only_in_the_chosen_journals(self):
        self.provider.xpago_notify_journal_ids = self.company_data['default_journal_cash']
        invoice = self.invoice()
        self.env['account.payment.register'].with_context(active_model='account.move', active_ids=invoice.ids).create({
            'journal_id': self.company_data['default_journal_bank'].id,
        })._create_payments()
        self.assertFalse(self.notices())

    def test_bank_deposit_matched_to_an_invoice(self):
        invoice = self.invoice(500.0)
        deposit = self.env['account.bank.statement.line'].create({
            'payment_ref': 'SPEI cliente', 'journal_id': self.company_data['default_journal_bank'].id,
            'partner_id': self.partner_a.id, 'amount': 500.0,
        })
        _liquidity, suspense, _other = deposit.with_context(skip_account_move_synchronization=True)._seek_for_lines()
        receivable = invoice.line_ids.filtered(lambda line: line.account_type == 'asset_receivable')
        suspense.account_id = receivable.account_id
        (suspense + receivable).reconcile()
        notices = self.notices()
        self.assertEqual(len(notices), 1)
        self.assertIn('Deposit received', notices.subject)
        self.assertIn('SPEI cliente', notices.body)
        self.assertIn(invoice.name, notices.body)
        self.assertTrue(deposit.xpago_notified)

    def test_sales_closed_in_a_session_are_not_told_twice(self):
        self.sell([(self.cash_pm1, 400), (self.bank_pm1, 600)], customer=self.partner_a)
        self.assertEqual(len(self.notices()), 1)
        self.pos_session.action_pos_session_validate()
        self.assertEqual(len(self.notices()), 1, 'closing the register books its payments without telling them again')
