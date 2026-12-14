from unittest.mock import patch

from odoo.exceptions import UserError, ValidationError
from odoo.tests import tagged

from odoo.addons.point_of_sale.tests.common import TestPoSCommon
from odoo.addons.xpago.tests.common import XpagoCommon

SEND = 'odoo.addons.xpago.models.payment_provider.PaymentProvider._send_api_request'
ANA = {'name': 'Ana Ruiz López', 'email': 'ana@example.com', 'phone': '55 1234 5678'}


def clabe(status='awaiting', **extra):
    return {'id': 'bt1', 'status': status, 'rail': 'spei', 'clabe': '738180000000012345', 'clabe_last4': '2345',
            'bank': 'FINTOC', 'beneficiary': 'Sharepay SA de CV', 'concept': 'Compra Anello 5B1E2D',
            'amount': 1200.0, 'amount_received': 0, 'amount_due': 1200.0, 'currency': 'MXN',
            'expires_at': '2099-01-01T01:00:00.000Z', 'url': 'https://pay.example.com/otp/chk-1?spei=bt1', **extra}


def paid(**extra):
    return clabe('paid', clabe=None, amount_received=1200.0, amount_due=0, paid_at='2099-01-01T00:20:00.000Z',
                 payment_id='pay-9', **extra)


@tagged('post_install', '-at_install')
class TestPosXpagoTransfer(TestPoSCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.provider = cls.env['payment.provider'].search([('code', '=', 'xpago')], limit=1)
        cls.provider.write({'xpago_api_key': 'xpk_test_key', 'is_live': False, 'company_id': cls.env.company.id})
        cls.method = cls.env['pos.payment.method'].create({
            'name': 'Transferencia XPago',
            'type': 'bank',
            'journal_id': cls.company_data['default_journal_bank'].id,
            'payment_method_type': 'terminal',
            'payment_provider': 'xpago_spei',
            'xpago_provider_id': cls.provider.id,
        })

    def create_transfer(self, answer=None, customer=ANA, amount=1200.0):
        created = answer if answer is not None else {'id': 'chk-1', 'checkout_url': 'https://pay.example.com/otp/chk-1',
                                                     'bank_transfer': clabe()}
        with patch(SEND, return_value=created) as send:
            view = self.method.xpago_transfer_create({'amount': amount, 'order_uuid': 'abcdef12-3456', 'customer': customer})
        return view, send

    def transfer(self, view):
        return self.env['pos.xpago.transfer'].sudo().browse(view['id'])

    def test_the_clabe_is_made_with_the_sale_and_who_pays(self):
        view, send = self.create_transfer()
        method, endpoint = send.call_args.args
        body = send.call_args.kwargs['json']
        self.assertEqual((method, endpoint), ('POST', '/v1/checkouts'))
        self.assertEqual(body['methods'], ['bank_transfer'], 'a register transfer offers only the transfer')
        self.assertEqual(body['bank_transfer_at'], 'checkout',
                         "never 'create': the processor makes a second CLABE 11 s later and reports only that one")
        self.assertEqual(body['customer'], {'first_name': 'Ana', 'last_name': 'Ruiz López', 'email': 'ana@example.com',
                                            'phone': '+525512345678'})
        self.assertEqual(body['amount'], 1200.0)
        self.assertEqual(send.call_args.kwargs['idempotency_key'], body['reference'])
        self.assertEqual(view['state'], 'awaiting')
        self.assertEqual((view['clabe'], view['bank'], view['beneficiary']), ('738180000000012345', 'FINTOC', 'Sharepay SA de CV'))
        self.assertEqual(view['business'], self.provider._xpago_business_name(), 'the business is shown beside the beneficiary')
        self.assertEqual(view['whatsapp'], 'whatsapp.account' in self.env, 'the WhatsApp button only where WhatsApp is installed')
        self.assertTrue(view['expires_at'])
        self.assertEqual(self.transfer(view).xpago_id, 'chk-1')

    def test_the_customer_has_the_minutes_of_the_payment_method(self):
        """The processor gives the CLABE the whole time the sale may be paid: it is the method's minutes, 60 by default."""
        self.assertEqual(self.method.xpago_transfer_minutes, 60)
        _view, send = self.create_transfer()
        self.assertEqual(send.call_args_list[0].kwargs['json']['expires_in_minutes'], 60)
        self.method.xpago_transfer_minutes = 90
        created = {'id': 'chk-2', 'checkout_url': 'https://pay.example.com/otp/chk-2', 'bank_transfer': clabe()}
        with patch(SEND, return_value=created) as send:
            self.method.xpago_transfer_create({'amount': 500.0, 'order_uuid': 'fedcba98-7654', 'customer': ANA})
        self.assertEqual(send.call_args_list[0].kwargs['json']['expires_in_minutes'], 90)

    def test_the_minutes_stay_within_what_xpago_accepts(self):
        for minutes in (5, 3000):
            with self.assertRaises(UserError):
                self.method.xpago_transfer_minutes = minutes
                self.method.flush_recordset()
        self.method.xpago_transfer_minutes = 2880

    def test_no_new_clabe_once_the_time_to_pay_is_over(self):
        view, _send = self.create_transfer()
        transfer = self.transfer(view)
        transfer.state = 'expired'
        self.env.cr.execute("UPDATE pos_xpago_transfer SET create_date = now() at time zone 'UTC' - interval '61 minutes' "
                            "WHERE id = %s", [transfer.id])
        transfer.invalidate_recordset(['create_date'])
        with patch(SEND) as send, self.assertRaises(UserError):
            transfer._xpago_renew()
        send.assert_not_called()

    def test_cron_gives_up_an_hour_after_the_time_to_pay(self):
        view, _send = self.create_transfer()
        transfer = self.transfer(view)
        self.env.cr.execute("UPDATE pos_xpago_transfer SET create_date = now() at time zone 'UTC' - interval '121 minutes' "
                            "WHERE id = %s", [transfer.id])
        transfer.invalidate_recordset(['create_date'])
        with patch(SEND) as send:
            self.env['pos.xpago.transfer']._xpago_cron_refresh()
        send.assert_not_called()
        self.assertEqual(transfer.state, 'cancelled')

    def test_who_pays_is_required(self):
        with self.assertRaises(UserError):
            self.create_transfer(customer={'name': 'Ana', 'email': '', 'phone': ''})

    def test_a_missing_clabe_is_asked_for_again(self):
        """The bank did not answer in time when the page was made: Odoo asks for its CLABE."""
        with patch(SEND, side_effect=[{'id': 'chk-1', 'checkout_url': 'https://x'}, clabe()]) as send:
            view = self.method.xpago_transfer_create({'amount': 1200.0, 'order_uuid': 'abcdef12', 'customer': ANA})
        self.assertEqual(send.call_args_list[1].args, ('POST', '/v1/checkouts/chk-1/bank-transfer'))
        self.assertEqual(view['clabe'], '738180000000012345')

    def test_refusal_tells_the_cashier(self):
        with patch(SEND, side_effect=ValidationError('SPEI is not enabled')), self.assertRaises(UserError):
            self.method.xpago_transfer_create({'amount': 1200.0, 'order_uuid': 'abcdef12', 'customer': ANA})

    def test_negative_amount_is_refused(self):
        with self.assertRaises(UserError):
            self.create_transfer(amount=-5)

    def test_partial_then_paid(self):
        view, _send = self.create_transfer()
        with patch(SEND, return_value=clabe(amount_received=200.0, amount_due=1000.0)):
            view = self.method.xpago_transfer_status(view['id'])
        self.assertEqual((view['state'], view['amount_received'], view['amount_due']), ('awaiting', 200.0, 1000.0))
        checkout = {'id': 'chk-1', 'status': 'paid', 'payment': {'id': 'pay-9', 'operation_code': '777001', 'method': 'bank_transfer'}}
        with patch(SEND, side_effect=[paid(), checkout]):
            view = self.method.xpago_transfer_status(view['id'])
        self.assertEqual(view['state'], 'paid')
        self.assertFalse(view['clabe'], 'the whole CLABE is only kept while it takes money')
        self.assertEqual(view['payment'], {
            'transaction_id': 'pay-9', 'payment_ref_no': '777001', 'card_no': '2345', 'card_type': 'SPEI',
            'payment_method_payment_mode': 'SPEI', 'cardholder_name': 'Ana Ruiz López'})

    def test_expired_clabe_is_replaced_for_the_same_sale(self):
        view, _send = self.create_transfer()
        with patch(SEND, return_value=clabe('expired', clabe=None)):
            view = self.method.xpago_transfer_status(view['id'])
        self.assertEqual((view['state'], view['clabe']), ('expired', ''))
        with patch(SEND, return_value=clabe(id='bt2', clabe='738180000000067890', clabe_last4='7890')) as send:
            view = self.method.xpago_transfer_renew(view['id'])
        self.assertEqual(send.call_args.args, ('POST', '/v1/checkouts/chk-1/bank-transfer'))
        self.assertEqual((view['state'], view['clabe']), ('awaiting', '738180000000067890'))
        with self.assertRaises(UserError):
            self.method.xpago_transfer_renew(view['id'])

    def test_cancel(self):
        view, _send = self.create_transfer()
        with patch(SEND, return_value={'id': 'chk-1', 'status': 'canceled'}) as send:
            view = self.method.xpago_transfer_cancel(view['id'])
        self.assertEqual(send.call_args.args, ('POST', '/v1/checkouts/chk-1/cancel'))
        self.assertEqual((view['state'], view['clabe']), ('cancelled', ''))

    def test_money_arrived_before_the_cancel_stays_paid(self):
        view, _send = self.create_transfer()
        checkout = {'id': 'chk-1', 'status': 'paid', 'payment': {'id': 'pay-9', 'operation_code': '777001'}}
        with patch(SEND, side_effect=[ValidationError('checkout_closed'), paid(), checkout]):
            view = self.method.xpago_transfer_cancel(view['id'])
        self.assertEqual(view['state'], 'paid')

    def test_paid_transfer_notifies_once(self):
        self.provider.xpago_notify_user_ids = self.env.user
        view, _send = self.create_transfer()
        transfer = self.transfer(view)
        checkout = {'id': 'chk-1', 'status': 'paid', 'payment': {'id': 'pay-9', 'operation_code': '777001'}}
        with patch(SEND, side_effect=[paid(), checkout]), \
                patch('odoo.addons.xpago.models.payment_provider.PaymentProvider._xpago_notify') as notify:
            transfer._xpago_refresh()
            transfer._xpago_refresh()
        self.assertEqual(notify.call_count, 1)

    def test_force_done_only_with_the_money(self):
        view, _send = self.create_transfer()
        with patch(SEND, return_value=clabe()):
            answer = self.method.xpago_transfer_force_check({'order_uuid': 'abcdef12-3456', 'amount': 1200.0})
        self.assertEqual(answer['state'], 'awaiting')
        checkout = {'id': 'chk-1', 'status': 'paid', 'payment': {'id': 'pay-9', 'operation_code': '777001'}}
        with patch(SEND, side_effect=[paid(), checkout]):
            answer = self.method.xpago_transfer_force_check({'order_uuid': 'abcdef12-3456', 'amount': 1200.0})
        self.assertEqual((answer['state'], answer['payment']['transaction_id']), ('paid', 'pay-9'))
        answer = self.method.xpago_transfer_force_check({'order_uuid': 'abcdef12-3456', 'amount': 99.0})
        self.assertEqual(answer['state'], 'unmatched')
        self.assertEqual(self.method.xpago_transfer_force_check({'order_uuid': 'other'})['state'], 'none')

    def test_a_paid_page_pays_the_transfer_even_when_its_clabe_reads_cancelled(self):
        """LAMUR 20-nov: the processor marked the page paid and the CLABE «canceled» with 0 received."""
        view, _send = self.create_transfer()
        transfer = self.transfer(view)
        page = {'id': 'chk-1', 'status': 'paid', 'payment': {'id': 'pay-9', 'operation_code': '777001'}}
        late = clabe('canceled', clabe=None, amount_received=0, amount_due=0)
        with patch(SEND, side_effect=[late, page, page]):
            transfer._xpago_refresh()
        self.assertEqual((transfer.state, transfer.amount_received, transfer.amount_due, transfer.payment_id),
                         ('paid', 1200.0, 0.0, 'pay-9'))
        self.assertEqual(transfer.operation_code, '777001')
        # «Retry» on the register then takes that transfer instead of making a new CLABE.
        with patch(SEND) as send:
            again = self.method.xpago_transfer_create({'amount': 1200.0, 'order_uuid': 'abcdef12-3456', 'customer': ANA})
        send.assert_not_called()
        self.assertEqual((again['id'], again['state'], again['payment']['transaction_id']), (transfer.id, 'paid', 'pay-9'))

    def test_retry_shows_the_same_clabe_while_waiting(self):
        """«Retry» on a transfer still waiting for this amount shows its CLABE again instead of making a second one."""
        view, _send = self.create_transfer()
        with patch(SEND, side_effect=[clabe(), {'id': 'chk-1', 'status': 'open'}]) as send:
            again = self.method.xpago_transfer_create({'amount': 1200.0, 'order_uuid': 'abcdef12-3456', 'customer': ANA})
        self.assertNotIn(('POST', '/v1/checkouts'), [c.args for c in send.call_args_list])
        self.assertEqual((again['id'], again['state']), (view['id'], 'awaiting'))

    def test_retry_after_the_money_arrived_unseen(self):
        """The money arrived while the register was not looking (E2E 22-nov): «Retry» reads it back and that
        transfer pays the sale; no second CLABE."""
        view, _send = self.create_transfer()
        checkout = {'id': 'chk-1', 'status': 'paid', 'payment': {'id': 'pay-9', 'operation_code': '777001'}}
        with patch(SEND, side_effect=[paid(), checkout, checkout]) as send:
            again = self.method.xpago_transfer_create({'amount': 1200.0, 'order_uuid': 'abcdef12-3456', 'customer': ANA})
        self.assertNotIn(('POST', '/v1/checkouts'), [c.args for c in send.call_args_list])
        self.assertEqual((again['id'], again['state']), (view['id'], 'paid'))
        self.assertEqual(self.env['pos.xpago.transfer'].search_count([('order_uuid', '=', 'abcdef12-3456')]), 1)

    def test_second_transfer_of_the_same_amount_gets_its_own_clabe(self):
        """Two transfers of the same amount in one sale: the CLABE another line waits on is that line's; the second
        line gets a CLABE of its own."""
        view, _send = self.create_transfer()
        def answer(method, endpoint, **_kw):
            if method == 'POST' and endpoint == '/v1/checkouts':
                return {'id': 'chk-2', 'checkout_url': 'https://pay.example.com/otp/chk-2', 'bank_transfer': clabe(id='bt2')}
            if endpoint.endswith('/bank-transfer'):
                return clabe(id='bt2' if 'chk-2' in endpoint else 'bt1')
            return {'id': endpoint.rsplit('/', 1)[-1], 'status': 'open'}

        with patch(SEND, side_effect=answer) as send:
            second = self.method.xpago_transfer_create({'amount': 1200.0, 'order_uuid': 'abcdef12-3456', 'customer': ANA,
                                                        'followed_transfer_ids': [view['id']]})
        self.assertIn(('POST', '/v1/checkouts'), [c.args[:2] for c in send.call_args_list])
        self.assertNotEqual(second['id'], view['id'])

    def test_an_unpaid_page_keeps_the_clabe_state(self):
        view, _send = self.create_transfer()
        transfer = self.transfer(view)
        with patch(SEND, side_effect=[clabe('canceled', clabe=None), {'id': 'chk-1', 'status': 'canceled'}]):
            transfer._xpago_refresh()
        self.assertEqual(transfer.state, 'cancelled')

    def test_paid_transfer_without_order_is_found(self):
        view, _send = self.create_transfer()
        transfer = self.transfer(view)
        transfer.write({'state': 'paid', 'payment_id': 'pay-9'})
        self.env.cr.execute("UPDATE pos_xpago_transfer SET create_date = now() - interval '1 hour' WHERE id = %s", [transfer.id])
        transfer.invalidate_recordset()
        self.assertIn(transfer, self.env['pos.xpago.transfer'].search([('without_sale', '=', True)]))

    def test_a_terminal_method_does_not_take_transfers(self):
        card = self.env['pos.payment.method'].create({
            'name': 'Tarjeta', 'type': 'bank', 'journal_id': self.company_data['default_journal_bank'].id,
            'payment_method_type': 'terminal', 'payment_provider': 'xpago', 'xpago_provider_id': self.provider.id,
            'xpago_terminal_serial': 'N950-1'})
        with self.assertRaises(UserError):
            card.xpago_transfer_create({'amount': 10.0, 'customer': ANA})

    def test_the_account_is_required(self):
        with self.assertRaises(UserError):
            self.env['pos.payment.method'].create({
                'name': 'Transferencia', 'type': 'bank', 'journal_id': self.company_data['default_journal_bank'].id,
                'payment_method_type': 'terminal', 'payment_provider': 'xpago_spei', 'xpago_provider_id': False})

    def test_cron_reads_back_open_transfers(self):
        view, _send = self.create_transfer()
        checkout = {'id': 'chk-1', 'status': 'paid', 'payment': {'id': 'pay-9', 'operation_code': '777001'}}
        with patch(SEND, side_effect=[paid(), checkout]):
            self.env['pos.xpago.transfer']._xpago_cron_refresh()
        self.assertEqual(self.transfer(view).state, 'paid')

    def test_receipt_says_which_clabe(self):
        self.config = self.basic_config
        self.config.payment_method_ids = [(4, self.method.id)]
        product = self.env['product.product'].create({'name': 'Anillo', 'list_price': 1200.0, 'available_in_pos': True,
                                                      'taxes_id': [(6, 0, [])]})
        self.open_new_session()
        data = self.create_ui_order_data([(product, 1)], payments=[(self.method, 1200.0)])
        order = self.env['pos.order'].browse(self.env['pos.order'].sync_from_ui([data])['pos.order'][0]['id'])
        order.payment_ids.write({'card_no': '2345', 'card_type': 'SPEI', 'transaction_id': 'pay-9',
                                 'payment_ref_no': '777001', 'cardholder_name': 'Ana Ruiz López'})
        payment = order.order_receipt_generate_data()['payments'][0]
        self.assertTrue(payment['xpago_transfer'])
        self.assertFalse(payment['xpago_voucher'], 'a transfer is not a card')
        html = str(order.order_receipt_generate_html())
        for text in ('PAID BY TRANSFER (SPEI)', '**** 2345', 'Operation: 777001', 'Ana Ruiz López'):
            self.assertIn(text, html)

    def test_clabe_slip_reaches_the_register(self):
        self.assertIn('xpago.pos_clabe_receipt', self.env['ir.ui.view']._get_xml_ids_to_load())
        html = str(self.env['ir.qweb']._render('xpago.pos_clabe_receipt', {
            'image': {}, 'extra_data': {'xpago_amount': '$ 1,200.00', 'xpago_clabe': '738 180 00000001234 5',
                                        'xpago_bank': 'FINTOC', 'xpago_beneficiary': 'Sharepay SA de CV',
                                        'xpago_business': 'Anello'}}))
        for text in ('738 180 00000001234 5', 'FINTOC', 'Sharepay SA de CV', 'Anello', '$ 1,200.00'):
            self.assertIn(text, html)

    def test_instant_notice_settles_the_transfer(self):
        view, _send = self.create_transfer()
        checkout = {'id': 'chk-1', 'status': 'paid', 'payment': {'id': 'pay-9', 'operation_code': '777001'}}
        with patch(SEND, side_effect=[paid(), checkout]) as send:
            done = self.provider._xpago_handle_notice(
                {'event_id': 'evt_1', 'type': 'one_time_payment.paid', 'object': {'kind': 'checkout', 'id': 'chk-1'}})
        self.assertEqual(send.call_args_list[0].args, ('GET', '/v1/checkouts/chk-1/bank-transfer'))
        transfer = self.transfer(view)
        self.assertEqual(done, [transfer])
        self.assertEqual((transfer.state, transfer.operation_code), ('paid', '777001'))
        with patch(SEND) as send:
            self.provider._xpago_handle_notice({'object': {'kind': 'checkout', 'id': 'chk-1'}})
        send.assert_not_called()  # a paid transfer is final: a repeated notice reads nothing

    def paid_transfer(self):
        view, _send = self.create_transfer()
        checkout = {'id': 'chk-1', 'status': 'paid', 'payment': {'id': 'pay-9', 'operation_code': '777001', 'method': 'bank_transfer'}}
        with patch(SEND, side_effect=[paid(), checkout]):
            self.method.xpago_transfer_status(view['id'])
        return self.transfer(view)

    def test_a_paid_transfer_is_refunded_in_full(self):
        transfer = self.paid_transfer()
        self.assertEqual(transfer.state, 'paid')
        with patch(SEND, return_value={'id': 'ref-1', 'status': 'refunded'}) as send:
            transfer._xpago_refund()
        self.assertEqual(send.call_args.args, ('POST', '/v1/checkouts/chk-1/refund'))
        self.assertEqual(transfer.state, 'refunded')
        with self.assertRaises(UserError):
            transfer._xpago_refund()

    def test_refund_without_the_original_transfer_says_cash(self):
        with self.assertRaises(UserError):
            self.method.xpago_transfer_refund({'amount': -1200.0, 'refunded_order_ids': []})
        with self.assertRaises(UserError):
            self.method.xpago_transfer_refund({'amount': 50.0})

    def test_a_single_name_is_not_written_twice(self):
        """XPago needs a last name, so «Maraby» goes as name and last name; the ticket says «Maraby», once."""
        view, send = self.create_transfer(customer=dict(ANA, name='Maraby'))
        self.assertEqual((send.call_args.kwargs['json']['customer']['first_name'],
                          send.call_args.kwargs['json']['customer']['last_name']), ('Maraby', 'Maraby'))
        self.assertNotIn('display_name', send.call_args.kwargs['json']['customer'])
        self.assertEqual(self.transfer(view).customer_name, 'Maraby')
        self.assertEqual(self.transfer(view)._xpago_payment_values()['cardholder_name'], 'Maraby')

    def test_customers_see_the_business_name_not_the_owners(self):
        """The legal name of the company is often the owner's name: the transfer shows the business name."""
        self.provider.xpago_business_name = 'LAMUR'
        self.method.company_id.name = 'JOSE PEREZ LOPEZ'
        self.assertEqual(self.provider._xpago_business_name(), 'LAMUR')
        self.provider.xpago_business_name = False
        self.env['payment.provider'].browse(self.provider.id)._xpago_store_status(True, account_name='LAMUR', throttle=False)
        self.provider.invalidate_recordset()
        self.assertEqual(self.provider._xpago_business_name(), 'LAMUR')

@tagged('post_install', '-at_install')
class TestOnlineTransfer(XpagoCommon):

    def test_online_checkout_offers_the_transfer_when_asked(self):
        tx = self._create_transaction('redirect', currency_id=self.currency.id)
        self.assertNotIn('methods', tx._xpago_prepare_checkout_payload(), 'by default XPago decides')
        self.provider.xpago_offer_bank_transfer = True
        payload = tx._xpago_prepare_checkout_payload()
        self.assertEqual(payload['methods'], ['card', 'bank_transfer'])
        self.assertEqual(payload['default_method'], 'card')
        self.assertNotIn('bank_transfer_at', payload, 'the CLABE is made when the customer picks it')

    def test_waiting_for_the_transfer_says_so(self):
        tx = self._create_transaction('redirect', currency_id=self.currency.id, provider_reference=self.checkout_id)
        self.safe(tx)._process(self.payment_data('pending', bank_transfer={'status': 'awaiting', 'clabe_last4': '2345'}))
        self.assertEqual(tx.state, 'pending')
        self.assertIn('2345', tx.state_message)
        self.safe(tx)._process(self.payment_data('paid', bank_transfer={'status': 'paid', 'clabe_last4': '2345'}))
        self.assertEqual(tx.state, 'done')
