"""Who pays the months: interest-free as always, or the customer (with interest, or past the business's limit). What
the customer pays on top becomes a line «Charge for paying in months» (its tax included in the price) on the register,
the kiosk and the online order, so the sale, the invoice and the card payment match."""
from unittest import SkipTest
from unittest.mock import patch

from odoo.exceptions import ValidationError

from odoo.tests import tagged

from odoo.addons.account_payment.tests.common import AccountPaymentCommon
from odoo.addons.xpago.tests import test_pos_payment_rules
from odoo.addons.xpago.tests.test_pos_xpago import SEND, PosXpagoBase

PRICING = {'mode': 'with_interest', 'cash_amount': 10000.0, 'surcharge_amount': 1849.76, 'installments': 12,
           'monthly_amount': 987.48}


def paid_with_interest(amount=10000.0, surcharge=1849.76, terms=12, **payment):
    return {'id': 'pi-1', 'status': 'paid', 'expires_at': '2099-01-01T00:10:00.000Z', 'payment': {
        'id': 'pay-1', 'operation_code': '1', 'authorization_code': 'A1', 'installments': terms,
        'amount': amount + surcharge, 'charged_amount': amount + surcharge,
        'pricing': {**PRICING, 'cash_amount': amount, 'surcharge_amount': surcharge, 'installments': terms},
        'card': {'brand': 'VISA', 'last4': '4242', 'funding': 'CREDIT'}, **payment}}


@tagged('post_install', '-at_install')
class TestInstallmentPricingSetup(PosXpagoBase):

    def surcharge_taxes(self, company):
        product = self.env.ref('xpago.product_installment_surcharge')
        return product.taxes_id.filtered(lambda t: t.company_id == company)

    def test_interest_free_is_the_default_and_sends_nothing(self):
        self.assertEqual(self.provider.xpago_installment_pricing, 'interest_free')
        _view, send = self.create_charge()
        self.assertNotIn('installment_pricing', send.call_args.kwargs['json'])

    def test_choosing_with_interest_gives_the_product_a_tax_including_the_price(self):
        company = self.env.company
        default = company.account_sale_tax_id
        if not default or default.amount_type != 'percent':
            self.skipTest("the company has no sales tax")
        self.assertFalse(self.surcharge_taxes(company))
        self.provider.xpago_installment_pricing = 'with_interest'
        taxes = self.surcharge_taxes(company)
        self.assertEqual(len(taxes), 1)
        self.assertTrue(taxes.price_include)
        self.assertEqual(taxes.amount, default.amount)
        # Asked again (another register), the same tax stays: nothing is created twice.
        count = self.env['account.tax'].search_count([('company_id', '=', company.id)])
        self.provider._xpago_setup_installment_taxes(company)
        self.assertEqual(self.env['account.tax'].search_count([('company_id', '=', company.id)]), count)

    def test_the_product_is_loaded_on_every_register(self):
        product = self.env.ref('xpago.product_installment_surcharge')
        self.assertIn(product, self.env['pos.config']._get_special_products())

    def test_dollar_sales_are_never_priced(self):
        self.provider.xpago_installment_pricing = 'with_interest'
        usd = self.env.ref('base.USD')
        self.assertEqual(self.provider._xpago_pricing_fields('with_interest', usd), {})
        self.assertEqual(self.provider._xpago_pricing_fields('interest_free', self.env.ref('base.MXN')), {})


@tagged('post_install', '-at_install')
class TestInstallmentPricingRegister(PosXpagoBase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.company.currency_id = cls.env.ref('base.MXN')

    def charge(self, **config):
        session = self.config.current_session_id if getattr(self, 'config', None) else None
        if session:
            self.config.write(config)
        else:
            session = self._session_with(**config)
        with patch(SEND, return_value={'id': 'pi-1', 'status': 'pending'}) as send:
            view = self.method.xpago_create_charge({'amount': 10000.0, 'order_uuid': 'abcdef12-3456',
                                                    'session_id': session.id, 'terms': [1, 3, 12]})
        return view, send.call_args.kwargs['json']

    def test_register_follows_the_account(self):
        self.provider.xpago_installment_pricing = 'with_interest'
        _view, body = self.charge()
        self.assertEqual(body['installment_pricing'], 'with_interest')
        self.assertEqual(body['amount'], 10000.0, 'the amount stays the cash price')

    def test_register_chooses_its_own(self):
        _view, body = self.charge(xpago_installment_pricing='interest_free_up_to_limit')
        self.assertEqual(body['installment_pricing'], 'interest_free_up_to_limit')
        self.provider.xpago_installment_pricing = 'with_interest'
        _view, body = self.charge(xpago_installment_pricing='interest_free')
        self.assertNotIn('installment_pricing', body)

    def test_single_payment_only_is_never_priced(self):
        session = self._session_with(xpago_installment_pricing='with_interest')
        with patch(SEND, return_value={'id': 'pi-1', 'status': 'pending'}) as send:
            self.method.xpago_create_charge({'amount': 500.0, 'order_uuid': 'abcdef12-3456',
                                             'session_id': session.id, 'terms': [1]})
        self.assertNotIn('installment_pricing', send.call_args.kwargs['json'])

    def test_what_the_months_added_comes_back_for_the_sale(self):
        view, _body = self.charge(xpago_installment_pricing='with_interest')
        with patch(SEND, return_value=paid_with_interest()):
            view = self.method.xpago_charge_status(view['id'])
        product = self.env.ref('xpago.product_installment_surcharge')
        self.assertEqual(view['surcharge'], {'amount': 1849.76, 'product_id': product.id, 'terms': 12})
        self.assertEqual(view['charged_amount'], 11849.76)
        self.assertTrue(view['payment']['xpago_with_interest'])
        charge = self.env['pos.xpago.charge'].browse(view['id'])
        self.assertEqual(charge._xpago_terms_text(), '12 months with interest')

    def test_interest_free_payment_has_no_surcharge(self):
        view, _body = self.charge()
        with patch(SEND, return_value=paid_with_interest(surcharge=0.0)):
            view = self.method.xpago_charge_status(view['id'])
        self.assertEqual(view['surcharge'], {})
        self.assertFalse(view['payment']['xpago_with_interest'])

    def test_retry_finds_the_approved_charge_by_its_cash_price(self):
        """The register gave up and the cashier presses Send again: the card paid the plan's total, the line still
        holds the cash price, and the approved charge pays the sale instead of a second one."""
        view, _body = self.charge(xpago_installment_pricing='with_interest')
        with patch(SEND, return_value=paid_with_interest()):
            self.method.xpago_charge_status(view['id'])
        with patch(SEND, return_value=paid_with_interest()) as send:
            again = self.method.xpago_create_charge({'amount': 10000.0, 'order_uuid': 'abcdef12-3456',
                                                     'session_id': self.config.current_session_id.id})
        self.assertEqual(again['id'], view['id'])
        self.assertFalse([c for c in send.call_args_list if c.args[:2] == ('POST', '/v1/terminal-charges')])

    def test_quote_for_the_cashier(self):
        session = self._session_with(xpago_installment_pricing='with_interest')
        answer = {'data': [{'installments': 1, 'amount': 10000, 'monthly_amount': 10000, 'surcharge_amount': 0},
                           {'installments': 12, 'mode': 'with_interest', 'amount': 11849.76,
                            'monthly_amount': 987.48, 'surcharge_amount': 1849.76}]}
        with patch(SEND, return_value=answer) as send:
            quote = self.method.xpago_installment_quote({'amount': 10000.0, 'terms': [1, 12],
                                                         'session_id': session.id})
        self.assertEqual(send.call_args.args, ('GET', '/v1/installment-quote'))
        self.assertEqual(send.call_args.kwargs['params'],
                         {'amount': 10000.0, 'channel': 'terminal', 'installment_pricing': 'with_interest',
                          'installments': [12]})
        self.assertTrue(quote['priced'])
        self.assertEqual(quote['plans']['12']['monthly_amount'], 987.48)

    # «I choose per plan»: 3 months without interest, the other months with interest.
    def per_term(self, terms):
        session = self._session_with(xpago_cashier_terms=True, xpago_installment_pricing='per_term',
                                     xpago_terms_interest_free='3')
        with patch(SEND, return_value={'id': 'pi-1', 'status': 'pending'}) as send:
            self.method.xpago_create_charge({'amount': 10000.0, 'order_uuid': 'abcdef12-3456',
                                             'session_id': session.id, 'terms': terms})
        return send.call_args.kwargs['json']

    def test_per_term_plan_without_interest(self):
        body = self.per_term([3])
        self.assertEqual(body['installments'], [3])
        self.assertNotIn('installment_pricing', body)

    def test_per_term_plan_with_interest(self):
        body = self.per_term([12])
        self.assertEqual(body['installments'], [12])
        self.assertEqual(body['installment_pricing'], 'with_interest')

    def test_per_term_single_payment(self):
        self.assertNotIn('installment_pricing', self.per_term([1]))

    def test_per_term_several_plans_offer_only_the_months_without_interest(self):
        """The terminal charges every plan it shows one way: with several plans only the months the business pays
        reach it, so no plan the customer should pay goes without interest."""
        body = self.per_term([1, 3, 6, 12])
        self.assertEqual(body['installments'], [1, 3])
        self.assertNotIn('installment_pricing', body)

    def test_per_term_quote_prices_only_the_months_with_interest(self):
        session = self._session_with(xpago_cashier_terms=True, xpago_installment_pricing='per_term',
                                     xpago_terms_interest_free='3')
        answer = {'data': [{'installments': 12, 'mode': 'with_interest', 'amount': 11849.76,
                            'monthly_amount': 987.48, 'surcharge_amount': 1849.76}]}
        with patch(SEND, return_value=answer) as send:
            quote = self.method.xpago_installment_quote({'amount': 10000.0, 'terms': [1, 3, 12],
                                                         'session_id': session.id})
        self.assertEqual(send.call_count, 1)
        self.assertEqual(send.call_args.kwargs['params']['installments'], [12])
        self.assertEqual(send.call_args.kwargs['params']['installment_pricing'], 'with_interest')
        self.assertTrue(quote['priced'])
        self.assertEqual(quote['plans']['3'], {'amount': 10000.0, 'monthly_amount': 3333.33, 'surcharge_amount': 0.0})
        self.assertEqual(quote['plans']['12']['surcharge_amount'], 1849.76)

    def test_per_term_needs_the_cashier_to_choose(self):
        with self.assertRaises(ValidationError):
            self.basic_config.write({'xpago_cashier_terms': False, 'xpago_installment_pricing': 'per_term'})

    def test_no_quote_when_the_business_pays(self):
        session = self._session_with()
        with patch(SEND) as send:
            quote = self.method.xpago_installment_quote({'amount': 10000.0, 'session_id': session.id})
        self.assertEqual(quote, {'priced': False, 'plans': {}})
        send.assert_not_called()

    def test_loose_payment_with_interest_matches_its_charge(self):
        charge = self.env['pos.xpago.charge']
        payment = paid_with_interest()['payment']
        self.assertTrue(charge._xpago_payment_matches(payment, 10000.0, 0.0, self.env.ref('base.MXN')))


@tagged('post_install', '-at_install')
class TestInstallmentPricingKiosk(test_pos_payment_rules.PosXpagoRulesCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.company.currency_id = cls.env.ref('base.MXN')  # the months are priced in pesos only

    def test_kiosk_order_gets_the_line_and_is_paid_in_full(self):
        self.provider.xpago_installment_pricing = 'with_interest'
        self.config.payment_method_ids = [(4, self.method.id)]
        self.config.open_ui()
        product = self.ring  # $30,000 of jewelry: 3, 6 or 12 months
        order = self.env['pos.order'].create({
            'session_id': self.config.current_session_id.id, 'amount_tax': 0, 'amount_total': product.list_price,
            'amount_paid': 0, 'amount_return': 0,
            'lines': [(0, 0, {'product_id': product.id, 'qty': 1, 'price_unit': product.list_price,
                              'price_subtotal': product.list_price, 'price_subtotal_incl': product.list_price})],
        })
        with patch(test_pos_payment_rules.SEND, return_value=self.intent()) as send:
            result = self.method._payment_request_from_kiosk(order)
        body = send.call_args.kwargs['json']
        self.assertEqual(body.get('installment_pricing'), 'with_interest')
        charge = self.env['pos.xpago.charge'].browse(result['xpago_charge_id'])
        with patch(test_pos_payment_rules.SEND, return_value=paid_with_interest(amount=30000.0, surcharge=1234.56, terms=3)), \
                patch.object(type(order), '_send_payment_result'):
            charge.sudo()._xpago_refresh()
        surcharge = order.lines.filtered(lambda l: l.product_id == self.env.ref('xpago.product_installment_surcharge'))
        self.assertEqual(len(surcharge), 1)
        self.assertAlmostEqual(surcharge.price_subtotal_incl, 1234.56)
        self.assertAlmostEqual(order.amount_total, 31234.56)
        self.assertAlmostEqual(order.amount_paid, 31234.56)
        self.assertEqual(order.state, 'paid')


@tagged('post_install', '-at_install')
class TestInstallmentPricingOnline(AccountPaymentCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # The tests apply XPago's answers for real; the post-processing (accounting) stays skipped.
        cls.enable_process_patcher = False
        if 'sale.order' not in cls.env:
            raise SkipTest("the Sales app is not installed")
        cls.mxn = cls.env.ref('base.MXN')
        cls.mxn.active = True
        cls.xpago = cls._prepare_provider('xpago', update_values={
            'xpago_api_key': 'xpk_test_key', 'xpago_installment_pricing': 'with_interest'})
        cls.xpago.journal_id = cls.company_data['default_journal_bank']
        cls.product = cls.env['product.product'].sudo().create({'name': 'Sofá', 'type': 'consu', 'list_price': 10000,
                                                         'taxes_id': [(6, 0, [])]})
        cls.order = cls.env['sale.order'].sudo().create({
            'partner_id': cls.partner.id, 'currency_id': cls.mxn.id,
            'pricelist_id': cls.env['product.pricelist'].sudo().create({'name': 'MXN', 'currency_id': cls.mxn.id}).id,
            'order_line': [(0, 0, {'product_id': cls.product.id, 'product_uom_qty': 1, 'price_unit': 10000,
                                   'tax_ids': []})],
        })

    def transaction(self):
        return self.env['payment.transaction'].sudo().create({
            'provider_id': self.xpago.id, 'payment_method_id': self.xpago.payment_method_ids.filtered(lambda m: m.code == 'card')[:1].id,
            'amount': 10000.0, 'currency_id': self.mxn.id, 'partner_id': self.partner.id,
            'reference': 'S-MESES-1', 'operation': 'online_redirect',
            'sale_order_ids': [(6, 0, self.order.ids)],
        })

    def test_checkout_of_an_order_asks_the_customer_to_pay_the_months(self):
        tx = self.transaction()
        payload = tx._xpago_prepare_checkout_payload()
        self.assertEqual(payload['installment_pricing'], 'with_interest')
        self.assertEqual(payload['amount'], 10000.0)

    def test_paid_with_interest_adds_the_line_and_confirms_the_order(self):
        tx = self.transaction()
        data = {'id': 'chk-1', 'status': 'paid', 'amount': 10000.0, 'currency': 'MXN', 'reference': tx.reference,
                'installments': 12, 'payment': {'id': 'p1', 'amount': 11849.76, 'installments': 12,
                                                'pricing': PRICING}}
        tx.with_context(payment_safe_write=True)._process(data)
        self.assertEqual(tx.state, 'done')
        self.assertAlmostEqual(tx.amount, 11849.76)
        self.assertAlmostEqual(tx.xpago_surcharge_amount, 1849.76)
        line = self.order.order_line.filtered(
            lambda l: l.product_id == self.env.ref('xpago.product_installment_surcharge'))
        self.assertEqual(len(line), 1)
        self.assertAlmostEqual(line.price_total, 1849.76)
        self.assertAlmostEqual(self.order.amount_total, 11849.76)
        # The same notice again (return page, then the webhook) neither adds a line nor fails the amount check.
        tx.with_context(payment_safe_write=True)._process(data)
        self.assertEqual(tx.state, 'done')
        self.assertEqual(len(self.order.order_line), 2)
        self.assertAlmostEqual(tx.amount, 11849.76)

    def test_invoice_payments_stay_interest_free(self):
        tx = self.transaction()
        tx.with_context(payment_safe_write=True).sale_order_ids = False
        self.assertNotIn('installment_pricing', tx._xpago_prepare_checkout_payload())
