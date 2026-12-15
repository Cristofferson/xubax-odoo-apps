from unittest.mock import patch

from odoo.exceptions import ValidationError
from odoo.tests import Form, tagged

from odoo.addons.xpago.tests.test_pos_payment_rules import PosXpagoRulesCommon
from odoo.addons.xpago.tests.test_pos_transfer import ANA, SEND, clabe


@tagged('post_install', '-at_install')
class TestRulePaidWith(PosXpagoRulesCommon):
    """LAMUR 15-dic-2026: a payment rule can be only for cards or only for transfers. The transfers go to the new
    account, the cards keep going to the main one."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        Account = cls.env['payment.xpago.bank.account']
        cls.acc_spei = Account.create({'provider_id': cls.provider.id, 'xpago_id': 'a-spei', 'name': 'Transferencias'})
        cls.spei = cls.env['pos.payment.method'].create({
            'name': 'Transferencia XPago',
            'type': 'bank',
            'journal_id': cls.company_data['default_journal_bank'].id,
            'payment_method_type': 'terminal',
            'use_payment_terminal': 'xpago_spei',
            'xpago_provider_id': cls.provider.id,
        })
        Rule = cls.env['payment.xpago.rule']
        cls.r_spei = Rule.create({'name': 'Transferencias a la cuenta nueva', 'sequence': 1, 'paid_with': 'transfer',
                                  'bank_account_id': cls.acc_spei.id})
        cls.r_card = Rule.create({'name': 'Tarjetas a la principal', 'sequence': 2, 'paid_with': 'card',
                                  'bank_account_id': cls.acc_terminal.id})

    def register_plan(self, method, product):
        session = self.config.current_session_id or self.open_new_session()
        price = product.list_price
        plan = method.xpago_plan({'session_id': session.id, 'total': price, 'amount': price,
                                  'lines': [{'product_id': product.id, 'qty': 1, 'amount': price}]})
        return [part['account_id'] for part in plan['parts']]

    def test_the_plan_by_what_pays(self):
        lines = [{'product': self.cleaner, 'unit_price': 200, 'amount': 200}]
        Rule = self.env['payment.xpago.rule']
        card, = Rule._xpago_plan(self.env.company, 'pos', lines, 200)
        transfer, = Rule._xpago_plan(self.env.company, 'pos', lines, 200, paid_with='transfer')
        online, = Rule._xpago_plan(self.env.company, 'online', lines, 200)
        self.assertEqual(card['account'], self.acc_terminal)
        self.assertEqual(transfer['account'], self.acc_spei)
        self.assertEqual(online['account'], self.acc_terminal, 'online counts as card')
        self.assertEqual(card['terms'], [1], 'the rules for both still decide the months of the card')

    def test_any_rule_still_applies_to_both(self):
        (self.r_spei | self.r_card).active = False
        lines = [{'product': self.cleaner, 'unit_price': 200, 'amount': 200}]
        Rule = self.env['payment.xpago.rule']
        for paid_with in ('card', 'transfer'):
            part, = Rule._xpago_plan(self.env.company, 'pos', lines, 200, paid_with=paid_with)
            self.assertEqual(part['account'], self.acc_main, paid_with)

    def test_the_register_asks_for_its_payment_method(self):
        self.assertEqual(self.register_plan(self.spei, self.ring), [self.acc_spei.id])
        self.assertEqual(self.register_plan(self.method, self.ring), [self.acc_terminal.id])

    def test_the_register_transfer_goes_to_the_transfer_account(self):
        account_id, = self.register_plan(self.spei, self.cleaner)
        created = {'id': 'chk-1', 'checkout_url': 'https://pay.example.com/otp/chk-1', 'bank_transfer': clabe()}
        with patch(SEND, return_value=created) as send:
            self.spei.xpago_transfer_create({'amount': 200.0, 'order_uuid': 'abcdef12-3456', 'customer': ANA,
                                             'rule_account_id': account_id})
        self.assertEqual(send.call_args_list[0].kwargs['json']['deposit_account_id'], 'a-spei')

    def test_the_kiosk_by_what_pays(self):
        self.config.open_ui()
        order = self.env['pos.order'].create({
            'session_id': self.config.current_session_id.id, 'amount_tax': 0, 'amount_total': 200,
            'amount_paid': 0, 'amount_return': 0,
            'lines': [(0, 0, {'product_id': self.cleaner.id, 'qty': 1, 'price_unit': 200,
                              'price_subtotal': 200, 'price_subtotal_incl': 200})],
        })
        self.assertEqual(self.spei._xpago_kiosk_account(order, self.provider), self.acc_spei)
        self.assertEqual(self.method._xpago_kiosk_account(order, self.provider), self.acc_terminal)

    def test_a_transfer_rule_has_no_months(self):
        with self.assertRaises(ValidationError):
            self.r_spei.write({'msi_mode': 'terms', 'terms': '3, 6'})
        with Form(self.env['payment.xpago.rule']) as form:
            form.name = 'Meses'
            form.msi_mode = 'terms'
            form.terms = '3'
            form.paid_with = 'transfer'
            self.assertEqual(form.msi_mode, 'keep')
            form.bank_account_id = self.acc_spei

    def test_try_the_rules(self):
        self.config.open_ui()
        order = self.env['pos.order'].create({
            'session_id': self.config.current_session_id.id, 'amount_tax': 0, 'amount_total': 200,
            'amount_paid': 0, 'amount_return': 0,
            'lines': [(0, 0, {'product_id': self.cleaner.id, 'qty': 1, 'price_unit': 200,
                              'price_subtotal': 200, 'price_subtotal_incl': 200})],
        })
        wizard = self.env['pos.xpago.rule.test'].create({'pos_order_id': order.id, 'paid_with': 'transfer'})
        self.assertIn('Transferencias', wizard.result)
        wizard.paid_with = 'card'
        self.assertIn('Terminal', wizard.result)
