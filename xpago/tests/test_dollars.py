"""Sales priced in US dollars: charged in pesos at Odoo's rate (or XPago's), by card only, and recognized when the
payment comes back in pesos with its conversion."""
from unittest.mock import patch

from odoo.fields import Command
from odoo.tests import tagged

from odoo.addons.xpago.models.pos_xpago_charge import _in_sale_currency
from odoo.addons.xpago.tests.common import XpagoCommon

RATE = 'odoo.addons.xpago.models.payment_provider.PaymentProvider._xpago_odoo_dollar_rate'
CONVERSION = {'original_currency': 'USD', 'original_amount': 10.0, 'original_tip_amount': 0.0, 'exchange_rate': 18.5,
              'exchange_rate_date': '2026-12-08', 'exchange_rate_source': 'yours'}


@tagged('post_install', '-at_install')
class TestDollars(XpagoCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.usd = cls.env.ref('base.USD')
        cls.usd.active = True
        cls.mx = cls.env['res.company'].create({'name': 'Tienda MX', 'currency_id': cls.currency.id})
        # A Mexican business keeps its books in pesos (a new test database starts in dollars).
        # (Odoo 17's test database already holds journal items, so the ORM refuses the change: done in SQL, rolled
        # back with the test class.)
        cls.env.cr.execute("UPDATE res_company SET currency_id = %s WHERE id = %s", [cls.currency.id, cls.env.company.id])
        cls.env.company.invalidate_recordset(['currency_id'])

    def usd_rate(self, company, rate):
        self.env['res.currency.rate'].create({'currency_id': self.usd.id, 'company_id': company.id,
                                              'name': '2020-01-01', 'inverse_company_rate': rate})

    def test_pesos_carry_no_rate(self):
        self.assertEqual(self.provider._xpago_currency_fields(self.currency, self.mx), {'currency': 'MXN'})

    def test_odoo_rate_of_the_day(self):
        self.usd_rate(self.mx, 18.4321)
        self.assertEqual(self.provider._xpago_currency_fields(self.usd, self.mx),
                         {'currency': 'USD', 'exchange_rate': 18.4321})

    def test_without_odoo_rate_xpago_rate(self):
        """Without a dollar rate Odoo counts a dollar as a peso: XPago's rate is used instead."""
        self.assertEqual(self.provider._xpago_currency_fields(self.usd, self.mx), {'currency': 'USD'})

    def test_xpago_rate_chosen(self):
        self.usd_rate(self.mx, 18.4321)
        self.provider.xpago_usd_rate = 'xpago'
        self.assertEqual(self.provider._xpago_currency_fields(self.usd, self.mx), {'currency': 'USD'})

    def test_company_not_in_pesos(self):
        other = self.env['res.company'].create({'name': 'Store US', 'currency_id': self.usd.id})
        self.assertEqual(self.provider._xpago_currency_fields(self.usd, other), {'currency': 'USD'})

    def test_checkout_in_dollars_is_card_only_at_our_rate(self):
        self.provider.xpago_offer_bank_transfer = True
        tx = self._create_transaction('redirect', currency_id=self.usd.id)
        with patch(RATE, return_value=18.5):
            payload = tx._xpago_prepare_checkout_payload()
        self.assertEqual((payload['currency'], payload['exchange_rate']), ('USD', 18.5))
        self.assertNotIn('methods', payload)
        self.assertNotIn('allocations', payload)

    def test_checkout_in_pesos_unchanged(self):
        self.provider.xpago_offer_bank_transfer = True
        tx = self._create_transaction('redirect', currency_id=self.currency.id)
        payload = tx._xpago_prepare_checkout_payload()
        self.assertEqual(payload['currency'], 'MXN')
        self.assertNotIn('exchange_rate', payload)
        self.assertIn('bank_transfer', payload['methods'])

    def test_dollar_sale_does_not_save_the_card(self):
        tx = self._create_transaction('redirect', currency_id=self.usd.id, tokenize=True)
        self.assertFalse(tx._xpago_uses_card_checkout())
        tx = self._create_transaction('redirect', currency_id=self.currency.id, tokenize=True, reference='mxn-tok')
        self.assertTrue(tx._xpago_uses_card_checkout())

    def test_card_payment_in_pesos_pays_the_dollar_sale(self):
        tx = self._create_transaction('redirect', currency_id=self.usd.id, amount=10.0)
        data = {'reference': tx.reference, 'xpago_card': {'id': 'pm1'},
                'xpago_payment': {'id': 'p1', 'amount': 185.0, 'currency': 'MXN', 'conversion': CONVERSION}}
        self.assertEqual(tx._xpago_amount_data(data), (10.0, 'USD'))

    def test_saved_card_charge_in_dollars(self):
        token = self._create_token(provider_ref='pm1')
        tx = self._create_transaction('token', currency_id=self.usd.id, amount=10.0, token_id=token.id,
                                      operation='offline')
        sent = {}
        # The provider's own company; Odoo's rate of the day is checked above.

        def send(provider, method, path, **kwargs):
            sent.update(kwargs.get('json') or {})
            return {'id': 'p1', 'status': 'paid', 'amount': 185.0, 'currency': 'MXN', 'conversion': CONVERSION}
        with patch(RATE, return_value=18.5), \
                patch('odoo.addons.xpago.models.payment_provider.PaymentProvider._xpago_make_request', send):
            tx._send_payment_request()
        self.assertEqual((sent['currency'], sent['exchange_rate'], sent['amount']), ('USD', 18.5, 10.0))
        self.assertEqual(tx.state, 'done')

    def test_dollar_hold_refused(self):
        # Odoo holds only with the generic card method: the card brands do not support it.
        self.provider.payment_method_ids = self.provider.payment_method_ids.filtered(lambda m: m.code == 'card')
        self.provider.capture_manually = True
        token = self._create_token(provider_ref='pm1')
        tx = self._create_transaction('token', currency_id=self.usd.id, amount=10.0, token_id=token.id,
                                      operation='offline')
        with patch('odoo.addons.xpago.models.payment_provider.PaymentProvider._xpago_make_request') as send:
            tx._send_payment_request()
        send.assert_not_called()
        self.assertEqual(tx.state, 'error')

    def test_terminal_payment_in_dollars(self):
        payment = {'id': 'p1', 'amount': 203.5, 'charged_amount': 203.5, 'tip_amount': 18.5, 'currency': 'MXN',
                   'conversion': dict(CONVERSION, original_tip_amount=1.0)}
        dollars = _in_sale_currency(payment, self.usd)
        self.assertEqual((dollars['amount'], dollars['tip_amount'], dollars['charged_amount']), (10.0, 1.0, 11.0))
        self.assertIs(_in_sale_currency(payment, self.currency), payment, 'a peso sale reads the pesos')
        Charge = self.env['pos.xpago.charge']
        self.assertTrue(Charge._xpago_payment_matches(payment, 10.0, 1.0, self.usd))
        self.assertFalse(Charge._xpago_payment_matches(payment, 203.5, 0.0, self.usd))

    def test_usd_offered_by_the_provider(self):
        self.assertIn(self.usd, self.env.ref('xpago.payment_provider_xpago').available_currency_ids)
