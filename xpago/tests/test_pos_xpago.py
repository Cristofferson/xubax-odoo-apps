from datetime import timedelta
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import UserError, ValidationError
from odoo.tests import tagged

from odoo.addons.point_of_sale.tests.common import TestPoSCommon

SEND = 'odoo.addons.xpago.models.payment_provider.PaymentProvider._xpago_make_request'


@tagged('post_install', '-at_install')
class PosXpagoBase(TestPoSCommon):
    """A terminal of XPago on the point of sale, and what XPago answers about its charges."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # A provider of the test company, like the payment tests prepare theirs.
        cls.provider = cls.env['payment.provider'].sudo().search([('code', '=', 'xpago')], limit=1).copy(
            {'company_id': cls.env.company.id})
        cls.provider.write({'xpago_api_key': 'xpk_test_key', 'state': 'test'})
        cls.method = cls.env['pos.payment.method'].create({
            'name': 'Tarjeta XPago',
            'journal_id': cls.company_data['default_journal_bank'].id,
            'use_payment_terminal': 'xpago',
            'xpago_provider_id': cls.provider.id,
            'xpago_terminal_serial': 'N950-0001',
        })

    def intent(self, status='pending', **extra):
        return {'id': 'pi-1', 'status': status, 'expires_at': '2099-01-01T00:10:00.000Z',
                'terminal_app_url': 'xpago-terminal://charge/pi-1', **extra}

    def approved(self):
        return self.intent('paid', payment={
            'id': 'pay-1', 'operation_code': '123456', 'authorization_code': 'A1B2C3', 'charged_amount': 150.5,
            'installments': 3,
            'card': {'funding': 'CREDIT', 'brand': 'VISA', 'last4': '4242', 'issuer': 'BBVA', 'entry_mode': 'CHIP'},
        })

    def create_charge(self):
        with patch(SEND, return_value=self.intent()) as send:
            view = self.method.xpago_create_charge({'amount': 150.5, 'order_uuid': 'abcdef12-3456'})
        return view, send

    def _session_with(self, **config_values):
        self.config = self.basic_config
        self.config.payment_method_ids = [(4, self.method.id)]
        self.config.write(config_values)
        return self.open_new_session()


@tagged('post_install', '-at_install')
class TestPosXpago(PosXpagoBase):

    def test_amount_goes_to_the_terminal(self):
        view, send = self.create_charge()
        method, endpoint = send.call_args.args
        body = send.call_args.kwargs['json']
        self.assertEqual((method, endpoint), ('POST', '/v1/terminal-charges'))
        self.assertEqual((body['amount'], body['terminal_serial'], body['currency']), (150.5, 'N950-0001', self.method.company_id.currency_id.name))
        self.assertEqual(send.call_args.kwargs['idempotency_key'], body['reference'])
        self.assertEqual((view['xpago_id'], view['state']), ('pi-1', 'pending'))
        self.assertEqual(view['terminal_app_url'], 'xpago-terminal://charge/pi-1', 'the app link comes from XPago')

    def test_printing_on_the_terminal_leaves_the_voucher_to_it(self):
        _view, send = self.create_charge()
        self.assertNotIn('print_voucher', send.call_args.kwargs['json'], 'by default the terminal prints its voucher')
        self.config = self.basic_config
        self.config.payment_method_ids = [(4, self.method.id)]
        self.config.xpago_print_on_terminal = True
        session = self.open_new_session()
        with patch(SEND, return_value=self.intent()) as send:
            self.method.xpago_create_charge({'amount': 10.0, 'order_uuid': 'abcdef12-3456', 'session_id': session.id})
        self.assertIs(send.call_args.kwargs['json']['print_voucher'], False)

    def test_returning_to_odoo_is_chosen_per_register(self):
        _view, send = self.create_charge()
        self.assertNotIn('return_app_id', send.call_args.kwargs['json'], 'by default the terminal does not go back')
        session = self._session_with(xpago_return_to_odoo=True)
        with patch(SEND, return_value=self.intent()) as send:
            self.method.xpago_create_charge({'amount': 10.0, 'order_uuid': 'abcdef12-3456', 'session_id': session.id})
        self.assertEqual(send.call_args.kwargs['json']['return_app_id'], 'mx.xpago.terminal')
        # Another register that shares the terminal's payment method keeps its own choice.
        other = self.basic_config.copy({'name': 'Register without return', 'xpago_return_to_odoo': False})
        self.assertTrue(self.config.xpago_return_to_odoo)
        self.assertFalse(other.xpago_return_to_odoo)

    def test_tip_from_the_till_goes_apart_and_the_terminal_does_not_ask(self):
        session = self._session_with(xpago_tip_mode='terminal')
        self.assertTrue(self.config.iface_tipproduct, 'a tip mode turns on the tip product')
        with patch(SEND, return_value=self.intent()) as send:
            self.method.xpago_create_charge({'amount': 285.0, 'tip_amount': 30.0, 'order_uuid': 'abcdef12-3456',
                                             'session_id': session.id})
        body = send.call_args.kwargs['json']
        self.assertEqual((body['amount'], body['tip_amount']), (285.0, 30.0))
        self.assertNotIn('collect_tip', body)

    def test_the_terminal_asks_for_the_tip_only_when_set(self):
        session = self._session_with(xpago_tip_mode='terminal')
        with patch(SEND, return_value=self.intent()) as send:
            self.method.xpago_create_charge({'amount': 1000.0, 'order_uuid': 'abcdef12-3456', 'session_id': session.id})
        self.assertIs(send.call_args.kwargs['json']['collect_tip'], True)
        with patch(SEND, return_value=self.intent()) as send:
            self.method.xpago_create_charge({'amount': 500.0, 'order_uuid': 'abcdef12-3456', 'session_id': session.id,
                                             'ask_tip': False})
        self.assertNotIn('collect_tip', send.call_args.kwargs['json'], 'second part of a split sale')
        self.config.xpago_tip_mode = 'cashier'
        with patch(SEND, return_value=self.intent()) as send:
            self.method.xpago_create_charge({'amount': 1000.0, 'order_uuid': 'abcdef12-3456', 'session_id': session.id})
        self.assertNotIn('collect_tip', send.call_args.kwargs['json'])

    def test_months_go_to_the_terminal(self):
        with patch(SEND, return_value=self.intent()) as send:
            self.method.xpago_create_charge({'amount': 3000.0, 'order_uuid': 'abcdef12-3456', 'terms': [6, 1, 3, 3]})
        self.assertEqual(send.call_args.kwargs['json']['installments'], [1, 3, 6])
        with patch(SEND, return_value=self.intent()) as send:
            self.method.xpago_create_charge({'amount': 3000.0, 'order_uuid': 'abcdef12-3456', 'terms': False})
        self.assertNotIn('installments', send.call_args.kwargs['json'], 'no rule: the terminal offers its plans')

    def test_tip_chosen_on_the_terminal_comes_back(self):
        view, _send = self.create_charge()
        paid = self.approved()
        paid['payment'].update({'tip_amount': 150.0, 'charged_amount': 1150.0})
        with patch(SEND, return_value=paid):
            view = self.method.xpago_charge_status(view['id'])
        self.assertEqual((view['tip_amount'], view['charged_amount']), (150.0, 1150.0))

    def test_approved_card_comes_back_to_the_order(self):
        view, _send = self.create_charge()
        with patch(SEND, return_value=self.approved()) as send:
            view = self.method.xpago_charge_status(view['id'])
        self.assertEqual(send.call_args.args, ('GET', '/v1/terminal-charges/pi-1'))
        self.assertEqual(view['state'], 'confirmed')
        payment = view['payment']
        self.assertEqual((payment['transaction_id'], payment['card_type']), ('pay-1', 'VISA CREDIT'))
        # Odoo 17 keeps the rest of the card on the receipt info of the payment.
        for text in ('VISA CREDIT •••• 4242', 'BBVA', 'A1B2C3', '123456', '3 months without interest'):
            self.assertIn(text, payment['ticket'])
        charge = self.env['pos.xpago.charge'].browse(view['id'])
        self.assertEqual((charge.terms, charge.charged_amount), (3, 150.5))

    def test_cancel_on_the_terminal(self):
        view, _send = self.create_charge()
        with patch(SEND, return_value={'id': 'pi-1', 'status': 'canceled'}) as send:
            view = self.method.xpago_cancel_charge(view['id'])
        self.assertEqual(send.call_args.args, ('POST', '/v1/terminal-charges/pi-1/cancel'))
        self.assertEqual(view['state'], 'cancelled')

    def test_card_approved_before_the_cancel_stays_paid(self):
        view, _send = self.create_charge()
        with patch(SEND, side_effect=[ValidationError('409'), self.approved()]):
            view = self.method.xpago_cancel_charge(view['id'])
        self.assertEqual(view['state'], 'confirmed')

    def test_refused_charge_tells_the_cashier(self):
        with patch(SEND, side_effect=ValidationError('terminal not found')), self.assertRaises(UserError):
            self.method.xpago_create_charge({'amount': 10})

    def test_negative_amount_is_refused(self):
        with self.assertRaises(UserError):
            self.method.xpago_create_charge({'amount': -5})

    def test_paid_charge_notifies_once(self):
        boss = self.env['res.users'].create({'name': 'Dueño', 'login': 'dueno-xpos', 'groups_id': [(4, self.env.ref('base.group_user').id)]})
        self.provider.xpago_notify_user_ids = boss
        view, _send = self.create_charge()
        with patch(SEND, return_value=self.approved()):
            self.method.xpago_charge_status(view['id'])
            self.method.xpago_charge_status(view['id'])
        messages = self.env['mail.message'].sudo().search([('notified_partner_ids', 'in', boss.partner_id.ids)])
        self.assertEqual(len(messages), 1)
        self.assertIn('VISA •••• 4242', messages.body)

    def test_disabled_account_does_not_charge(self):
        self.provider.state = 'disabled'
        with self.assertRaises(UserError):
            self.method.xpago_create_charge({'amount': 10})

    def test_deposit_account_chosen_by_the_cashier(self):
        Account = self.env['payment.xpago.bank.account']
        fiscal = Account.create({'provider_id': self.provider.id, 'xpago_id': 'acc-fiscal', 'name': 'Fiscal'})
        with patch(SEND, return_value=self.intent()) as send:
            self.method.xpago_create_charge({'amount': 10, 'bank_account_id': fiscal.id})
        self.assertNotIn('deposit_account_id', send.call_args.kwargs['json'], 'the cashier may not choose')
        self.method.xpago_choose_account = True
        with patch(SEND, return_value=self.intent()) as send:
            view = self.method.xpago_create_charge({'amount': 10, 'bank_account_id': fiscal.id})
        self.assertEqual(send.call_args.kwargs['json']['deposit_account_id'], 'acc-fiscal')
        self.assertEqual(self.env['pos.xpago.charge'].browse(view['id']).bank_account_id, fiscal)

    def paid_charge(self):
        view, _send = self.create_charge()
        with patch(SEND, return_value=self.approved()):
            self.method.xpago_charge_status(view['id'])
        return self.env['pos.xpago.charge'].browse(view['id'])

    def test_paid_charge_without_order_is_found(self):
        charge = self.paid_charge()
        Charge = self.env['pos.xpago.charge']
        self.assertTrue(charge.without_sale)
        self.assertNotIn(charge, Charge.search([('without_sale', '=', True)]), 'still on the cashier screen')
        self.env.cr.execute("UPDATE pos_xpago_charge SET create_date = create_date - interval '30 minutes' WHERE id = %s", [charge.id])
        charge.invalidate_recordset()
        self.assertIn(charge, Charge.search([('without_sale', '=', True)]))

    def test_reconciliation_matches_fees_and_flags_problems(self):
        charge = self.paid_charge()
        payments = {'data': [
            {'id': 'pay-1', 'terminal_charge_id': 'pi-1', 'amount': 150.5, 'charged_amount': 150.5, 'fee_percent': 2.99,
             'status': 'paid', 'created_at': '2026-11-02T18:00:00.000Z', 'operation_code': '123456',
             'card': {'brand': 'VISA', 'last4': '4242', 'funding': 'DEBIT'}},
            {'id': 'pay-9', 'amount': 500.0, 'fee_percent': 2.99, 'status': 'paid', 'created_at': '2026-11-02T19:00:00.000Z'},
        ], 'next_cursor': None}
        deposits = {'data': [
            {'id': 'po-0', 'status': 'returned', 'tracking_key': 'OLD'},
            {'id': 'po-1', 'status': 'paid', 'tracking_key': 'CMPG2026110300001', 'paid_at': '2026-11-03T15:01:00.000Z'},
        ], 'next_cursor': None}
        deposit_lines = {
            'po-0': {'data': [{'type': 'payment', 'payment_id': 'pay-1', 'net': 145.0, 'fee': 4.5, 'tax': 0.72}]},
            'po-1': {'data': [{'type': 'payment', 'payment_id': 'pay-1', 'amount': 150.5, 'fee': 3.9, 'tax': 0.62,
                               'net': 145.98}, {'type': 'balance_recovery', 'net': -20}]},
        }
        calls = []

        def answer(method, endpoint, **kwargs):
            calls.append((endpoint, kwargs.get('params')))
            if endpoint == '/v1/payments':
                return payments
            if endpoint == '/v1/deposits':
                return deposits
            return deposit_lines[endpoint.split('/')[3]]

        wizard = self.env['pos.xpago.reconcile'].create({'provider_id': self.provider.id})
        with patch(SEND, side_effect=answer):
            wizard.action_reconcile()
        self.assertEqual(calls[0][0], '/v1/payments')
        self.assertEqual(calls[0][1]['status'], ['paid', 'refunded'])
        self.assertEqual([c[0] for c in calls[1:]], ['/v1/deposits', '/v1/deposits/po-0/lines', '/v1/deposits/po-1/lines'])
        lines = {line.operation_code or line.xpago_amount: line for line in wizard.line_ids}
        ok = lines['123456']
        self.assertEqual((ok.status, ok.charge_id), ('ok', charge))
        # The paid deposit wins over the returned attempt, and its real fee over the one estimated from the rate.
        self.assertEqual((ok.deposit_status, ok.deposit_tracking_key, ok.net_amount, ok.fee_amount, ok.fee_vat),
                         ('paid', 'CMPG2026110300001', 145.98, 3.9, 0.62))
        self.assertTrue(ok.deposit_date)
        self.assertEqual(lines[500.0].deposit_status, 'waiting_minimum', 'paid, in no deposit yet and under the minimum')
        # The transfer that paid it, with every sale it paid; the waiting sales of the account apart.
        self.assertEqual((ok.deposit_id.tracking_key, ok.deposit_id.status, ok.deposit_id.sales_count), ('CMPG2026110300001', 'paid', 1))
        self.assertEqual(wizard.deposit_ids.mapped('status'), ['paid', 'waiting_minimum'])
        self.assertEqual(lines[500.0].deposit_id.net_amount, 482.66)
        self.assertEqual(ok.deposit_id.display_name, 'CMPG2026110300001')
        self.assertEqual(lines[500.0].deposit_id.with_context(lang='en_US').display_name, 'Gathering the $1,000 minimum')
        self.assertEqual(lines[500.0].status, 'xpago_only')
        self.assertEqual(lines[500.0].net_amount, 482.66, 'not deposited yet: estimated from the rate')
        self.assertEqual((ok.card, ok.card_funding), ('VISA 4242', 'debit'))
        self.assertFalse(lines[500.0].card_funding, 'XPago did not say the kind of card')

    def test_reconciliation_runs_without_deposits(self):
        """An XPago that does not know deposits yet: the reconciliation still runs, with the fee from the rate."""
        self.paid_charge()
        payments = {'data': [{'id': 'pay-1', 'terminal_charge_id': 'pi-1', 'amount': 150.5, 'charged_amount': 150.5,
                              'fee_percent': 2.99, 'status': 'paid', 'created_at': '2026-11-02T18:00:00.000Z',
                              'operation_code': '123456'}], 'next_cursor': None}

        def answer(method, endpoint, **kwargs):
            if endpoint == '/v1/payments':
                return payments
            raise ValidationError('not_found')

        wizard = self.env['pos.xpago.reconcile'].create({'provider_id': self.provider.id})
        with patch(SEND, side_effect=answer):
            wizard.action_reconcile()
        line = wizard.line_ids
        self.assertEqual((line.fee_amount, line.fee_vat, line.deposit_status), (4.5, 0.72, 'waiting_minimum'))
        self.assertEqual(line.net_amount, 145.28)

    def test_waiting_sales_over_the_minimum_go_in_the_next_deposit(self):
        payments = {'data': [
            {'id': 'pay-%d' % n, 'amount': 600.0, 'charged_amount': 600.0, 'fee_percent': 2.99, 'status': 'paid',
             'created_at': '2026-11-02T18:00:00.000Z'} for n in (1, 2)], 'next_cursor': None}

        def answer(method, endpoint, **kwargs):
            if endpoint == '/v1/payments':
                return payments
            return {'data': [], 'next_cursor': None}

        wizard = self.env['pos.xpago.reconcile'].create({'provider_id': self.provider.id})
        with patch(SEND, side_effect=answer):
            action = wizard.action_deposits()
        self.assertEqual(action['res_model'], 'pos.xpago.reconcile.deposit')
        self.assertEqual(set(wizard.line_ids.mapped('deposit_status')), {'pending'}, '2 × 579.19 is over the minimum')
        self.assertEqual((wizard.deposit_ids.status, wizard.deposit_ids.sales_count, wizard.deposit_ids.net_amount),
                         ('pending', 2, 1158.38))

    def test_reconciliation_matches_a_payment_taken_on_the_terminal(self):
        """The customer paid straight on the terminal and the cashier tied that payment to the sale: it matches."""
        charge = self.paid_charge()
        charge.sudo().write({'payment_id': 'pay-7'})
        payments = {'data': [{'id': 'pay-7', 'amount': charge.amount, 'charged_amount': charge.amount, 'fee_percent': 2.99,
                              'status': 'paid', 'created_at': '2026-11-02T18:00:00.000Z', 'operation_code': '777'}],
                    'next_cursor': None}

        def answer(method, endpoint, **kwargs):
            if endpoint == '/v1/payments':
                return payments
            raise ValidationError('not_found')

        wizard = self.env['pos.xpago.reconcile'].create({'provider_id': self.provider.id})
        with patch(SEND, side_effect=answer):
            wizard.action_reconcile()
        self.assertEqual(wizard.line_ids.mapped('status'), ['ok'])
        self.assertEqual((wizard.line_ids.charge_id, wizard.line_ids.source), (charge, 'pos'))

    def test_terminal_fields_reach_the_point_of_sale(self):
        self.config = self.basic_config
        self.config.write({'payment_method_ids': [(4, self.method.id)]})
        self.open_new_session()
        Account = self.env['payment.xpago.bank.account']
        account = Account.create({'provider_id': self.provider.id, 'xpago_id': 'acc-pos', 'name': 'Caja'})
        Account.create({'provider_id': self.provider.id, 'xpago_id': 'acc-old', 'name': 'Vieja', 'active': False})
        data = self.pos_session.load_pos_data()
        method = next(m for m in data['pos.payment.method'] if m['id'] == self.method.id)
        self.assertIn('xpago_choose_account', method)
        self.assertEqual([a['id'] for a in data['payment.xpago.bank.account']], account.ids)

    def test_paid_order_keeps_the_card(self):
        self.config = self.basic_config
        self.config.write({'payment_method_ids': [(4, self.method.id)]})
        self.open_new_session()
        product = self.create_product('Anillo', self.categ_basic, 150.5)
        charge = self.paid_charge()
        data = self.create_ui_order_data([(product, 1)], payments=[(self.method, 150.5)])
        data['data']['statement_ids'][0][2].update(charge._xpago_payment_values())
        order = self.env['pos.order'].browse(self.env['pos.order'].create_from_ui([data])[0]['id'])
        self.assertEqual(order.payment_ids.transaction_id, 'pay-1')
        self.assertIn('•••• 4242', order.payment_ids.ticket)
        self.assertEqual((charge.sale_order_id, charge.without_sale), (order, False))

    def test_reviewed_row_leaves_the_rows_to_review(self):
        """A sale only in Odoo (the card payment was cancelled in XPago): someone checks it and marks it reviewed with
        a note; the next reconciliation keeps the mark, and removing it brings the sale back to review."""
        charge = self.paid_charge()
        nothing = {'data': [], 'next_cursor': None}
        manager = self.env['res.users'].create({
            'name': 'Encargada', 'login': 'encargada_conciliacion',
            'groups_id': [(4, self.env.ref('base.group_user').id), (4, self.env.ref('point_of_sale.group_pos_manager').id)]})

        def reconcile():
            wizard = self.env['pos.xpago.reconcile'].with_user(manager).create({'provider_id': self.provider.id})
            with patch(SEND, return_value=nothing):
                action = wizard.action_reconcile()
            self.assertIn('form', action['view_mode'], 'each row opens')
            return wizard.line_ids

        line = reconcile()
        Line = self.env['pos.xpago.reconcile.line'].with_user(manager)
        to_review = [('reconcile_id', '=', line.reconcile_id.id), ('status', '!=', 'ok'), ('review_id', '=', False)]
        self.assertEqual((line.status, line.charge_id, line.review_key), ('odoo_only', charge, f'charge:{charge.id}'))
        self.assertEqual(Line.search(to_review), line)

        action = line.action_mark_reviewed()
        wizard = self.env[action['res_model']].with_user(manager).with_context(action['context']).create({'note': '  Pagó en efectivo  '})
        wizard.action_confirm()
        self.assertEqual((line.review_note, line.review_user_id), ('Pagó en efectivo', manager))
        self.assertFalse(Line.search(to_review))

        again = reconcile()
        self.assertEqual(again.review_id, line.review_id, 'the mark stays in the next reconciliation')
        self.assertFalse(Line.search([('reconcile_id', '=', again.reconcile_id.id)] + to_review[1:]))

        again.action_unmark_reviewed()
        self.assertFalse(self.env['pos.xpago.reconcile.review'].search([('key', '=', f'charge:{charge.id}')]))
        self.assertEqual(reconcile().mapped('review_id'), self.env['pos.xpago.reconcile.review'])

        # The manager can open the XPago provider from a row: the form never asks for the key, which only admins see.
        arch = self.env['payment.provider'].with_user(manager).get_views([(False, 'form')])['views']['form']['arch']
        self.assertNotIn('name="xpago_api_key"', arch)
        self.assertIn('xpago_has_key', arch)

    def test_card_voucher_in_the_receipt_settings(self):
        config = self.env['pos.config'].create({'name': 'Caja voucher'})
        self.assertTrue(config.xpago_voucher_on_receipt, 'on by default')
        self.assertTrue(config.xpago_voucher_signature)
        self.assertFalse(config.xpago_voucher_merchant)
        self.assertIn('pagaré', config.xpago_voucher_credit_text)
        self.assertIn('Autorizo que se cargue a mi cuenta', config.xpago_voucher_debit_text)
        settings = self.env['res.config.settings'].create({'pos_config_id': config.id})
        self.assertTrue(settings.pos_xpago_voucher_on_receipt)
        settings.write({'pos_xpago_voucher_merchant': '1234567', 'pos_xpago_voucher_signature': False,
                        'pos_xpago_voucher_debit_text': 'Débito'})
        settings.execute()
        self.assertEqual((config.xpago_voucher_merchant, config.xpago_voucher_signature, config.xpago_voucher_debit_text),
                         ('1234567', False, 'Débito'))

    def test_card_voucher_reaches_the_receipt(self):
        self.config = self.basic_config
        self.config.write({'payment_method_ids': [(4, self.method.id)], 'xpago_voucher_merchant': '7654321'})
        self.open_new_session()
        data = self.pos_session.load_pos_data()
        self.assertEqual((data['pos.config']['xpago_voucher_on_receipt'], data['pos.config']['xpago_voucher_merchant']),
                         (True, '7654321'))
        product = self.create_product('Anillo', self.categ_basic, 150.5)
        charge = self.paid_charge()
        values = charge._xpago_payment_values()
        self.assertEqual(
            (values['xpago_card_brand'], values['xpago_card_no'], values['xpago_issuer_bank'], values['xpago_authorization'],
             values['xpago_reference'], values['xpago_entry_mode'], values['xpago_terms']),
            ('VISA', '4242', 'BBVA', 'A1B2C3', '123456', 'CHIP', 3))
        ui_order = self.create_ui_order_data([(product, 1)], payments=[(self.method, 150.5)])
        ui_order['data']['statement_ids'][0][2].update(values)
        order = self.env['pos.order'].browse(self.env['pos.order'].create_from_ui([ui_order])[0]['id'])
        payment = order.payment_ids
        self.assertEqual((payment.xpago_card_no, payment.xpago_authorization, payment.xpago_reference, payment.xpago_terms),
                         ('4242', 'A1B2C3', '123456', 3))
        # A receipt printed again (orders list) reads the card back.
        exported = order.export_for_ui()[0]['statement_ids'][0][2]
        self.assertEqual((exported['xpago_card_brand'], exported['xpago_issuer_bank'], exported['xpago_entry_mode']),
                         ('VISA', 'BBVA', 'CHIP'))

    def refund_order(self, charge):
        """A paid sale with the charge's card payment, ready to be refunded."""
        self.basic_config.open_ui()
        order = self.env['pos.order'].create({
            'session_id': self.basic_config.current_session_id.id, 'amount_tax': 0, 'amount_total': charge.amount,
            'amount_paid': 0, 'amount_return': 0, 'lines': [],
        })
        order.add_payment({'amount': charge.amount, 'payment_method_id': self.method.id, 'pos_order_id': order.id,
                           'payment_status': 'done', **charge._xpago_payment_values()})
        return order

    def test_refund_order_gives_the_card_payment_back(self):
        self.basic_config.payment_method_ids |= self.method
        charge = self.paid_charge()
        order = self.refund_order(charge)
        with patch(SEND, return_value={'id': 'pi-1', 'status': 'refunded'}) as send:
            result = self.method.xpago_refund_charge({'amount': -150.5, 'refunded_order_ids': order.ids})
        self.assertEqual(send.call_args.args, ('POST', '/v1/terminal-charges/pi-1/refund'))
        self.assertEqual((charge.state, result['payment']['xpago_card_no']), ('refunded', '4242'))

    def test_refund_is_in_full_only(self):
        self.basic_config.payment_method_ids |= self.method
        charge = self.paid_charge()
        order = self.refund_order(charge)
        with patch(SEND) as send, self.assertRaises(UserError):
            self.method.xpago_refund_charge({'amount': -50, 'refunded_order_ids': order.ids})
        send.assert_not_called()
        self.assertEqual(charge.state, 'confirmed')

    def test_refund_after_the_day_tells_the_cashier(self):
        self.basic_config.payment_method_ids |= self.method
        charge = self.paid_charge()
        order = self.refund_order(charge)
        with patch(SEND, side_effect=ValidationError('The refund window expired.')), self.assertRaises(UserError):
            self.method.xpago_refund_charge({'amount': -150.5, 'refunded_order_ids': order.ids})
        self.assertEqual(charge.state, 'confirmed')

    def test_refund_the_fee_does_not_cover_waits_on_the_terminal(self):
        self.basic_config.payment_method_ids |= self.method
        charge = self.paid_charge()
        order = self.refund_order(charge)
        refused = ValidationError('The fee is not covered.')
        refused.xpago_code = 'refund_fee_not_covered'

        def processor(method, endpoint, **kwargs):
            if method == 'POST':
                raise refused
            return self.approved()
        with patch(SEND, side_effect=processor):
            result = self.method.xpago_refund_charge({'amount': -150.5, 'refunded_order_ids': order.ids})
        self.assertTrue(result['wait_on_terminal'])
        self.assertEqual((result['charge_id'], charge.state), (charge.id, 'confirmed'))
        with patch(SEND, return_value=self.approved()):
            self.assertEqual(self.method.xpago_refund_status({'charge_id': charge.id}), {'state': 'confirmed'})
        with patch(SEND, return_value={**self.approved(), 'status': 'refunded'}):
            status = self.method.xpago_refund_status({'charge_id': charge.id})
        self.assertEqual((status['state'], status['payment']['xpago_card_no'], charge.state), ('refunded', '4242', 'refunded'))

    def test_other_refusals_still_tell_the_cashier(self):
        self.basic_config.payment_method_ids |= self.method
        charge = self.paid_charge()
        order = self.refund_order(charge)
        declined = ValidationError('The bank did not accept the refund.')
        declined.xpago_code = 'refund_declined'

        def processor(method, endpoint, **kwargs):
            if method == 'POST':
                raise declined
            return self.approved()
        with patch(SEND, side_effect=processor), self.assertRaises(UserError):
            self.method.xpago_refund_charge({'amount': -150.5, 'refunded_order_ids': order.ids})
        self.assertEqual(charge.state, 'confirmed')

    def test_refund_made_on_the_terminal_links_to_one_refund_order(self):
        self.basic_config.payment_method_ids |= self.method
        charge = self.paid_charge()
        order = self.refund_order(charge)
        with patch(SEND, return_value={**self.approved(), 'status': 'refunded'}):
            self.env['pos.xpago.charge'].sudo()._xpago_cron_refresh()
        self.assertEqual(charge.state, 'refunded', 'the scheduled action reads the paid charges of the day')
        with patch(SEND) as send:
            result = self.method.xpago_refund_charge({'amount': -150.5, 'refunded_order_ids': order.ids})
        send.assert_not_called()
        self.assertEqual((result['state'], result['payment']['xpago_card_no']), ('refunded', '4242'))
        self.env['pos.payment'].create({
            'pos_order_id': order.id, 'payment_method_id': self.method.id, 'amount': -150.5,
            'transaction_id': charge.payment_id})
        with patch(SEND), self.assertRaises(UserError):
            self.method.xpago_refund_charge({'amount': -150.5, 'refunded_order_ids': order.ids})

    def test_refund_refusals_in_words_the_cashier_acts_on(self):
        class Answer:
            def __init__(self, body):
                self.body = body

            def json(self):
                return self.body
        refusal = self.provider._xpago_known_refusal(Answer({'error': {
            'code': 'refund_fee_not_covered', 'details': {'required': 3.48, 'missing': 2.28}}}))
        self.assertIn('3.48', refusal)
        self.assertIn('2.28', refusal)
        self.assertEqual(self.provider._xpago_error_code(Answer({'error': {'code': 'refund_declined'}})), 'refund_declined')
        self.assertIsNone(self.provider._xpago_known_refusal(Answer({'error': {'code': 'not_found'}})))

    def test_back_office_refund(self):
        charge = self.paid_charge()
        with patch(SEND, return_value={'id': 'pi-1', 'status': 'refunded'}) as send:
            charge.action_xpago_refund()
        self.assertEqual(send.call_args.args, ('POST', '/v1/terminal-charges/pi-1/refund'))
        self.assertEqual(charge.state, 'refunded')
        self.assertFalse(charge.without_sale, 'a refunded charge is not a missing sale')

    def test_settings_ask_to_connect_a_terminal_account_without_xpago_key(self):
        settings = self.env['res.config.settings'].create({'pos_config_id': self.basic_config.id})
        self.assertFalse(settings.xpago_needs_connect)
        self.provider.state = 'disabled'
        self.env.cr.execute("UPDATE payment_provider SET xpago_api_key = 'old-processor-key' WHERE id = %s", [self.provider.id])
        self.provider.invalidate_recordset()
        settings = self.env['res.config.settings'].create({'pos_config_id': self.basic_config.id})
        self.assertTrue(settings.xpago_needs_connect, 'the terminal uses it even if it is disabled online')
        self.assertEqual(settings.action_xpago_connect()['type'], 'ir.actions.act_url')

    def test_cashier_chooses_the_months(self):
        """«The cashier chooses the months»: set per register in the settings, with the months of the account; the
        one plan the cashier picks goes alone to the terminal, so it offers the customer nothing to choose."""
        settings = self.env['res.config.settings'].create({'pos_config_id': self.basic_config.id})
        self.assertFalse(settings.pos_xpago_cashier_terms)
        self.assertEqual(settings.pos_xpago_terms_offered, '3, 6, 9, 12')
        settings.write({'pos_xpago_cashier_terms': True, 'pos_xpago_terms_offered': '3, 6'})
        settings.execute()
        self.assertTrue(self.basic_config.xpago_cashier_terms)
        with self.assertRaises(ValidationError):
            self.basic_config.xpago_terms_offered = '3, seis'
        with patch(SEND, return_value=self.intent()) as send:
            self.method.xpago_create_charge({'amount': 600.0, 'order_uuid': 'abcdef12-3456', 'terms': [6]})
        self.assertEqual(send.call_args.kwargs['json']['installments'], [6])
        charge = self.env['pos.xpago.charge'].sudo().search([], order='id desc', limit=1)
        charge.terms = 6
        self.assertEqual(charge._xpago_payment_values()['xpago_terms'], 6, 'the months go to the payment and its voucher')

    # «Force done» asks XPago first: a charge cancelled on the terminal never closes a sale as paid.

    def force_check(self, status_answer, amount=150.5, uuid='abcdef12-3456'):
        self.create_charge()
        with patch(SEND, return_value=status_answer):
            return self.method.xpago_force_check({'order_uuid': uuid, 'amount': amount})

    def test_force_done_cancelled_on_the_terminal_is_not_paid(self):
        self.assertEqual(self.force_check(self.intent('canceled'))['state'], 'cancelled')

    def test_force_done_still_waiting(self):
        self.assertEqual(self.force_check(self.intent())['state'], 'pending')

    def test_force_done_without_a_charge_of_this_sale(self):
        self.assertEqual(self.force_check(self.approved(), uuid='other-uuid')['state'], 'none')

    def test_force_done_approved_gives_the_card(self):
        view = self.force_check(self.approved())
        self.assertEqual(view['state'], 'confirmed')
        self.assertEqual((view['payment']['transaction_id'], view['payment']['xpago_card_no']), ('pay-1', '4242'))

    def test_force_done_approved_charge_of_another_amount(self):
        self.assertEqual(self.force_check(self.approved(), amount=999.0)['state'], 'unmatched')

    def test_retry_takes_the_approved_charge_of_the_sale(self):
        """«Retry» after the register gave up on a card approved after all (LAMUR 20-nov, $990): the approved charge pays
        the sale and nothing goes to the terminal again; once a payment uses it, «Retry» charges anew."""
        self.force_check(self.approved())
        with patch(SEND) as send:
            view = self.method.xpago_create_charge({'amount': 150.5, 'order_uuid': 'abcdef12-3456'})
        send.assert_not_called()
        self.assertEqual((view['state'], view['payment']['transaction_id']), ('confirmed', 'pay-1'))
        with patch(SEND, return_value=self.intent()) as send:
            self.method.xpago_create_charge({'amount': 99.0, 'order_uuid': 'abcdef12-3456'})
        self.assertEqual([c.args[1] for c in send.call_args_list if c.args[0] == 'POST'], ['/v1/terminal-charges'])

    def test_second_card_of_the_same_amount_is_a_new_charge(self):
        """Two cards of the same amount in one sale (LAMUR 24-nov: $1 + $1): the sale is not saved yet, so Odoo sees no
        payment using the first card. The register says which payments its other lines hold; the second card goes to
        the terminal as a charge of its own instead of getting the first card's approved charge back (one voucher
        printed twice, the second card never charged)."""
        self.force_check(self.approved())
        with patch(SEND, return_value=dict(self.intent(), id='pi-2')) as send:
            view = self.method.xpago_create_charge({'amount': 150.5, 'order_uuid': 'abcdef12-3456',
                                                    'taken_payment_ids': ['pay-1']})
        self.assertIn(('POST', '/v1/terminal-charges'), [c.args for c in send.call_args_list])
        self.assertEqual((view['state'], view['xpago_id']), ('pending', 'pi-2'))
        with patch(SEND, return_value=self.approved()):
            forced = self.method.xpago_force_check({'order_uuid': 'abcdef12-3456', 'amount': 150.5,
                                                    'taken_payment_ids': ['pay-1']})
        self.assertNotEqual(forced.get('payment', {}).get('transaction_id'), 'pay-1',
                            '«Force done» on the second card never hands over the first card')

    def test_months_by_amount_bound_the_terminal(self):
        """«Months without interest by amount» of the provider bound the terminal as they bound the online checkout
        (E2E 23-nov: a $150 charge went out with every plan of the account)."""
        self.provider.xpago_installment_rule_ids = [(0, 0, {'min_amount': 1000, 'terms': '3, 6'})]
        with patch(SEND, return_value=self.intent()) as send:
            self.method.xpago_create_charge({'amount': 150.5, 'order_uuid': 'months-1'})
        self.assertEqual(send.call_args.kwargs['json']['installments'], [1])
        with patch(SEND, return_value=dict(self.intent(), id='pi-2')) as send:
            self.method.xpago_create_charge({'amount': 2000.0, 'order_uuid': 'months-2', 'terms': [6]})
        self.assertEqual(send.call_args.kwargs['json']['installments'], [6])

    def test_retry_after_reload_never_charges_twice(self):
        """The register reloaded while waiting and the card was approved after (E2E 22-nov): Odoo still has the charge
        as waiting. «Retry» asks XPago first and takes the approved charge; nothing new goes to the terminal."""
        self.create_charge()
        with patch(SEND, return_value=self.approved()) as send:
            view = self.method.xpago_create_charge({'amount': 150.5, 'order_uuid': 'abcdef12-3456'})
        self.assertNotIn('/v1/terminal-charges', [c.args[1] for c in send.call_args_list if c.args[0] == 'POST'])
        self.assertEqual((view['state'], view['payment']['transaction_id']), ('confirmed', 'pay-1'))

    def test_retry_cancels_the_charge_still_waiting(self):
        """A charge of the sale still waiting on the terminal is cancelled before the new one: never two alive."""
        first, _send = self.create_charge()
        answers = [self.intent(), {'data': []}, self.intent('canceled'), {'data': []}, dict(self.intent(), id='pi-2')]
        with patch(SEND, side_effect=answers) as send:
            view = self.method.xpago_create_charge({'amount': 150.5, 'order_uuid': 'abcdef12-3456'})
        posts = [c.args[1] for c in send.call_args_list if c.args[0] == 'POST']
        self.assertEqual(posts, ['/v1/terminal-charges/pi-1/cancel', '/v1/terminal-charges'])
        self.assertEqual(self.env['pos.xpago.charge'].browse(first['id']).state, 'cancelled')
        self.assertNotEqual(view['id'], first['id'])

    def test_cancel_after_reload_cancels_on_the_terminal(self):
        """«Cancel» on a line the reloaded register no longer follows still cancels the charge on the terminal."""
        first, _send = self.create_charge()
        with patch(SEND, side_effect=[self.intent(), {'data': []}, self.intent('canceled')]):
            result = self.method.xpago_cancel_order_charges({'order_uuid': 'abcdef12-3456', 'amount': 150.5})
        self.assertEqual(result['state'], 'cancelled')
        self.assertEqual(self.env['pos.xpago.charge'].browse(first['id']).state, 'cancelled')

    # Without a card in the time of the payment method, the charge is cancelled; a card paid at the end is not.

    def _age(self, seconds):
        charge = self.env['pos.xpago.charge'].search([('payment_method_id', '=', self.method.id)], order='id desc', limit=1)
        self.env.cr.execute("UPDATE pos_xpago_charge SET create_date = now() at time zone 'UTC' - interval '%s seconds' WHERE id = %s",
                            [seconds, charge.id])
        charge.invalidate_recordset()
        return charge

    def test_timeout_default_and_loaded_in_the_register(self):
        self.assertEqual(self.method.xpago_card_timeout, 120)
        session = self._session_with()
        self.assertIn('xpago_card_timeout', session._loader_params_pos_payment_method()['search_params']['fields'])

    def test_timeout_cancels_the_charge(self):
        view, _send = self.create_charge()
        with patch(SEND, side_effect=[self.intent(), {'data': []}, self.intent('canceled')]) as send:
            result = self.method.xpago_timeout_charge(view['id'])
        self.assertEqual(send.call_args_list[-1].args, ('POST', '/v1/terminal-charges/pi-1/cancel'))
        self.assertEqual((result['state'], result['timed_out']), ('cancelled', True))

    def test_timeout_never_cancels_a_card_paid_at_the_last_second(self):
        view, _send = self.create_charge()
        with patch(SEND, return_value=self.approved()) as send:
            result = self.method.xpago_timeout_charge(view['id'])
        self.assertNotIn(('POST', '/v1/terminal-charges/pi-1/cancel'), [c.args for c in send.call_args_list])
        self.assertEqual(result['state'], 'confirmed')
        self.assertFalse(result['timed_out'])

    def test_scheduled_action_cancels_only_late_charges(self):
        self.create_charge()
        charge = self._age(30)
        with patch(SEND, return_value=self.intent()) as send:
            self.env['pos.xpago.charge'].sudo()._xpago_cron_refresh()
        self.assertNotIn(('POST', '/v1/terminal-charges/pi-1/cancel'), [c.args for c in send.call_args_list])
        self.assertEqual(charge.state, 'pending')
        self._age(200)
        with patch(SEND, side_effect=lambda method, endpoint, **kw: self.intent('canceled') if endpoint.endswith('/cancel') else self.intent()):
            self.env['pos.xpago.charge'].sudo()._xpago_cron_refresh()
        self.assertEqual((charge.state, charge.timed_out), ('cancelled', True))

    def test_timeout_zero_waits_for_the_terminal(self):
        self.method.xpago_card_timeout = 0
        self.create_charge()
        charge = self._age(5000)
        with patch(SEND, return_value=self.intent()) as send:
            self.env['pos.xpago.charge'].sudo()._xpago_cron_refresh()
        self.assertNotIn(('POST', '/v1/terminal-charges/pi-1/cancel'), [c.args for c in send.call_args_list])
        self.assertEqual(charge.state, 'pending')

    # A foreign card goes through another acquirer and the processor does not tie its payment to the charge (LAMUR
    # 20-nov, $990): the terminal the payment names says which charge it paid.

    def loose(self, amount=150.5, serial='N950-0001', **extra):
        charge = self.env['pos.xpago.charge'].search([('payment_method_id', '=', self.method.id)], order='id desc', limit=1)
        return {'id': 'pay-loose', 'operation_code': '75971794205', 'status': 'paid', 'channel': 'other',
                'card_present': True, 'amount': amount, 'charged_amount': amount, 'tip_amount': 0, 'installments': 1,
                'created_at': (charge.create_date + timedelta(seconds=40)).isoformat() + 'Z', 'terminal_serial': serial,
                'authorization_code': '06523D', 'card': {'last4': '1065', 'brand': 'UNKNOWN', 'funding': 'CREDIT'},
                **extra}

    def test_notice_of_a_loose_payment_pays_the_charge_of_its_terminal(self):
        self.create_charge()
        charge = self._age(60)
        with patch(SEND, return_value=self.loose()) as send:
            self.provider._xpago_handle_notice({'object': {'kind': 'payment', 'id': 'pay-loose'}})
        self.assertEqual(send.call_args.args, ('GET', '/v1/payments/pay-loose'))
        self.assertEqual((charge.state, charge.payment_id, charge.authorization_code, charge.card_no),
                         ('confirmed', 'pay-loose', '06523D', '1065'))

    def test_a_loose_payment_pays_even_a_charge_cancelled_for_lack_of_card(self):
        view, _send = self.create_charge()
        charge = self._age(60)
        charge.sudo().write({'state': 'cancelled', 'timed_out': True})
        with patch(SEND, return_value=self.loose()):
            self.provider._xpago_handle_notice({'object': {'kind': 'payment', 'id': 'pay-loose'}})
        self.assertEqual((charge.state, charge.timed_out), ('confirmed', False))
        with patch(SEND) as send:
            again = self.method.xpago_create_charge({'amount': 150.5, 'order_uuid': 'abcdef12-3456'})
        send.assert_not_called()
        self.assertEqual(again['id'], view['id'], '«Retry» closes the sale with it')

    def test_a_loose_payment_of_another_terminal_amount_or_tied_elsewhere_pays_nothing(self):
        self.create_charge()
        charge = self._age(60)
        for payment in (self.loose(serial='OTRA-0002'), self.loose(amount=99.0),
                        self.loose(terminal_charge_id='pi-9'), self.loose(status='refunded'), self.loose(card_present=False)):
            with patch(SEND, return_value=payment):
                self.provider._xpago_handle_notice({'object': {'kind': 'payment', 'id': 'pay-loose'}})
            self.assertEqual(charge.state, 'pending')

    def test_a_loose_payment_belongs_to_the_charge_sent_last_to_the_terminal(self):
        self.create_charge()
        first = self._age(120)
        self.create_charge()
        second = self._age(60)
        with patch(SEND, return_value=self.loose()):
            self.provider._xpago_handle_notice({'object': {'kind': 'payment', 'id': 'pay-loose'}})
        self.assertEqual((first.state, second.state), ('pending', 'confirmed'))

    def test_timeout_finds_the_loose_payment_instead_of_cancelling(self):
        view, _send = self.create_charge()
        charge = self._age(60)
        with patch(SEND, side_effect=[self.intent(), {'data': [self.loose()]}]) as send:
            result = self.method.xpago_timeout_charge(view['id'])
        self.assertEqual(send.call_args.args, ('GET', '/v1/payments'))
        self.assertEqual(send.call_args.kwargs['params']['status'], ['paid'])
        self.assertEqual((result['state'], result['timed_out'], charge.payment_id), ('confirmed', False, 'pay-loose'))

    # The cashier typed the amount on the terminal, then pressed Card on the register (LAMUR 29-nov, $2,750): the
    # terminal's payment came before any charge. The cashier is asked; it is never taken alone.

    def typed(self, amount=150.5, serial='N950-0001', ago=120, before=None, **extra):
        """A card payment taken on the terminal on its own, ``ago`` seconds before now (or ``before`` seconds before
        the last charge)."""
        if before is not None:
            charge = self.env['pos.xpago.charge'].search([('payment_method_id', '=', self.method.id)], order='id desc', limit=1)
            created = charge.create_date - timedelta(seconds=before)
        else:
            created = fields.Datetime.now() - timedelta(seconds=ago)
        return {'id': 'pay-typed', 'operation_code': '70241368422', 'status': 'paid', 'channel': 'other',
                'card_present': True, 'amount': amount, 'charged_amount': amount, 'tip_amount': 0, 'installments': 1,
                'created_at': created.isoformat() + 'Z', 'terminal_serial': serial, 'authorization_code': '866814',
                'card': {'last4': '3299', 'brand': 'MASTERCARD', 'funding': 'DEBIT'}, **extra}

    def _sent(self, seconds_ago):
        """The last charge was sent that long before the real time (a test's transaction started earlier)."""
        charge = self.env['pos.xpago.charge'].search([('payment_method_id', '=', self.method.id)], order='id desc', limit=1)
        self.env.cr.execute("UPDATE pos_xpago_charge SET create_date = %s WHERE id = %s",
                            [fields.Datetime.now() - timedelta(seconds=seconds_ago), charge.id])
        charge.invalidate_recordset()
        return charge

    def test_a_payment_typed_on_the_terminal_is_offered_before_charging(self):
        with patch(SEND, return_value={'data': [self.typed()]}) as send:
            view = self.method.xpago_create_charge({'amount': 150.5, 'order_uuid': 'abcdef12-3456'})
        self.assertEqual(send.call_args.args, ('GET', '/v1/payments'))
        self.assertNotIn('POST', [c.args[0] for c in send.call_args_list], 'nothing goes to the terminal yet')
        self.assertEqual(view['state'], 'offer')
        self.assertEqual((view['offer']['payment_id'], view['offer']['card_no'], view['offer']['amount']),
                         ('pay-typed', '3299', 150.5))
        self.assertFalse(self.env['pos.xpago.charge'].search([('payment_method_id', '=', self.method.id)]))
        # «Yes, it is this sale's»: a paid charge records it and the card is not asked for again.
        with patch(SEND, return_value=self.typed()) as send:
            paid = self.method.xpago_take_terminal_payment(
                {'payment_id': 'pay-typed', 'order_uuid': 'abcdef12-3456', 'amount': 150.5})
        self.assertEqual([c.args for c in send.call_args_list], [('GET', '/v1/payments/pay-typed')])
        self.assertEqual((paid['state'], paid['payment']['transaction_id'], paid['payment']['xpago_card_no']),
                         ('confirmed', 'pay-typed', '3299'))
        charge = self.env['pos.xpago.charge'].browse(paid['id'])
        self.assertTrue(charge.loose_payment)
        self.assertEqual(charge.order_uuid, 'abcdef12-3456')
        # Taken once: another sale cannot take it again.
        with patch(SEND, return_value=self.typed()), self.assertRaises(UserError):
            self.method.xpago_take_terminal_payment({'payment_id': 'pay-typed', 'order_uuid': 'other', 'amount': 150.5})

    def test_the_cashier_says_no_and_the_card_is_charged(self):
        with patch(SEND, return_value=self.intent()) as send:
            view = self.method.xpago_create_charge(
                {'amount': 150.5, 'order_uuid': 'abcdef12-3456', 'skip_payment_ids': ['pay-typed']})
        self.assertEqual([c.args for c in send.call_args_list], [('POST', '/v1/terminal-charges')],
                         'after «No» the amount goes to the terminal at once')
        self.assertEqual(view['state'], 'pending')
        charge = self.env['pos.xpago.charge'].browse(view['id'])
        self.assertTrue(charge.offer_answered, 'the same payment is not offered again while it waits')
        with patch(SEND, return_value=self.typed(before=2)):
            self.provider._xpago_handle_notice({'object': {'kind': 'payment', 'id': 'pay-typed'}})
        self.assertFalse(charge.offered_payment)

    def test_only_a_payment_of_this_terminal_amount_and_in_no_sale_is_offered(self):
        self.basic_config.payment_method_ids |= self.method
        used = self.paid_charge()
        used_payment = self.typed(id=used.payment_id)
        for i, payment in enumerate((
                self.typed(serial='OTRA-0002'), self.typed(amount=99.0), self.typed(terminal_charge_id='pi-9'),
                self.typed(status='refunded'), self.typed(card_present=False), self.typed(ago=11 * 60), used_payment)):
            answers = [{'data': [payment]}, dict(self.intent(), id=f'pi-x{i}')]
            with patch(SEND, side_effect=answers):
                view = self.method.xpago_create_charge({'amount': 150.5, 'order_uuid': f'fedcba98-{i}'})
            self.assertEqual(view['state'], 'pending', payment)
        # A payment the other lines of this sale already hold is no one else's either.
        with patch(SEND, side_effect=[{'data': [self.typed()]}, dict(self.intent(), id='pi-3')]):
            view = self.method.xpago_create_charge(
                {'amount': 150.5, 'order_uuid': 'fedcba98-7654', 'taken_payment_ids': ['pay-typed']})
        self.assertEqual(view['state'], 'pending')

    def test_a_sale_split_in_cards_of_the_same_amount_never_gets_one_payment_twice(self):
        """Two cards of the same amount for one sale, both typed on the terminal: each line is offered a different
        payment, newest first, and the one a line already holds is never offered nor taken again."""
        first, second = self.typed(id='pay-a', ago=90), self.typed(id='pay-b', ago=30)
        with patch(SEND, return_value={'data': [first, second]}):
            view = self.method.xpago_create_charge({'amount': 150.5, 'order_uuid': 'split-01'})
        self.assertEqual(view['offer']['payment_id'], 'pay-b')
        with patch(SEND, return_value=second):
            self.method.xpago_take_terminal_payment({'payment_id': 'pay-b', 'order_uuid': 'split-01', 'amount': 150.5})
        # Second card: the first line holds pay-b (the sale is not saved yet, the register says so).
        with patch(SEND, return_value={'data': [first, second]}):
            view = self.method.xpago_create_charge(
                {'amount': 150.5, 'order_uuid': 'split-01', 'taken_payment_ids': ['pay-b']})
        self.assertEqual(view['offer']['payment_id'], 'pay-a')
        with patch(SEND, return_value=second), self.assertRaises(UserError):
            self.method.xpago_take_terminal_payment(
                {'payment_id': 'pay-b', 'order_uuid': 'split-01', 'amount': 150.5, 'taken_payment_ids': ['pay-b']})
        with patch(SEND, return_value=first):
            paid = self.method.xpago_take_terminal_payment(
                {'payment_id': 'pay-a', 'order_uuid': 'split-01', 'amount': 150.5, 'taken_payment_ids': ['pay-b']})
        self.assertEqual(paid['payment']['transaction_id'], 'pay-a')
        # A third card of the same amount: nothing typed is left, so the charge goes to the terminal as always.
        with patch(SEND, side_effect=[{'data': [first, second]}, dict(self.intent(), id='pi-3')]):
            view = self.method.xpago_create_charge(
                {'amount': 150.5, 'order_uuid': 'split-01', 'taken_payment_ids': ['pay-b', 'pay-a']})
        self.assertEqual(view['state'], 'pending')

    def test_a_card_charged_from_odoo_is_never_offered_to_the_next_card(self):
        """Split sale: the first card went through Odoo's charge, so its payment is tied to it and is no candidate."""
        self.basic_config.payment_method_ids |= self.method
        charge = self.paid_charge()
        tied = self.typed(id=charge.payment_id, terminal_charge_id='pi-1')
        with patch(SEND, side_effect=[{'data': [tied]}, dict(self.intent(), id='pi-2')]):
            view = self.method.xpago_create_charge(
                {'amount': 150.5, 'order_uuid': 'abcdef12-3456', 'taken_payment_ids': [charge.payment_id]})
        self.assertEqual(view['state'], 'pending')

    def test_without_an_answer_from_xpago_the_charge_goes_out(self):
        def processor(method, endpoint, **kwargs):
            if method == 'GET':
                raise ValidationError('down')
            return self.intent()
        with patch(SEND, side_effect=processor):
            view = self.method.xpago_create_charge({'amount': 150.5, 'order_uuid': 'abcdef12-3456'})
        self.assertEqual(view['state'], 'pending')

    def test_an_earlier_payment_of_a_charge_of_this_sale_pays_it_without_asking(self):
        first, _send = self.create_charge()
        charge = self._sent(60)
        charge.sudo().write({'state': 'cancelled'})
        with patch(SEND, return_value={'data': [self.loose()]}) as send:
            view = self.method.xpago_create_charge({'amount': 150.5, 'order_uuid': 'abcdef12-3456'})
        self.assertNotIn('POST', [c.args[0] for c in send.call_args_list])
        self.assertEqual((view['id'], view['state'], charge.payment_id), (first['id'], 'confirmed', 'pay-loose'))
        self.assertTrue(charge.loose_payment)

    def test_a_payment_typed_on_the_terminal_is_offered_while_the_charge_waits(self):
        view, _send = self.create_charge()
        charge = self._sent(5)
        # The terminal approved the typed amount 2 s before the register sent its charge; the notice comes after.
        with patch(SEND, return_value=self.typed(before=2)):
            self.provider._xpago_handle_notice({'object': {'kind': 'payment', 'id': 'pay-typed'}})
        self.assertEqual((charge.state, charge.payment_id), ('pending', False), 'never taken alone')
        with patch(SEND, return_value=self.intent()):
            status = self.method.xpago_charge_status(view['id'])
        self.assertEqual(status['offer']['payment_id'], 'pay-typed')

        def processor(method, endpoint, **kwargs):
            if endpoint == '/v1/payments/pay-typed':
                return self.typed(before=2)
            if endpoint == '/v1/terminal-charges/pi-1/cancel':
                return self.intent('canceled')
            raise AssertionError(endpoint)
        with patch(SEND, side_effect=processor) as send:
            paid = self.method.xpago_take_terminal_payment({'charge_id': view['id'], 'payment_id': 'pay-typed'})
        self.assertIn(('POST', '/v1/terminal-charges/pi-1/cancel'), [c.args for c in send.call_args_list],
                      'the terminal stops asking for the card')
        self.assertEqual((paid['state'], paid['payment']['transaction_id'], paid.get('double_payment')),
                         ('confirmed', 'pay-typed', None))
        self.assertTrue(charge.loose_payment)
        self.assertFalse(paid['offer'])

    def test_the_cashier_says_no_while_the_charge_waits(self):
        view, _send = self.create_charge()
        self._sent(5)
        with patch(SEND, return_value=self.typed(before=2)):
            self.provider._xpago_handle_notice({'object': {'kind': 'payment', 'id': 'pay-typed'}})
        status = self.method.xpago_decline_terminal_payment(view['id'])
        self.assertEqual((status['state'], status['offer']), ('pending', False))
        with patch(SEND, return_value=self.typed(before=2)), self.assertRaises(UserError):
            self.method.xpago_take_terminal_payment({'charge_id': view['id'], 'payment_id': 'other'})

    def test_the_card_charged_again_before_the_answer_keeps_its_own_charge(self):
        view, _send = self.create_charge()
        charge = self._sent(5)
        with patch(SEND, return_value=self.typed(before=2)):
            self.provider._xpago_handle_notice({'object': {'kind': 'payment', 'id': 'pay-typed'}})

        def processor(method, endpoint, **kwargs):
            if endpoint == '/v1/payments/pay-typed':
                return self.typed(before=2)
            if method == 'POST':
                raise ValidationError('409 already paid')
            return self.approved()
        with patch(SEND, side_effect=processor):
            paid = self.method.xpago_take_terminal_payment({'charge_id': view['id'], 'payment_id': 'pay-typed'})
        self.assertEqual((paid['state'], paid['payment']['transaction_id']), ('confirmed', 'pay-1'))
        self.assertEqual(paid['double_payment']['payment_id'], 'pay-typed', 'the register warns the cashier')
        self.assertFalse(charge.loose_payment)

    def test_timeout_asks_about_a_payment_typed_before_instead_of_cancelling(self):
        view, _send = self.create_charge()
        charge = self._age(130)
        with patch(SEND, side_effect=[self.intent(), {'data': [self.typed(before=3)]}]) as send:
            result = self.method.xpago_timeout_charge(view['id'])
        self.assertNotIn('POST', [c.args[0] for c in send.call_args_list], 'the register asks first')
        self.assertEqual((result['state'], result['offer']['payment_id']), ('pending', 'pay-typed'))
        self.method.xpago_decline_terminal_payment(view['id'])
        with patch(SEND, side_effect=[self.intent(), {'data': [self.typed(before=3)]}, self.intent('canceled')]):
            result = self.method.xpago_timeout_charge(view['id'])
        self.assertEqual((result['state'], charge.timed_out), ('cancelled', True))

    def test_a_payment_taken_on_the_terminal_is_refunded_on_the_terminal(self):
        self.basic_config.payment_method_ids |= self.method
        with patch(SEND, return_value=self.typed()):
            paid = self.method.xpago_take_terminal_payment(
                {'payment_id': 'pay-typed', 'order_uuid': 'abcdef12-3456', 'amount': 150.5})
        charge = self.env['pos.xpago.charge'].browse(paid['id'])
        order = self.refund_order(charge)
        with patch(SEND) as send:
            result = self.method.xpago_refund_charge({'amount': -150.5, 'refunded_order_ids': order.ids})
        send.assert_not_called()
        self.assertTrue(result['wait_on_terminal'])
        self.assertIn('on the terminal on its own', result['message'])
        with patch(SEND, return_value=self.typed()) as send:
            self.assertEqual(self.method.xpago_refund_status({'charge_id': charge.id}), {'state': 'confirmed'})
        self.assertEqual(send.call_args.args, ('GET', '/v1/payments/pay-typed'))
        with patch(SEND, return_value=self.typed(status='refunded', refunded_at='2026-11-29T19:00:00.000Z')):
            status = self.method.xpago_refund_status({'charge_id': charge.id})
        self.assertEqual((status['state'], charge.state), ('refunded', 'refunded'))
        charge.sudo().write({'state': 'confirmed'})
        with patch(SEND) as send, self.assertRaises(UserError):
            charge.action_xpago_refund()
        send.assert_not_called()

    def test_instant_notice_settles_the_terminal_charge(self):
        view, _send = self.create_charge()
        with patch(SEND, return_value=self.approved()) as send:
            self.provider._xpago_handle_notice({'object': {'kind': 'terminal_charge', 'id': 'pi-1', 'payment_id': 'pay-1'}})
        self.assertEqual(send.call_args.args, ('GET', '/v1/terminal-charges/pi-1'))
        charge = self.env['pos.xpago.charge'].browse(view['id'])
        self.assertEqual((charge.state, charge.card_no), ('confirmed', '4242'))
        # A refund made on the terminal app: the notice names the payment, Odoo reads the charge again.
        with patch(SEND, return_value={**self.approved(), 'status': 'refunded'}):
            self.provider._xpago_handle_notice({'object': {'kind': 'payment', 'id': 'pay-1'}})
        self.assertEqual(charge.state, 'refunded')


@tagged('post_install', '-at_install')
class TestReconcileAccess(PosXpagoBase):

    def test_pos_manager_without_accounting_opens_an_online_row(self):
        """A POS manager who is not in Accounting reconciles and opens the row of an online payment (website or
        payment link): Odoo shows which online payment it is instead of an access error."""
        tx = self.env['payment.transaction'].sudo().create({
            'provider_id': self.provider.id, 'payment_method_id': self.provider.payment_method_ids[:1].id,
            'amount': 200.0, 'currency_id': self.provider.company_id.currency_id.id,
            'partner_id': self.env.user.partner_id.id, 'reference': 'XP-ACL-ONLINE'})
        tx._set_done()
        manager = self.env['res.users'].create({
            'name': 'Encargada sin contabilidad', 'login': 'encargada_sin_conta',
            'groups_id': [(6, 0, [self.env.ref('base.group_user').id, self.env.ref('point_of_sale.group_pos_manager').id])]})
        self.assertFalse(manager.has_group('account.group_account_invoice'))
        wizard = self.env['pos.xpago.reconcile'].with_user(manager).create({'provider_id': self.provider.id})
        with patch(SEND, return_value={'data': [], 'next_cursor': None}):
            wizard.action_reconcile()
        line = wizard.line_ids.filtered(lambda l: l.source == 'online')
        self.assertEqual(line.transaction_id, tx)
        row = line.web_read({'transaction_id': {'fields': {'display_name': {}}}, 'status': {}})[0]
        self.assertEqual(row['transaction_id']['display_name'], tx.display_name)
