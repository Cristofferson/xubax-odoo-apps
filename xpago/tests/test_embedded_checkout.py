from unittest.mock import patch
from urllib.parse import parse_qsl, urlparse

from odoo.tests import tagged

from odoo.addons.payment.tests.http_common import PaymentHttpCommon
from odoo.addons.xpago import const
from odoo.addons.xpago.tests.common import XpagoCommon

SEND = 'odoo.addons.xpago.models.payment_provider.PaymentProvider._send_api_request'


@tagged('post_install', '-at_install')
class TestEmbeddedCheckout(XpagoCommon, PaymentHttpCommon):
    """«Pay inside the page»: the payment form opens in a frame of the page instead of XPago's page."""

    def render(self, tx):
        with patch(SEND, return_value=self.checkout) as send:
            values = self.safe(tx)._get_specific_rendering_values(None)
        return values, send.call_args.kwargs['json']

    def test_off_by_default_the_customer_goes_to_xpago_page(self):
        self.assertFalse(self.provider.xpago_embedded_checkout)
        tx = self._create_transaction('redirect', currency_id=self.currency.id)
        values, payload = self.render(tx)
        self.assertNotIn('display', payload)
        self.assertFalse(values['embed_url'])
        html = self.env['ir.qweb']._render('xpago.redirect_form', values)
        self.assertNotIn('data-xpago-embed', str(html))

    def test_on_the_form_opens_in_the_page(self):
        self.provider.xpago_embedded_checkout = True
        tx = self._create_transaction('redirect', currency_id=self.currency.id)
        values, payload = self.render(tx)
        self.assertEqual(payload['display'], 'embedded')
        self.assertTrue(values['embed_url'].split('?')[0].endswith('/embed'))
        self.assertIn(const.PAYMENT_RETURN_ROUTE, values['embed_return_url'])
        query = dict(parse_qsl(urlparse(values['embed_return_url']).query))
        self.assertEqual(query, {'reference': tx.reference, 'id': self.checkout_id})
        html = str(self.env['ir.qweb']._render('xpago.redirect_form', values))
        self.assertIn('data-xpago-embed=', html)
        self.assertIn('data-xpago-return=', html)

    def test_the_embed_address_is_not_doubled(self):
        self.provider.xpago_embedded_checkout = True
        tx = self._create_transaction('redirect', currency_id=self.currency.id)
        values = tx._xpago_embed_values('https://app.xpago.mx/checkout/otp/abc/embed', const.PAYMENT_RETURN_ROUTE, 'abc')
        self.assertEqual(values['embed_url'], 'https://app.xpago.mx/checkout/otp/abc/embed?showAmount=false')
        values = tx._xpago_embed_values('https://app.xpago.mx/checkout/otp/abc?lang=es', const.PAYMENT_RETURN_ROUTE, 'abc')
        self.assertEqual(values['embed_url'], 'https://app.xpago.mx/checkout/otp/abc/embed?lang=es&showAmount=false')

    def test_return_from_the_frame_reads_the_payment_back(self):
        """The page goes to the usual return: it reads the payment from XPago, the frame's word counts for nothing."""
        self.provider.xpago_embedded_checkout = True
        tx = self._create_transaction('redirect', currency_id=self.currency.id)
        values, _payload = self.render(tx)
        url = values['embed_return_url'].split(self.provider.get_base_url().rstrip('/'), 1)[1]
        with patch.object(type(tx), '_xpago_fetch_payment_data', return_value=self.payment_data()) as fetch:
            response = self._make_http_get_request(self._build_url(url))
            self._run_processing()  # Odoo 20 records the payment data, then processes it.
        fetch.assert_called_once()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(tx.state, 'done')
