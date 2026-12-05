from odoo.tests import TransactionCase, tagged

from .test_pos_payment_rules import PosXpagoRulesCommon


@tagged('post_install', '-at_install')
class TestDisplayTerms(PosXpagoRulesCommon):
    """«Show months without interest on the customer display»: the months the sale may be paid in, as the rules
    decide them at the terminal."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.config.payment_method_ids |= cls.method
        cls.free = cls.env['product.product'].create({'name': 'Reloj', 'list_price': 2000, 'available_in_pos': True,
                                                       'taxes_id': [(6, 0, [])]})

    def setUp(self):
        super().setUp()
        self.open_new_session()
        self.config.write({'xpago_display_terms': True, 'xpago_terms_offered': '3, 6, 9, 12'})

    def months(self, *products):
        lines = [{'product_id': p.id, 'qty': 1, 'amount': p.list_price} for p in products]
        return self.config.xpago_display_terms_for({'lines': lines, 'total': sum(p.list_price for p in products)})

    def test_off_shows_nothing(self):
        self.config.xpago_display_terms = False
        self.assertEqual(self.months(self.ring), [])

    def test_months_of_the_rules(self):
        self.assertEqual(self.months(self.ring), [3, 6, 12])
        self.assertEqual(self.months(self.used), [3, 6])

    def test_single_payment_rule_shows_nothing(self):
        self.assertEqual(self.months(self.cleaner), [])

    def test_no_rule_uses_the_months_of_the_account(self):
        self.assertEqual(self.months(self.free), [3, 6, 9, 12])
        self.config.xpago_terms_offered = '6, 12'
        self.assertEqual(self.months(self.free), [6, 12])

    def test_mixed_sale_only_months_every_part_allows(self):
        self.config.xpago_split = True
        self.assertEqual(self.months(self.ring, self.used), [3, 6])

    def test_empty_or_closed(self):
        self.assertEqual(self.config.xpago_display_terms_for({'lines': [], 'total': 0}), [])
        self.config.current_session_id.state = 'closed'
        self.assertEqual(self.months(self.ring), [])


@tagged('post_install', '-at_install')
class TestDisplayTermsAssets(TransactionCase):

    def test_the_customer_display_gets_the_months(self):
        bundle = self.env['ir.qweb']._get_asset_bundle('point_of_sale.customer_display_assets', css=False, js=True)
        files = [file['url'].lstrip('/') for file in bundle.files]
        self.assertIn('xpago/static/src/customer_display/customer_display_terms.xml', files)
        self.assertIn('o_xpago_display_terms', bundle.js().raw.decode())

    def test_the_register_sends_them(self):
        bundle = self.env['ir.qweb']._get_asset_bundle('point_of_sale._assets_pos', css=False, js=True)
        files = [file['url'].lstrip('/') for file in bundle.files]
        self.assertIn('xpago/static/src/pos/app/customer_display_terms.js', files)
        self.assertNotIn('xpago/static/src/customer_display/customer_display_terms.xml', files)
