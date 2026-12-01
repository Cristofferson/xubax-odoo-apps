"""One card payment deposited in several accounts («One charge split between accounts»): the plan, the register, the
online checkout, saved cards and what happens when XPago refuses the split."""
import json
from unittest.mock import patch

import requests

from odoo.exceptions import ValidationError
from odoo.tests import tagged

from odoo.addons.xpago.tests.test_payment_rules import XpagoRulesCommon
from odoo.addons.xpago.tests.test_pos_payment_rules import PosXpagoRulesCommon

SEND = 'odoo.addons.xpago.models.payment_provider.PaymentProvider._send_api_request'
RAW = 'odoo.addons.xpago.models.payment_provider.PaymentProvider._xpago_send_api_request'


def refused(code):
    response = requests.models.Response()
    response.status_code = 400
    response._content = json.dumps({'error': {'code': code, 'message': 'no'}}).encode()
    response.headers['Content-Type'] = 'application/json'
    error = ValidationError('XPago: no')
    error.__cause__ = requests.exceptions.HTTPError(response=response)
    return error


def by_id(parts):
    return {p['deposit_account_id']: (p['amount'], p['absorbs_fee']) for p in parts}


class SameMonthsMixin:
    """Jewelry to the main account and marketplace pieces to the escrow, both with the months of the amount: one
    card payment can pay both."""

    def same_months(self):
        self.r_jewel.write({'msi_mode': 'keep', 'bank_account_id': self.acc_main.id})
        self.r_market.write({'msi_mode': 'keep'})
        self.r_cheap.active = False


@tagged('post_install', '-at_install')
class TestAllocationsPlan(SameMonthsMixin, XpagoRulesCommon):

    def test_off_by_default(self):
        self.same_months()
        self.assertFalse(self.provider.xpago_allocate)
        part, = self.plan([self.ring, self.used])
        self.assertIsNone(self.provider._xpago_allocations(part['by_account'], 55000))

    def test_shares_by_account(self):
        self.same_months()
        self.provider.xpago_allocate = True
        part, = self.plan([self.ring, self.used])
        self.assertEqual(by_id(self.provider._xpago_allocations(part['by_account'], 55000)),
                         {'a-main': (30000, True), 'a-escrow': (25000, True)})

    def test_a_discount_is_spread_and_the_whole_amount_is_covered(self):
        self.same_months()
        self.provider.xpago_allocate = True
        part, = self.plan([self.ring, self.used])
        parts = self.provider._xpago_allocations(part['by_account'], 50000.01)
        self.assertEqual(round(sum(p['amount'] for p in parts), 2), 50000.01)
        self.assertEqual(by_id(parts)['a-escrow'][0], 22727.28, '25/55 of the amount')

    def test_default_account_share_is_left_to_xpago(self):
        """The cleaner has no account rule: its $200 is not named and goes to the default account."""
        self.same_months()
        self.provider.xpago_allocate = True
        part, = self.plan([self.ring, self.used, self.cleaner])
        parts = self.provider._xpago_allocations(part['by_account'], 55200)
        self.assertEqual(by_id(parts), {'a-main': (30000, True), 'a-escrow': (25000, True)})

    def test_one_account_is_not_a_split(self):
        self.same_months()
        self.provider.xpago_allocate = True
        part, = self.plan([self.ring])
        self.assertIsNone(self.provider._xpago_allocations(part['by_account'], 30000))

    def test_consignment_account_keeps_its_whole_part(self):
        self.same_months()
        self.provider.xpago_allocate = True
        self.acc_escrow.xpago_no_fee = True
        part, = self.plan([self.ring, self.used])
        self.assertEqual(by_id(self.provider._xpago_allocations(part['by_account'], 55000)),
                         {'a-main': (30000, True), 'a-escrow': (25000, False)})
        self.acc_main.xpago_no_fee = True
        parts = self.provider._xpago_allocations(part['by_account'], 55000)
        self.assertEqual(by_id(parts)['a-main'], (30000, True), 'someone must pay the fee: the largest part')

    def test_more_accounts_than_xpago_splits_in(self):
        self.provider.xpago_allocate = True
        Account = self.env['payment.xpago.bank.account']
        accounts = [Account.create({'provider_id': self.provider.id, 'xpago_id': f'x{n}', 'name': f'C{n}'})
                    for n in range(6)]
        self.assertIsNone(self.provider._xpago_allocations([(a, 100) for a in accounts], 600))
        self.assertEqual(len(self.provider._xpago_allocations([(a, 100) for a in accounts[:5]], 500)), 5)
        self.assertIsNone(self.provider._xpago_allocations(
            [(a, 100) for a in accounts[:5]] + [(Account, 100)], 600), 'the default share would be a 6th part')

    def test_inactive_or_foreign_account_goes_to_the_default(self):
        self.provider.xpago_allocate = True
        self.acc_escrow.active = False
        part = [(self.acc_main, 30000), (self.acc_escrow, 25000)]
        self.assertEqual(by_id(self.provider._xpago_allocations(part, 55000)), {'a-main': (30000, True)},
                         'the main account is named, the rest goes to the default account')

    def test_split_plan_groups_by_months_only(self):
        """Different months are still different charges; the accounts of the same months share one."""
        self.r_market.write({'msi_mode': 'keep'})
        self.r_jewel.write({'msi_mode': 'keep', 'bank_account_id': self.acc_main.id})
        lines = [{'product': p, 'unit_price': p.list_price, 'amount': p.list_price}
                 for p in (self.ring, self.used, self.cleaner)]
        Rule = self.env['payment.xpago.rule']
        parts = Rule._xpago_plan(self.env.company, 'online', lines, 55200, split=True)
        self.assertEqual(len(parts), 3, 'without allocate: one charge per account and months')
        parts = Rule._xpago_plan(self.env.company, 'online', lines, 55200, split=True, allocate=True)
        self.assertEqual(sorted(p['amount'] for p in parts), [200, 55000])
        big = max(parts, key=lambda p: p['amount'])
        self.assertEqual(dict((a.name, v) for a, v in big['by_account']), {'Operación': 30000, 'Escrow': 25000})


@tagged('post_install', '-at_install')
class TestAllocationsOnline(SameMonthsMixin, XpagoRulesCommon):

    def invoice_tx(self, products, flow='redirect', **values):
        if 'invoice_ids' not in self.env['payment.transaction']:
            self.skipTest('needs account_payment')
        invoice = self.env['account.move'].create({
            'move_type': 'out_invoice',
            'partner_id': self.partner.id,
            'invoice_line_ids': [(0, 0, {'product_id': p.id, 'quantity': 1, 'price_unit': p.list_price,
                                         'tax_ids': [(6, 0, [])]}) for p in products],
        })
        return self._create_transaction(flow, currency_id=invoice.currency_id.id, amount=invoice.amount_total,
                                        invoice_ids=[(6, 0, invoice.ids)], reference=f'XP-ALLOC-{invoice.id}',
                                        **values)

    def test_checkout_splits_when_on(self):
        self.same_months()
        tx = self.invoice_tx([self.ring, self.used])
        payload = tx._xpago_prepare_checkout_payload()
        self.assertEqual(payload['deposit_account_id'], 'a-escrow', 'off: one account, as before')
        self.assertNotIn('allocations', payload)
        self.provider.xpago_allocate = True
        payload = tx._xpago_prepare_checkout_payload()
        self.assertNotIn('deposit_account_id', payload)
        self.assertEqual(payload['allocations'], [
            {'deposit_account_id': 'a-main', 'amount': 30000, 'absorbs_fee': True},
            {'deposit_account_id': 'a-escrow', 'amount': 25000, 'absorbs_fee': True}])

    def test_saved_card_charge_splits_when_both_are_on(self):
        self.same_months()
        self.provider.write({'xpago_allocate': True, 'xpago_saved_card_deposit_account': True})
        # Odoo 20 refuses writing a transaction directly: the token goes in when it is created.
        tx = self.invoice_tx([self.ring, self.used], 'token', operation='offline',
                             token_id=self._create_token(provider_ref='card-1').id)
        with patch(SEND, return_value={'id': 'p1', 'status': 'paid', 'amount': 55000}) as send:
            try:
                tx._send_payment_request()
            except Exception:  # noqa: BLE001 - only the request matters here
                pass
        body = send.call_args.kwargs['json']
        self.assertEqual(by_id(body['allocations']), {'a-main': (30000, True), 'a-escrow': (25000, True)})
        self.assertNotIn('deposit_account_id', body)

    def test_refused_split_is_charged_in_the_default_account(self):
        calls = []

        def answer(method, endpoint, json=None, **kwargs):
            calls.append(json)
            if json.get('allocations'):
                raise refused('allocations_invalid')
            return {'id': 'o1'}
        body = {'amount': 100, 'reference': 'r', 'allocations': [{'deposit_account_id': 'a', 'amount': 60}]}
        with patch(RAW, side_effect=answer):
            self.provider._send_api_request('POST', '/v1/checkouts', json=body, idempotency_key='k')
        self.assertEqual(len(calls), 2)
        self.assertNotIn('allocations', calls[1])

    def test_other_refusals_are_not_retried(self):
        with patch(RAW, side_effect=refused('installments_unavailable')), self.assertRaises(ValidationError):
            self.provider._send_api_request('POST', '/v1/checkouts', json={
                'amount': 100, 'reference': 'r', 'allocations': [{'deposit_account_id': 'a', 'amount': 60}]})


@tagged('post_install', '-at_install')
class TestAllocationsRegister(SameMonthsMixin, PosXpagoRulesCommon):

    def setUp(self):
        super().setUp()
        self.same_months()
        self.config.xpago_split = True
        self.session = self.env['pos.session'].create({'config_id': self.config.id, 'user_id': self.env.uid})
        self.data = {'session_id': self.session.id, 'total': 55000, 'amount': 55000,
                     'lines': [{'product_id': self.ring.id, 'qty': 1, 'amount': 30000},
                               {'product_id': self.used.id, 'qty': 1, 'amount': 25000}]}

    def test_register_plan(self):
        plan = self.method.xpago_plan(self.data)
        self.assertEqual(len(plan['parts']), 2, 'off: one charge per account')
        self.provider.xpago_allocate = True
        part, = self.method.xpago_plan(self.data)['parts']
        self.assertEqual(part['amount'], 55000)
        self.assertEqual([(a['account_name'], a['amount']) for a in part['allocations']],
                         [('Operación', 30000), ('Escrow', 25000)])

    def test_charge_carries_the_split(self):
        self.provider.xpago_allocate = True
        part, = self.method.xpago_plan(self.data)['parts']
        with patch(SEND, return_value=self.intent()) as send:
            view = self.method.xpago_create_charge({'amount': 55000, 'session_id': self.session.id,
                                                    'order_uuid': 'u1', 'allocations': part['allocations'],
                                                    'rule_account_id': part['account_id'], 'skip_payment_ids': []})
        body = send.call_args.kwargs['json']
        self.assertNotIn('deposit_account_id', body)
        self.assertEqual(by_id(body['allocations']), {'a-main': (30000, True), 'a-escrow': (25000, True)})
        charge = self.env['pos.xpago.charge'].browse(view['id'])
        self.assertEqual(charge.bank_account_id, self.acc_main, 'the largest part')
        self.assertIn('Escrow: 25,000.00', charge.allocation_summary)

    def test_cashier_choice_or_switch_off_sends_one_account(self):
        self.provider.xpago_allocate = True
        self.method.xpago_choose_account = True
        part, = self.method.xpago_plan(self.data)['parts']
        with patch(SEND, return_value=self.intent()) as send:
            self.method.xpago_create_charge({'amount': 55000, 'session_id': self.session.id, 'order_uuid': 'u2',
                                             'allocations': part['allocations'], 'skip_payment_ids': [],
                                             'bank_account_id': self.acc_escrow.id})
        body = send.call_args.kwargs['json']
        self.assertNotIn('allocations', body)
        self.assertEqual(body['deposit_account_id'], 'a-escrow')
        self.provider.xpago_allocate = False
        with patch(SEND, return_value=self.intent()) as send:
            self.method.xpago_create_charge({'amount': 55000, 'session_id': self.session.id, 'order_uuid': 'u3',
                                             'allocations': part['allocations'], 'skip_payment_ids': []})
        self.assertNotIn('allocations', send.call_args.kwargs['json'])

    def test_register_cannot_name_a_foreign_account_or_overspend(self):
        self.provider.xpago_allocate = True
        # Odoo 20 providers have no state (only active).
        other = self.env['payment.provider'].create({'name': 'Otro', 'code': 'xpago',
                                                     'xpago_api_key': 'xpk_test_other'})
        foreign = self.env['payment.xpago.bank.account'].create(
            {'provider_id': other.id, 'xpago_id': 'f-1', 'name': 'Ajena'})
        self.assertIsNone(self.method._xpago_charge_allocations(
            self.provider, [{'account_id': foreign.id, 'amount': 100}, {'account_id': self.acc_main.id,
                                                                         'amount': 100}], 200))
        parts = self.method._xpago_charge_allocations(
            self.provider, [{'account_id': self.acc_main.id, 'amount': 30000},
                            {'account_id': self.acc_escrow.id, 'amount': 25000}], 11000)
        self.assertEqual(round(sum(p['amount'] for p in parts), 2), 11000, 'a smaller charge shrinks the shares')
