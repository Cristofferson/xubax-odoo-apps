"""What a terminal may charge, Odoo's receipt printed by the terminal over its voucher, and today's dollar."""
import base64
import io
from unittest.mock import patch

from PIL import Image

from odoo.exceptions import UserError, ValidationError
from odoo.tests import tagged

from odoo.addons.xpago.models.pos_payment_method import _receipt_png
from odoo.addons.xpago.tests.common import XpagoCommon
from odoo.addons.xpago.tests.test_pos_xpago import SEND, PosXpagoBase


def png(width=576, height=900, mode='RGBA'):
    out = io.BytesIO()
    Image.new(mode, (width, height), (255, 255, 255, 0) if mode == 'RGBA' else 'white').save(out, format='PNG')
    return base64.b64encode(out.getvalue()).decode()


@tagged('post_install', '-at_install')
class TestTerminalExtras(PosXpagoBase):

    def terminal(self, *kinds):
        return {'id': 't-1', 'serial': 'N950-0001', 'allowed_charges': list(kinds)}

    def test_terminal_charges_read_from_xpago(self):
        with patch(SEND, return_value=self.terminal('integrations', 'manual', 'donation')) as send:
            wizard = self.env['pos.xpago.terminal.charges'].with_context(active_id=self.method.id).create({})
        self.assertEqual(send.call_args.args, ('GET', '/v1/terminals/by-serial/N950-0001'))
        self.assertEqual((wizard.allow_manual, wizard.allow_reference, wizard.allow_cashback, wizard.allow_donation),
                         (True, False, False, True))

    def test_turning_off_typed_amounts(self):
        with patch(SEND, return_value=self.terminal('integrations', 'manual', 'reference')):
            wizard = self.env['pos.xpago.terminal.charges'].with_context(active_id=self.method.id).create({})
        wizard.allow_manual = False
        with patch(SEND, return_value=self.terminal('integrations', 'reference')) as send:
            wizard.action_apply()
        self.assertEqual(send.call_args.args, ('PATCH', '/v1/terminals/t-1'))
        self.assertEqual(send.call_args.kwargs['json'], {'allowed_charges': ['integrations', 'reference']},
                         "Odoo's own sales always stay on")

    def test_key_without_permission_says_so(self):
        with patch(SEND, return_value=self.terminal('integrations')):
            wizard = self.env['pos.xpago.terminal.charges'].with_context(active_id=self.method.id).create({})
        with patch(SEND, side_effect=ValidationError('XPago: This API key does not have the permission')), \
                self.assertRaisesRegex(UserError, 'permission'):
            wizard.action_apply()

    def test_unknown_terminal(self):
        with patch(SEND, side_effect=ValidationError('XPago: not found')), self.assertRaises(UserError):
            self.env['pos.xpago.terminal.charges'].with_context(active_id=self.method.id).create({})

    # === Odoo's receipt on the terminal === #

    def test_receipt_image_fits_the_paper(self):
        picture = Image.open(io.BytesIO(base64.b64decode(_receipt_png('data:image/png;base64,' + png()))))
        self.assertEqual((picture.format, picture.mode, picture.width, picture.height), ('PNG', '1', 384, 600))
        jpeg = io.BytesIO()
        Image.new('RGB', (384, 100), 'white').save(jpeg, format='JPEG')
        self.assertEqual(Image.open(io.BytesIO(base64.b64decode(_receipt_png(
            base64.b64encode(jpeg.getvalue()).decode())))).width, 384)

    def paid_charge(self, **config_values):
        session = self._session_with(**config_values)
        with patch(SEND, return_value=self.intent()) as send:
            view = self.method.xpago_create_charge({'amount': 150.5, 'order_uuid': 'abcdef12-3456',
                                                    'session_id': session.id})
        with patch(SEND, return_value=self.approved()):
            self.method.xpago_charge_status(view['id'])
        return send.call_args.kwargs['json']

    def test_receipt_sent_once_to_the_terminal(self):
        body = self.paid_charge(xpago_receipt_to_terminal=True)
        self.assertIs(body['print_voucher'], False, 'the voucher waits for the receipt')
        with patch(SEND, return_value={'id': 'pi-1', 'receipt': 'sent'}) as send:
            self.assertEqual(self.method.xpago_send_receipt(['pay-1'], png()), {'sent': 1})
        self.assertEqual(send.call_args.args, ('POST', '/v1/terminal-charges/pi-1/receipt'))
        self.assertTrue(send.call_args.kwargs['json']['image'])
        with patch(SEND) as send:
            self.assertEqual(self.method.xpago_send_receipt(['pay-1'], png()), {'sent': 0}, 'a reprint stays in Odoo')
        send.assert_not_called()

    def test_receipt_not_sent_when_off(self):
        body = self.paid_charge()
        self.assertNotIn('print_voucher', body)
        with patch(SEND) as send:
            self.assertEqual(self.method.xpago_send_receipt(['pay-1'], png()), {'sent': 0})
        send.assert_not_called()

    def test_refused_receipt_is_not_retried(self):
        self.paid_charge(xpago_receipt_to_terminal=True)
        with patch(SEND, side_effect=ValidationError('XPago: late')):
            self.assertEqual(self.method.xpago_send_receipt(['pay-1'], png()), {'sent': 0})
        with patch(SEND) as send:
            self.method.xpago_send_receipt(['pay-1'], png())
        send.assert_not_called()


@tagged('post_install', '-at_install')
class TestExchangeRateButton(XpagoCommon):

    def test_shows_xpago_and_odoo_rates(self):
        quote = {'currency': 'USD', 'rate': 20.4158, 'base_rate': 19.9158, 'base_rate_date': '2026-12-08',
                 'markup': {'type': 'fixed', 'value': 0.5, 'amount': 0.5}}
        with patch(SEND, return_value=quote) as send:
            action = self.provider.action_xpago_exchange_rate()
        self.assertEqual(send.call_args.args, ('GET', '/v1/exchange-rate'))
        self.assertIn('20.4158', action['params']['message'])
        self.assertIn('19.9158', action['params']['message'])
