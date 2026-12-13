from datetime import datetime, time, timedelta

import logging

import pytz

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError

_logger = logging.getLogger(__name__)

PAGE_SIZE = 100
# A sale is deposited the next business day, or later when the day's total is under the minimum transfer.
DEPOSIT_LOOKAHEAD_DAYS = 15
# A failed or returned transfer is sent again in a new deposit: the best attempt is the one to show.
DEPOSIT_RANK = {'paid': 5, 'in_transit': 4, 'scheduled': 3, 'in_review': 2, 'returned': 1, 'failed': 0}
MAX_PAGES = 100  # 10,000 payments: a month of a busy shop.
STATUSES = ['paid', 'refunded']
VAT_ON_FEE = 0.16


class PosXpagoReconcile(models.TransientModel):
    """Compares, for some days, the payments XPago took with the ones Odoo recorded."""
    _name = 'pos.xpago.reconcile'
    _description = "XPago reconciliation"

    provider_id = fields.Many2one(
        'payment.provider', string="XPago account", required=True, domain="[('code', '=', 'xpago')]",
        default=lambda self: self.env['payment.provider'].search(
            [('code', '=', 'xpago'), ('company_id', 'in', self.env.company.parent_ids.ids)], order='company_id desc', limit=1),
    )
    currency_id = fields.Many2one(related='provider_id.main_currency_id')
    date_from = fields.Date(string="From", required=True, default=lambda self: fields.Date.context_today(self) - timedelta(days=7))
    date_to = fields.Date(string="To", required=True, default=fields.Date.context_today)
    line_ids = fields.One2many('pos.xpago.reconcile.line', 'reconcile_id')

    def action_reconcile(self):
        self.ensure_one()
        if self.date_from > self.date_to:
            raise UserError(_("The start date is after the end date."))
        start, end = self._utc_bounds()
        try:
            payments = self._fetch_payments(start, end)
        except ValidationError as error:
            raise UserError(_("XPago did not answer: %s", error)) from error
        deposits = self._fetch_deposits(start, end)
        self.line_ids = [fields.Command.clear()] + [fields.Command.create(values) for values in self._lines(payments, start, end, deposits)]
        return {
            'type': 'ir.actions.act_window',
            'name': _("XPago reconciliation %(start)s – %(end)s", start=self.date_from, end=self.date_to),
            'res_model': 'pos.xpago.reconcile.line',
            'view_mode': 'tree,pivot',
            'domain': [('reconcile_id', '=', self.id)],
            'context': {'search_default_problems': 1},
        }

    def _utc_bounds(self):
        tz = pytz.timezone(self.env.user.tz or 'America/Mexico_City')
        start = tz.localize(datetime.combine(self.date_from, time.min)).astimezone(pytz.utc).replace(tzinfo=None)
        end = tz.localize(datetime.combine(self.date_to, time.max)).astimezone(pytz.utc).replace(tzinfo=None)
        return start, end

    def _fetch_payments(self, start, end):
        provider = self.provider_id.sudo()
        params = {
            'limit': PAGE_SIZE,
            'status': STATUSES,
            'created_from': start.strftime('%Y-%m-%dT%H:%M:%S.000Z'),
            'created_to': end.strftime('%Y-%m-%dT%H:%M:%S.999Z'),
        }
        payments = []
        for _page in range(MAX_PAGES):
            answer = provider._xpago_make_request('GET', '/v1/payments', params=params)
            payments += answer.get('data') or []
            cursor = answer.get('next_cursor')
            if not cursor:
                return payments
            params = {**params, 'cursor': cursor}
        raise UserError(_("Too many payments in these days: choose fewer days."))

    def _fetch_deposits(self, start, end):
        """{payment id: (deposit, line)} for the deposits that paid the sales of these days. Without an answer the
        reconciliation still runs, only without the deposit columns."""
        provider = self.provider_id.sudo()
        params = {
            'limit': PAGE_SIZE,
            'created_from': start.strftime('%Y-%m-%dT%H:%M:%S.000Z'),
            'created_to': (end + timedelta(days=DEPOSIT_LOOKAHEAD_DAYS)).strftime('%Y-%m-%dT%H:%M:%S.999Z'),
        }
        by_payment = {}
        try:
            deposits = []
            for _page in range(MAX_PAGES):
                answer = provider._xpago_make_request('GET', '/v1/deposits', params=params)
                deposits += answer.get('data') or []
                if not answer.get('next_cursor'):
                    break
                params = {**params, 'cursor': answer['next_cursor']}
            for deposit in deposits:
                line_params = {'limit': PAGE_SIZE}
                for _page in range(MAX_PAGES):
                    answer = provider._xpago_make_request('GET', f"/v1/deposits/{deposit['id']}/lines", params=line_params)
                    for line in answer.get('data') or []:
                        if not line.get('payment_id'):
                            continue
                        known = by_payment.get(line['payment_id'])
                        if not known or DEPOSIT_RANK.get(deposit.get('status'), 0) > DEPOSIT_RANK.get(known[0].get('status'), 0):
                            by_payment[line['payment_id']] = (deposit, line)
                    if not answer.get('next_cursor'):
                        break
                    line_params = {**line_params, 'cursor': answer['next_cursor']}
        except ValidationError as error:
            _logger.info("XPago reconciliation without deposits: %s", error)
            return {}
        return by_payment

    def _lines(self, payments, start, end, deposits=None):
        """One line per payment XPago took, matched to its Odoo record, plus one per Odoo record XPago does not
        know."""
        provider = self.provider_id
        Charge = self.env['pos.xpago.charge'].sudo()
        Tx = self.env['payment.transaction'].sudo()
        charges = Charge.search([('provider_id', '=', provider.id),
                                 ('xpago_id', 'in', [p['terminal_charge_id'] for p in payments if p.get('terminal_charge_id')])])
        charges_by_id = {charge.xpago_id: charge for charge in charges}
        refs = [p.get('checkout_id') for p in payments if p.get('checkout_id')] + [p['id'] for p in payments if p.get('id')]
        txs = Tx.search([('provider_id', '=', provider.id), ('provider_reference', 'in', refs)])
        txs_by_ref = {tx.provider_reference: tx for tx in txs}
        accounts = {account.xpago_id: account for account in self.env['payment.xpago.bank.account'].sudo().with_context(
            active_test=False).search([('provider_id', '=', provider.id)])}
        lines, seen_charges, seen_txs = [], Charge, Tx
        for payment in payments:
            charge = charges_by_id.get(payment.get('terminal_charge_id')) or Charge
            tx = Tx if charge else (txs_by_ref.get(payment.get('id')) or txs_by_ref.get(payment.get('checkout_id')) or Tx)
            seen_charges |= charge
            seen_txs |= tx
            values = self._line_from_payment(payment, charge, tx, accounts)
            values.update(self._deposit_values(payment, (deposits or {}).get(payment.get('id'))))
            lines.append(values)
        for charge in Charge.search([('provider_id', '=', provider.id), ('state', '=', 'confirmed'),
                                     ('create_date', '>=', start), ('create_date', '<=', end)]) - seen_charges:
            lines.append(self._line_odoo_only(charge.create_date, charge.amount, 'pos', charge=charge))
        for tx in Tx.search([('provider_id', '=', provider.id), ('state', '=', 'done'), ('operation', '!=', 'refund'),
                             ('source_transaction_id', '=', False), ('create_date', '>=', start), ('create_date', '<=', end)]) - seen_txs:
            lines.append(self._line_odoo_only(tx.create_date, tx.amount, 'online', tx=tx))
        return lines

    def _line_from_payment(self, payment, charge, tx, accounts):
        amount = float(payment.get('amount') or 0)
        charged = float(payment.get('charged_amount') or amount)
        fee = payment.get('fee_percent')
        fee_amount = round(charged * fee / 100, 2) if isinstance(fee, (int, float)) else 0.0
        refunded = payment.get('status') == 'refunded'
        if charge:
            source, odoo_amount, odoo_paid = 'pos', charge.amount, charge.state in ('confirmed', 'refunded')
        elif tx:
            source, odoo_amount, odoo_paid = 'online', tx.amount, tx.state in ('done', 'authorized')
        else:
            source, odoo_amount, odoo_paid = 'other', 0.0, False
        if not charge and not tx:
            status = 'xpago_only'
        elif refunded:
            refunds = tx.child_transaction_ids.filtered(lambda t: t.operation == 'refund' and t.state == 'done') if tx else tx
            status = 'ok' if refunds or (charge and charge.state == 'refunded') else 'refunded_in_xpago'
        elif not odoo_paid:
            status = 'not_paid_in_odoo'
        elif self.currency_id.compare_amounts(odoo_amount, amount):
            status = 'amount_differs'
        else:
            status = 'ok'
        card = payment.get('card') or {}
        return {
            'date': _parse(payment.get('created_at')),
            'operation_code': str(payment.get('operation_code') or ''),
            'source': source,
            'status': status,
            'xpago_status': payment.get('status'),
            'xpago_amount': amount,
            'tip_amount': float(payment.get('tip_amount') or 0),
            'charged_amount': charged,
            'odoo_amount': odoo_amount,
            'fee_percent': fee if isinstance(fee, (int, float)) else 0.0,
            'fee_amount': fee_amount,
            'fee_vat': round(fee_amount * VAT_ON_FEE, 2),
            'terms': payment.get('installments') or 1,
            'bank_account_id': accounts.get(payment.get('deposit_account_id')).id if accounts.get(payment.get('deposit_account_id')) else False,
            'card_funding': _funding(card.get('funding')),
            'card': ' '.join(part for part in [card.get('brand'), card.get('last4')] if part),
            'charge_id': charge.id or False,
            'transaction_id': tx.id or False,
            'pos_order_id': charge.sale_order_id.id if charge else False,
            'reference': (tx.reference if tx else '') or (charge.sale_order_id.name if charge else '') or (charge.external_id if charge else ''),
        }

    def _deposit_values(self, payment, found):
        if not found:
            # Paid and not in any deposit yet: on its way, unless it was given back before being deposited.
            return {'deposit_status': 'pending'} if payment.get('status') == 'paid' else {}
        deposit, line = found
        values = {
            'deposit_status': deposit.get('status') or 'in_review',
            'deposit_date': _parse(deposit.get('paid_at')),
            'deposit_tracking_key': deposit.get('tracking_key') or False,
            'net_amount': float(line.get('net') or 0),
        }
        # The fee the deposit really kept (after promotions) beats the one estimated from the rate.
        if isinstance(line.get('fee'), (int, float)):
            values['fee_amount'] = line['fee']
        if isinstance(line.get('tax'), (int, float)):
            values['fee_vat'] = line['tax']
        return values

    def _line_odoo_only(self, date, amount, source, charge=None, tx=None):
        return {
            'date': date,
            'source': source,
            'status': 'odoo_only',
            'odoo_amount': amount,
            'charge_id': charge.id if charge else False,
            'transaction_id': tx.id if tx else False,
            'pos_order_id': charge.sale_order_id.id if charge else False,
            'reference': (tx.reference if tx else '') or (charge.sale_order_id.name or charge.external_id if charge else ''),
        }


class PosXpagoReconcileLine(models.TransientModel):
    _name = 'pos.xpago.reconcile.line'
    _description = "XPago reconciliation line"
    _order = 'date desc, id desc'

    reconcile_id = fields.Many2one('pos.xpago.reconcile', required=True, ondelete='cascade', index=True)
    currency_id = fields.Many2one(related='reconcile_id.currency_id')
    date = fields.Datetime(readonly=True)
    operation_code = fields.Char(string="Operation", readonly=True,
                                 help="The number printed on the voucher and shown in the XPago dashboard.")
    reference = fields.Char(string="Odoo reference", readonly=True)
    source = fields.Selection([('pos', "Terminal"), ('online', "Online"), ('other', "Other (dashboard, links)")], readonly=True)
    status = fields.Selection([
        ('ok', "Matches"),
        ('xpago_only', "Only in XPago"),
        ('odoo_only', "Only in Odoo"),
        ('not_paid_in_odoo', "Paid in XPago, not in Odoo"),
        ('amount_differs', "Amount differs"),
        ('refunded_in_xpago', "Refunded in XPago, not in Odoo"),
    ], string="Result", readonly=True)
    xpago_status = fields.Char(string="XPago status", readonly=True)
    xpago_amount = fields.Monetary(string="Sale in XPago", readonly=True)
    tip_amount = fields.Monetary(string="Tip", readonly=True)
    charged_amount = fields.Monetary(string="Charged to the card", readonly=True)
    odoo_amount = fields.Monetary(string="In Odoo", readonly=True)
    fee_percent = fields.Float(string="Fee %", readonly=True, digits=(5, 2),
                               help="XPago's rate before promotions: a promotion can make the real fee lower.")
    fee_amount = fields.Monetary(string="Fee", readonly=True, help="Charged amount × fee %, without VAT.")
    fee_vat = fields.Monetary(string="VAT on fee", readonly=True)
    terms = fields.Integer(string="Months", readonly=True)
    card = fields.Char(readonly=True)
    card_funding = fields.Selection(
        [('credit', "Credit"), ('debit', "Debit"), ('prepaid', "Prepaid")], string="Credit or debit", readonly=True)
    bank_account_id = fields.Many2one('payment.xpago.bank.account', string="Deposited in", readonly=True)
    deposit_status = fields.Selection([
        ('pending', "Not deposited yet"),
        ('scheduled', "Deposit scheduled"),
        ('in_transit', "On its way to the bank"),
        ('paid', "Deposited"),
        ('failed', "Refused by the bank (sent again)"),
        ('returned', "Returned by the bank (sent again)"),
        ('in_review', "Deposit under review"),
    ], string="Deposit", readonly=True)
    deposit_date = fields.Datetime(string="Deposited on", readonly=True)
    deposit_tracking_key = fields.Char(string="SPEI tracking key", readonly=True,
                                       help="The clave de rastreo on the bank statement; Banxico's CEP is looked up with it.")
    net_amount = fields.Monetary(string="You receive", readonly=True,
                                 help="What this sale added to the deposit: the sale minus the fee and its VAT.")
    charge_id = fields.Many2one('pos.xpago.charge', string="Terminal charge", readonly=True)
    transaction_id = fields.Many2one('payment.transaction', string="Online payment", readonly=True)
    pos_order_id = fields.Many2one('pos.order', string="Order", readonly=True)


def _funding(value):
    """credit, debit or prepaid, as XPago tells the card (CREDIT, DEBIT, PREPAID…); False when it does not say."""
    kind = (value or '').upper()
    return 'prepaid' if 'PREPAID' in kind else 'debit' if 'DEBIT' in kind else 'credit' if 'CREDIT' in kind else False


def _parse(value):
    if not value:
        return False
    parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    return parsed.astimezone(pytz.utc).replace(tzinfo=None, microsecond=0)
