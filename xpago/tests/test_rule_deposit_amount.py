"""How much of a product a rule deposits in its account: the whole price, a percentage, a fixed amount per piece or
the cost of the product; the rest goes on to the next rule with an account and in the end to the default account."""
from odoo.exceptions import ValidationError
from odoo.tests import tagged

from odoo.addons.xpago.tests.test_allocations import SameMonthsMixin, by_id
from odoo.addons.xpago.tests.test_payment_rules import XpagoRulesCommon


@tagged('post_install', '-at_install')
class TestRuleDepositAmount(SameMonthsMixin, XpagoRulesCommon):

    def setUp(self):
        super().setUp()
        self.same_months()
        self.acc_supplier = self.env['payment.xpago.bank.account'].create(
            {'provider_id': self.provider.id, 'xpago_id': 'a-supplier', 'name': 'Proveedor'})
        # The marketplace piece: its supplier gets part, the rest to the default account.
        self.r_market.write({'bank_account_id': self.acc_supplier.id})

    def shares(self, products, qty=1):
        lines = [{'product': p, 'qty': qty, 'unit_price': p.list_price, 'amount': p.list_price * qty} for p in products]
        part, = self.env['payment.xpago.rule']._xpago_plan(self.env.company, 'online', lines,
                                                           sum(line['amount'] for line in lines))
        return part, {(account.name or ''): round(share, 2) for account, share in part['by_account']}

    def test_whole_price_as_before(self):
        part, shares = self.shares([self.used])
        self.assertEqual(shares, {'Proveedor': 25000})
        self.assertEqual(part['account'], self.acc_supplier)

    def test_percentage(self):
        self.r_market.write({'deposit_mode': 'percent', 'deposit_percent': 70})
        part, shares = self.shares([self.used])
        self.assertEqual(shares, {'Proveedor': 17500, '': 7500})
        self.assertFalse(part['account'], 'a part of a price never takes the whole charge')

    def test_fixed_per_piece(self):
        self.r_market.write({'deposit_mode': 'fixed', 'deposit_fixed': 500})
        _part, shares = self.shares([self.used], qty=3)
        self.assertEqual(shares, {'Proveedor': 1500, '': 73500})

    def test_fixed_never_more_than_the_price(self):
        self.r_market.write({'deposit_mode': 'fixed', 'deposit_fixed': 99999})
        _part, shares = self.shares([self.used])
        self.assertEqual(shares, {'Proveedor': 25000})

    def test_cost_with_and_without_taxes(self):
        tax = self.env['account.tax'].create({'name': 'IVA 16 prueba', 'amount': 16, 'type_tax_use': 'sale'})
        self.used.write({'standard_price': 15000, 'taxes_id': [(6, 0, tax.ids)]})
        self.r_market.write({'deposit_mode': 'cost'})
        _part, shares = self.shares([self.used])
        self.assertEqual(shares, {'Proveedor': 15000, '': 10000})
        self.r_market.deposit_cost_taxes = True
        _part, shares = self.shares([self.used])
        self.assertEqual(shares, {'Proveedor': 17400, '': 7600})

    def test_rest_goes_to_the_next_rule(self):
        """The supplier gets 70%, the rest follows the next rule with an account: the main account."""
        self.r_market.write({'deposit_mode': 'percent', 'deposit_percent': 70})
        self.env['payment.xpago.rule'].create({'name': 'Todo lo demás a operación', 'sequence': 50,
                                               'bank_account_id': self.acc_main.id})
        part, shares = self.shares([self.used])
        self.assertEqual(shares, {'Proveedor': 17500, 'Operación': 7500})
        self.assertEqual(part['account'], self.acc_main)

    def test_one_charge_split(self):
        self.provider.xpago_allocate = True
        self.r_market.write({'deposit_mode': 'percent', 'deposit_percent': 70})
        part, _shares = self.shares([self.used, self.ring])
        parts = self.provider._xpago_allocations(part['by_account'], 55000)
        self.assertEqual(by_id(parts), {'a-supplier': (17500, True), 'a-main': (30000, True)},
                         'the 7,500 left is not named: XPago sends it to the default account')

    def test_register_split_charges_the_supplier_apart(self):
        self.r_market.write({'deposit_mode': 'fixed', 'deposit_fixed': 5000})
        lines = [{'product': self.used, 'qty': 1, 'unit_price': 25000, 'amount': 25000}]
        parts = self.env['payment.xpago.rule']._xpago_plan(self.env.company, 'online', lines, 25000, split=True)
        self.assertEqual(sorted((p['account'].name or '', p['amount']) for p in parts),
                         [('', 20000), ('Proveedor', 5000)])

    def test_amount_without_products_ignores_partial_rules(self):
        self.r_market.write({'tag_ids': [(5,)], 'deposit_mode': 'percent', 'deposit_percent': 50, 'msi_mode': 'keep'})
        part, = self.env['payment.xpago.rule']._xpago_plan(self.env.company, 'online', [], 1000)
        self.assertNotEqual(part['account'], self.acc_supplier)

    def test_wrong_amounts_are_refused(self):
        with self.assertRaises(ValidationError):
            self.r_market.write({'deposit_mode': 'percent', 'deposit_percent': 0})
        with self.assertRaises(ValidationError):
            self.r_market.write({'deposit_mode': 'percent', 'deposit_percent': 120})
        with self.assertRaises(ValidationError):
            self.r_market.write({'deposit_mode': 'fixed', 'deposit_fixed': 0})
        with self.assertRaises(ValidationError):
            self.env['payment.xpago.rule'].create({'name': 'Sin cuenta', 'msi_mode': 'none', 'deposit_mode': 'cost'})
