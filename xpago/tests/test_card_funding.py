from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestCardFunding(TransactionCase):
    """A terminal charge tells whether the card was credit, debit or prepaid."""

    def test_funding_from_the_card_type(self):
        Charge = self.env['pos.xpago.charge']
        cases = {'CREDIT': 'credit', 'DEBIT': 'debit', 'debit': 'debit', 'PREPAID': 'prepaid',
                 'SPEI': False, False: False}
        for card_type, funding in cases.items():
            self.assertEqual(Charge.new({'card_type': card_type}).card_funding, funding, card_type)

    def test_the_charge_list_shows_it_and_can_filter_it(self):
        views = self.env['pos.xpago.charge'].get_views([(False, 'list'), (False, 'search')])['views']
        self.assertIn('card_funding', views['list']['arch'])
        self.assertIn('name="debit"', views['search']['arch'])
        self.assertIn('name="group_funding"', views['search']['arch'])

    def test_the_payments_of_a_sale_show_it(self):
        Payment = self.env['pos.payment']
        for card_type, funding in {'CREDIT': 'credit', 'DEBIT': 'debit', 'CREDIT CARD': 'credit', False: False}.items():
            self.assertEqual(Payment.new({'card_type': card_type}).xpago_card_funding, funding, card_type)
        order_form = self.env['pos.order'].get_views([(False, 'form')])['views']['form']['arch']
        self.assertIn('xpago_card_funding', order_form)
        payments = self.env['pos.payment'].get_views([(False, 'list')])['views']['list']['arch']
        self.assertIn('xpago_card_funding', payments)
