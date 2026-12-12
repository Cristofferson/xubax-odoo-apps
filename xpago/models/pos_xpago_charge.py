import uuid
from datetime import datetime, timedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.tools import format_amount

from odoo.addons.payment.logging import get_payment_logger
from odoo.addons.xpago import const
from odoo.addons.xpago.models.payment_notice import CHARGE_WAITS_FOR_ITS_SALE, _card, _join

_logger = get_payment_logger(__name__)

FINAL_STATES = ('confirmed', 'cancelled', 'expired', 'refunded')
# A paid charge gets its sale a moment later, when the cashier validates the order.
ORPHAN_GRACE = timedelta(minutes=10)
# A card payment the processor did not tie to its charge belongs to the charge sent last to that terminal before it,
# when that charge is this recent.
LOOSE_WINDOW = timedelta(minutes=30)


def _in_sale_currency(payment, currency):
    """A card payment of a sale priced in dollars, in dollars: the card paid pesos, the sale and its tip are the
    dollars XPago converted. A payment in the currency of the sale stays as it is."""
    conversion = (payment or {}).get('conversion') or {}
    if conversion.get('original_currency') != currency.name or conversion.get('original_amount') is None:
        return payment
    amount, tip = conversion['original_amount'], conversion.get('original_tip_amount') or 0.0
    return dict(payment, amount=amount, tip_amount=tip or None, charged_amount=amount + tip)
# A card payment typed on the terminal itself shortly BEFORE the register sends its charge (LAMUR 29-nov, $2,750: the
# cashier keyed the amount on the terminal, then pressed Card on the register) has no charge to belong to. The cashier
# is asked whether it pays the sale: it could be another customer's of the same amount, so it is never taken alone.
OFFER_WINDOW = timedelta(minutes=10)


class PosXpagoCharge(models.Model):
    """A charge sent to an XPago terminal from the point of sale, and what the terminal answered."""
    _name = 'pos.xpago.charge'
    _description = "XPago terminal charge"
    _order = 'id desc'
    _rec_name = 'external_id'

    external_id = fields.Char(string="Reference", required=True, readonly=True, index=True)
    xpago_id = fields.Char(string="XPago id", readonly=True, index=True, copy=False)
    state = fields.Selection([
        ('pending', "Waiting for the card"),
        ('confirmed', "Paid"),
        ('cancelled', "Cancelled"),
        ('expired', "Expired"),
        ('refunded', "Refunded"),
    ], default='pending', required=True, readonly=True, index=True)
    amount = fields.Monetary(required=True, readonly=True)
    currency_id = fields.Many2one('res.currency', required=True, readonly=True)
    company_id = fields.Many2one('res.company', required=True, readonly=True, index=True)
    payment_method_id = fields.Many2one('pos.payment.method', required=True, readonly=True, ondelete='cascade')
    provider_id = fields.Many2one('payment.provider', required=True, readonly=True, ondelete='cascade')
    session_id = fields.Many2one('pos.session', readonly=True, ondelete='set null')
    config_id = fields.Many2one('pos.config', string="Point of sale", readonly=True, ondelete='set null')
    order_uuid = fields.Char(readonly=True, index=True)
    pos_order_id = fields.Many2one('pos.order', string="Order", readonly=True, ondelete='set null',
                                   help="Orders paid at a self-order kiosk, which the charge itself completes.")
    terminal_serial = fields.Char(string="Terminal S/N", readonly=True)
    terminal_app_url = fields.Char(readonly=True, help="Opens the charge app when the point of sale runs on the terminal.")
    refunded_at = fields.Datetime(readonly=True)
    expires_at = fields.Datetime(readonly=True)
    card_brand = fields.Char(readonly=True)
    card_type = fields.Char(readonly=True)
    card_funding = fields.Selection(
        [('credit', "Credit"), ('debit', "Debit"), ('prepaid', "Prepaid")], string="Credit or debit",
        compute='_compute_card_funding', store=True, help="Whether the card charged is a credit, debit or prepaid card.")
    card_no = fields.Char(string="Card (last 4)", readonly=True)
    issuer_bank = fields.Char(readonly=True)
    entry_mode = fields.Char(readonly=True)
    authorization_code = fields.Char(readonly=True)
    operation_code = fields.Char(string="Operation", readonly=True)
    payment_id = fields.Char(string="Payment id", readonly=True)
    charged_amount = fields.Monetary(readonly=True, help="What the card was charged in total, the sale plus any tip.")
    tip_amount = fields.Monetary(string="Tip", readonly=True)
    terms = fields.Integer(string="Months", readonly=True)
    installment_pricing = fields.Selection(
        [('with_interest', "With interest: the customer pays"),
         ('interest_free_up_to_limit', "Interest-free up to my limit")],
        string="Who paid the months", readonly=True,
        help="Empty: the business paid the months (the customer paid the cash price).")
    surcharge_amount = fields.Monetary(
        string="Charge for the months", readonly=True,
        help="What the customer paid on top of the sale for the plan chosen; it becomes a line of the sale.")
    timed_out = fields.Boolean(string="Cancelled for lack of a card", readonly=True,
                               help="Nobody presented the card in the time the payment method allows.")
    receipt_sent = fields.Boolean(readonly=True, copy=False,
                                  help="Odoo's receipt was sent to the terminal to print over the card voucher.")
    notified = fields.Boolean(readonly=True, copy=False)
    pos_payment_id = fields.Many2one('pos.payment', string="Point of sale payment", compute='_compute_pos_payment')
    sale_order_id = fields.Many2one('pos.order', string="Sale", compute='_compute_pos_payment')
    without_sale = fields.Boolean(
        string="Paid without a sale", compute='_compute_pos_payment', search='_search_without_sale',
        help="The card was charged but no order of the point of sale holds the payment (for example, the sale was "
             "reloaded before the order was validated).",
    )
    bank_account_id = fields.Many2one('payment.xpago.bank.account', string="Deposit account", readonly=True,
                                      help="The account this charge was sent to (the largest part, when split).")
    allocation_summary = fields.Text(
        string="Split between accounts", readonly=True,
        help="One card payment deposited in several accounts: what each one receives.")
    loose_payment = fields.Boolean(
        string="Taken on the terminal by itself", readonly=True,
        help="The processor did not tie this card payment to the charge Odoo sent: the terminal took it on its own (the "
             "amount typed on the terminal, or a card tried again). It is refunded on the terminal, not from Odoo.")
    offered_payment = fields.Json(
        readonly=True, copy=False,
        help="A card payment the terminal took on its own right before this charge, offered to the cashier.")
    offer_answered = fields.Boolean(readonly=True, copy=False,
                                    help="The cashier already said whether a payment taken on the terminal pays this sale.")

    @api.depends('card_type')
    def _compute_card_funding(self):
        for charge in self:
            kind = (charge.card_type or '').upper()
            charge.card_funding = ('prepaid' if 'PREPAID' in kind else 'debit' if 'DEBIT' in kind
                                   else 'credit' if 'CREDIT' in kind else False)

    def _compute_pos_payment(self):
        payments = self.env['pos.payment'].sudo().search([('transaction_id', 'in', [c.payment_id for c in self if c.payment_id])])
        for charge in self:
            payment = payments.filtered(
                lambda p: charge.payment_id and p.transaction_id == charge.payment_id and p.payment_method_id == charge.payment_method_id)[:1]
            charge.pos_payment_id = payment
            charge.sale_order_id = payment.pos_order_id or charge.pos_order_id
            charge.without_sale = charge.state == 'confirmed' and not charge.sale_order_id

    def _search_without_sale(self, operator, value):
        if operator not in ('=', '!=') or not isinstance(value, bool):
            raise UserError(_("Unsupported search on \"Paid without a sale\"."))
        self.env['pos.payment'].flush_model(['transaction_id', 'payment_method_id'])
        self.flush_model(['state', 'pos_order_id', 'payment_id', 'payment_method_id', 'create_date'])
        self.env.cr.execute("""
            SELECT charge.id
              FROM pos_xpago_charge charge
             WHERE charge.state = 'confirmed'
               AND charge.pos_order_id IS NULL
               AND charge.create_date < %s
               AND NOT EXISTS (SELECT 1 FROM pos_payment payment
                                WHERE payment.transaction_id = charge.payment_id
                                  AND payment.payment_method_id = charge.payment_method_id)
        """, [fields.Datetime.now() - ORPHAN_GRACE])
        ids = [row[0] for row in self.env.cr.fetchall()]
        positive = (operator == '=') == value
        return [('id', 'in' if positive else 'not in', ids)]

    # === CREATE AND READ BACK === #

    @api.model
    def _xpago_create(self, method, provider, amount, session, order_uuid, order=None, account=None, tip_amount=0.0,
                      terms=None, collect_tip=False, allocations=None):
        """amount is the sale; tip_amount a tip the till already took (charged on top, no tip screen); collect_tip
        has the terminal ask the customer instead. terms: the months the terminal may offer (1 = single payment).
        allocations: the split of this one charge between deposit accounts (provider._xpago_allocations)."""
        if amount <= 0:
            raise UserError(_("XPago terminals only charge positive amounts."))
        config = session.config_id
        currency = config.currency_id or method.company_id.currency_id or self.env.company.currency_id
        if allocations and provider._xpago_dollar_sale(currency, method.company_id or self.env.company):
            # A sale in dollars is not split between accounts: it goes whole to the account of its largest part.
            account, allocations = max(allocations, key=lambda a: a['amount'])['account'], None
        external_id = f"odoo-pos{config.id or 0}-{(order_uuid or '')[:8]}-{uuid.uuid4().hex[:6]}"
        charge = self.create({
            'external_id': external_id,
            'amount': currency.round(amount),
            'currency_id': currency.id,
            'company_id': (method.company_id or self.env.company).id,
            'payment_method_id': method.id,
            'provider_id': provider.id,
            'session_id': session.id,
            'config_id': config.id,
            'order_uuid': order_uuid,
            'terminal_serial': method.xpago_terminal_serial,
            'pos_order_id': order.id if order else False,
            'bank_account_id': (max(allocations, key=lambda a: a['amount'])['account'].id if allocations
                                else account.id if account else False),
            'allocation_summary': '\n'.join(f"{a['account'].name}: {a['amount']:,.2f}" for a in allocations)
            if allocations else False,
        })
        body = {
            'amount': charge.amount,
            **provider._xpago_currency_fields(currency, method.company_id or self.env.company),
            'reference': external_id,
            'terminal_serial': method.xpago_terminal_serial,
        }
        if allocations:
            body['allocations'] = provider._xpago_allocations_payload(allocations)
        elif account:
            body['deposit_account_id'] = account.xpago_id
        if config.xpago_print_on_terminal or config.xpago_receipt_to_terminal:
            # Odoo's receipt goes first, the voucher right under it (or alone 60 seconds after the approval).
            body['print_voucher'] = False
        if config.xpago_return_to_odoo:
            body['return_app_id'] = const.TERMINAL_APP_ID
        if tip_amount and tip_amount > 0:
            body['tip_amount'] = currency.round(tip_amount)
        elif collect_tip:
            body['collect_tip'] = True
        # The months the provider allows for this amount («Months without interest by amount») bound every terminal
        # charge, as they bound the online checkout.
        terms = provider._xpago_terms_within(amount, terms or None)
        if config and config.xpago_installment_pricing == 'per_term' and terms and len(terms) > 1:
            # Several plans reach the terminal (kiosk, or a register where the cashier did not choose): the terminal
            # charges them one way only, so it offers only the months this business pays.
            terms = [t for t in terms if t == 1 or t in config._xpago_free_terms()] or [1]
        pricing = provider._xpago_pricing_fields(
            config._xpago_installment_pricing(provider, terms) if config else provider.xpago_installment_pricing,
            currency, method.company_id or self.env.company)
        if terms:
            body['installments'] = terms
        if pricing and terms != [1]:
            # The customer pays the months: the terminal shows each plan's price and charges the one chosen.
            body.update(pricing)
            charge.installment_pricing = pricing['installment_pricing']
        try:
            remote = provider._send_api_request('POST', '/v1/terminal-charges', json=body, idempotency_key=external_id)
        except ValidationError as error:
            raise UserError(_("XPago did not send the charge to the terminal.\n%s", error)) from error
        charge._xpago_apply(remote)
        return charge

    def _xpago_refresh(self):
        """Ask XPago for the charges still open. Returns the ones whose state changed."""
        changed = self.browse()
        for charge in self.filtered(lambda c: c.state not in FINAL_STATES and c.xpago_id):
            try:
                remote = charge.provider_id._send_api_request('GET', f'/v1/terminal-charges/{charge.xpago_id}')
            except ValidationError as error:
                _logger.warning("XPago: could not read the charge %s: %s", charge.external_id, error)
                continue
            if charge._xpago_apply(remote):
                changed |= charge
        changed._xpago_on_state_changed()
        return changed

    def _xpago_cancel(self):
        self.ensure_one()
        if self.state in FINAL_STATES:
            return
        try:
            remote = self.provider_id._send_api_request('POST', f'/v1/terminal-charges/{self.xpago_id}/cancel')
        except ValidationError:
            # Already paid or gone on the terminal: what XPago says now is what stays.
            self._xpago_refresh()
            return
        if self._xpago_apply(remote):
            self._xpago_on_state_changed()

    def _xpago_late(self, now=None):
        """Still waiting for the card past the time its payment method allows."""
        self.ensure_one()
        timeout = self.payment_method_id.xpago_card_timeout
        now = now or fields.Datetime.now()
        return self.state == 'pending' and timeout > 0 and (now - self.create_date).total_seconds() >= timeout

    def _xpago_cancel_if_late(self, force=False):
        """Cancel the charges nobody paid in time. XPago is asked first: a card presented right at the end is paid,
        not cancelled. ``force``: the point of sale counted the time itself (its clock may run a little ahead)."""
        for charge in self.filtered(lambda c: c.state == 'pending'):
            charge._xpago_refresh()
            if charge.state != 'pending' or not (force or charge._xpago_late()):
                continue
            charge._xpago_find_loose_payment()
            if charge.state != 'pending':
                continue
            if force and charge.offered_payment and not charge.offer_answered:
                continue  # the register asks the cashier first; once she answers, its next ask cancels
            charge._xpago_cancel()
            if charge.state == 'cancelled':
                charge.timed_out = True
                _logger.info("XPago: charge %s cancelled, no card in %s s", charge.external_id,
                             charge.payment_method_id.xpago_card_timeout)

    def _xpago_find_loose_payment(self):
        """Look among the card payments made since this charge for one the processor did not tie to any charge, taken
        by this charge's terminal (a foreign card goes through another acquirer and loses its charge: LAMUR 20-nov,
        $990). A payment taken on the terminal shortly before this charge, that no charge claims, is offered to the
        cashier instead (LAMUR 29-nov). Never raises: without an answer the charge stays as it is."""
        self.ensure_one()
        if not self.terminal_serial or not self.create_date:
            return
        since = (self.create_date - timedelta(minutes=1)).strftime('%Y-%m-%dT%H:%M:%S.000Z')
        try:
            answer = self.provider_id._send_api_request(
                'GET', '/v1/payments', params={'created_from': since, 'status': ['paid'], 'limit': 100})
        except ValidationError as error:
            _logger.warning("XPago: could not list the payments for the charge %s: %s", self.external_id, error)
            return
        for payment in (answer or {}).get('data') or []:
            taken = self._xpago_take_loose_payment(self.provider_id, payment)
            if taken == self:
                return
            if not taken:
                self._xpago_offer(payment)

    @api.model
    def _xpago_is_loose(self, payment):
        """A paid card payment the processor did not tie to anything, but that says which terminal took it."""
        if not isinstance(payment, dict) or not payment.get('id') or payment.get('status') != 'paid' \
                or not payment.get('card_present') or not payment.get('terminal_serial'):
            return False
        return not any(payment.get(field) for field in (
            'terminal_charge_id', 'checkout_id', 'saved_card_id', 'payment_link_id', 'subscription_id'))

    @api.model
    def _xpago_unclaimed(self, provider, payment_id):
        """No charge and no payment of the point of sale holds this processor payment yet."""
        return not self.search_count([('provider_id', '=', provider.id), ('payment_id', '=', payment_id)]) \
            and not self.env['pos.payment'].sudo().search_count([('transaction_id', '=', payment_id)])

    @api.model
    def _xpago_payment_matches(self, payment, amount, tip_amount, currency):
        """The payment is of this amount: the sale alone, or the sale plus its tip."""
        payment = _in_sale_currency(payment, currency)
        paid, charged = payment.get('amount'), payment.get('charged_amount')
        # A plan with interest charged more than the sale: what the months added is not the sale's.
        surcharge = (payment.get('pricing') or {}).get('surcharge_amount') or 0.0
        if surcharge and isinstance(paid, (int, float)):
            paid -= surcharge
        if surcharge and isinstance(charged, (int, float)):
            charged -= surcharge
        totals = (amount, amount + (tip_amount or 0.0))
        return (isinstance(paid, (int, float)) and any(not currency.compare_amounts(paid, total) for total in totals)) \
            or (isinstance(charged, (int, float)) and not currency.compare_amounts(charged, totals[1]))

    @api.model
    def _xpago_loose_target(self, provider, payment):
        """The charge a loose payment belongs to: the one sent last to its terminal before it, when that charge is
        recent, has no payment yet and is of the same amount. Nothing otherwise."""
        none = self.browse()
        if not self._xpago_is_loose(payment):
            return none
        paid_at = _parse_datetime(payment.get('created_at'))
        if not paid_at or not self._xpago_unclaimed(provider, payment['id']):
            return none
        charge = self.search([
            ('provider_id', '=', provider.id),
            ('terminal_serial', '=', payment['terminal_serial']),
            ('create_date', '<=', paid_at),
            ('create_date', '>=', paid_at - LOOSE_WINDOW),
        ], order='create_date desc, id desc', limit=1)
        if not charge or charge.payment_id or charge.state not in ('pending', 'cancelled', 'expired'):
            return none
        if not self._xpago_payment_matches(payment, charge.amount, charge.tip_amount, charge.currency_id):
            return none
        return charge

    @api.model
    def _xpago_take_loose_payment(self, provider, payment):
        """A card payment the processor did not tie to any charge, but that says which terminal took it: it pays the
        charge sent last to that terminal before it, when that charge is recent, has no payment yet and is of the
        same amount. Returns that charge, or nothing."""
        charge = self._xpago_loose_target(provider, payment)
        if not charge:
            return charge
        charge._xpago_apply_payment(payment)
        _logger.info("XPago: payment %s, not tied to a charge by the processor, pays the charge %s of terminal %s",
                     payment['id'], charge.external_id, charge.terminal_serial)
        charge._xpago_on_state_changed()
        return charge

    def _xpago_apply_payment(self, payment):
        """This charge is paid by a card payment the terminal took on its own."""
        self.ensure_one()
        payment = _in_sale_currency(payment, self.currency_id)
        self._xpago_apply({'status': 'paid', 'payment': {
            field: payment.get(field) for field in
            ('id', 'operation_code', 'authorization_code', 'card', 'charged_amount', 'tip_amount', 'installments',
             'pricing')}})
        self.write({'timed_out': False, 'loose_payment': True})

    # === A CARD PAYMENT TYPED ON THE TERMINAL BEFORE THE CHARGE === #

    @api.model
    def _xpago_offer_view(self, payment):
        card = payment.get('card') or {}
        return {
            'payment_id': payment['id'],
            'amount': payment.get('charged_amount') or payment.get('amount') or 0.0,
            'card_brand': card.get('brand') or '',
            'card_no': card.get('last4') or '',
            'created_at': payment.get('created_at') or '',
        }

    def _xpago_offerable(self, payment):
        """A loose payment this waiting register charge can offer to the cashier: taken by its terminal shortly
        before it, of its amount, claimed by no charge (the forward rule had none for it)."""
        self.ensure_one()
        if self.state != 'pending' or self.pos_order_id or self.offer_answered or self.offered_payment:
            return False
        if not self._xpago_is_loose(payment) or payment['terminal_serial'] != self.terminal_serial:
            return False
        paid_at = _parse_datetime(payment.get('created_at'))
        if not paid_at or not (self.create_date - OFFER_WINDOW <= paid_at <= self.create_date):
            return False
        return self._xpago_payment_matches(payment, self.amount, self.tip_amount, self.currency_id) \
            and self._xpago_unclaimed(self.provider_id, payment['id'])

    def _xpago_offer(self, payment):
        """Offer the payment to the cashier of this waiting charge. True when it is offered."""
        self.ensure_one()
        if not self._xpago_offerable(payment):
            return False
        self.offered_payment = self._xpago_offer_view(payment)
        _logger.info("XPago: payment %s, taken on terminal %s before the charge %s, is offered to the cashier",
                     payment['id'], self.terminal_serial, self.external_id)
        return True

    @api.model
    def _xpago_offer_to_waiting_charge(self, provider, payment):
        """A loose payment no charge claims (it came before any charge): the register charge of its terminal sent
        just after it and still waiting for the card offers it to the cashier. Returns that charge, or nothing."""
        none = self.browse()
        paid_at = _parse_datetime(payment.get('created_at')) if isinstance(payment, dict) else False
        if not paid_at or not self._xpago_is_loose(payment):
            return none
        for charge in self.search([
            ('provider_id', '=', provider.id),
            ('terminal_serial', '=', payment['terminal_serial']),
            ('state', '=', 'pending'),
            ('pos_order_id', '=', False),
            ('create_date', '>=', paid_at),
            ('create_date', '<=', paid_at + OFFER_WINDOW),
        ], order='create_date desc, id desc'):
            if charge._xpago_offer(payment):
                return charge
        return none

    def _xpago_take_offered(self, payment):
        """The cashier says the payment taken on the terminal pays this waiting charge: the charge is cancelled on
        the terminal, so it stops asking for the card, and the payment pays it. When the terminal had just charged
        the card for this charge, that charge stays as it is and the earlier payment is left without a sale.
        Returns True when the earlier payment pays the charge."""
        self.ensure_one()
        self._xpago_cancel()
        if self.state == 'pending':
            raise UserError(_("The terminal did not let Odoo stop its wait for the card. Cancel the charge on the "
                              "terminal, then answer again."))
        self.offer_answered = True
        if self.state == 'confirmed' and self.payment_id:
            _logger.warning("XPago: charge %s was paid on the terminal too; payment %s stays without a sale",
                            self.external_id, payment['id'])
            return False
        if self.state not in ('cancelled', 'expired'):
            return False
        self._xpago_apply_payment(payment)
        _logger.info("XPago: the cashier took payment %s, typed on terminal %s, for the charge %s",
                     payment['id'], self.terminal_serial, self.external_id)
        self._xpago_on_state_changed()
        return True

    @api.model
    def _xpago_create_from_payment(self, method, provider, session, order_uuid, payment, amount):
        """The cashier says a payment taken on the terminal before anything was sent pays the sale: a paid charge
        records it, and nothing goes to the terminal."""
        config = session.config_id
        currency = config.currency_id or method.company_id.currency_id or self.env.company.currency_id
        charge = self.create({
            'external_id': f"odoo-pos{config.id or 0}-{(order_uuid or '')[:8]}-t{uuid.uuid4().hex[:5]}",
            'amount': currency.round(amount),
            'currency_id': currency.id,
            'company_id': (method.company_id or self.env.company).id,
            'payment_method_id': method.id,
            'provider_id': provider.id,
            'session_id': session.id,
            'config_id': config.id,
            'order_uuid': order_uuid,
            'terminal_serial': method.xpago_terminal_serial,
            'offer_answered': True,
        })
        charge._xpago_apply_payment(payment)
        _logger.info("XPago: the cashier took payment %s, typed on terminal %s, for the sale %s",
                     payment['id'], charge.terminal_serial, order_uuid)
        charge._xpago_on_state_changed()
        return charge

    def _xpago_apply(self, remote):
        """Map XPago's answer onto the charge; True when its state changed."""
        self.ensure_one()
        state = {'paid': 'confirmed', 'canceled': 'cancelled', 'expired': 'expired', 'refunded': 'refunded'}.get(
            remote.get('status'), 'pending')
        if self.state == 'refunded':
            state = 'refunded'  # a refund is final, whatever an older answer says
        values = {}
        if remote.get('id') and not self.xpago_id:
            values['xpago_id'] = remote['id']
        if remote.get('terminal_app_url') and remote['terminal_app_url'] != self.terminal_app_url:
            values['terminal_app_url'] = remote['terminal_app_url']
        if remote.get('expires_at'):
            values['expires_at'] = _parse_datetime(remote['expires_at'])
        if remote.get('refunded_at') and not self.refunded_at:
            values['refunded_at'] = _parse_datetime(remote['refunded_at'])
        if state != self.state:
            values['state'] = state
        payment = _in_sale_currency(remote.get('payment') or {}, self.currency_id)
        if state in ('confirmed', 'refunded') and payment and not self.payment_id:
            card = payment.get('card') or {}
            values.update({
                'payment_id': payment.get('id') or False,
                'operation_code': payment.get('operation_code') or False,
                'authorization_code': payment.get('authorization_code') or False,
                'card_brand': card.get('brand') or False,
                'card_type': card.get('funding') or False,
                'card_no': card.get('last4') or False,
                'issuer_bank': card.get('issuer') or False,
                'entry_mode': card.get('entry_mode') or False,
            })
            for field in ('charged_amount', 'tip_amount'):
                if isinstance(payment.get(field), (int, float)):
                    values[field] = payment[field]
            surcharge = (payment.get('pricing') or {}).get('surcharge_amount')
            if isinstance(surcharge, (int, float)) and surcharge > 0:
                values['surcharge_amount'] = surcharge
            if isinstance(payment.get('installments'), int) and payment['installments'] > 1:
                values['terms'] = payment['installments']
        if values:
            self.write(values)
        return 'state' in values

    def _xpago_refund(self):
        """Give the whole charge back to the same card. XPago refunds a terminal charge the same day only."""
        self.ensure_one()
        if self.state != 'confirmed':
            raise UserError(_("Only a paid terminal charge can be refunded."))
        if self.loose_payment or not self.xpago_id:
            # Odoo refunds a charge through the charge it sent; this card payment was taken on the terminal on its
            # own, so only the terminal can give it back.
            refusal = UserError(_("This card payment was taken on the terminal on its own, so Odoo cannot give it "
                                  "back. Refund it on the terminal (Transactions › the charge › Refund charge)."))
            refusal.xpago_code = 'refund_on_terminal'
            raise refusal
        try:
            answer = self.provider_id._send_api_request('POST', f'/v1/terminal-charges/{self.xpago_id}/refund',
                                                        idempotency_key=f'refund-{self.external_id}')
        except ValidationError as error:
            # Refunded meanwhile on the terminal app or the dashboard: done, nothing more to send.
            if self._xpago_read_refunded():
                return {}
            refusal = UserError(_("XPago did not refund the charge.\n%s", error))
            refusal.xpago_code = getattr(error, 'xpago_code', None)
            raise refusal from error
        self.write({'state': 'refunded', 'refunded_at': fields.Datetime.now()})
        return answer

    def _xpago_read_refunded(self):
        """Ask XPago whether this paid charge was refunded outside Odoo (terminal app, dashboard). True when it was."""
        self.ensure_one()
        if self.loose_payment or not self.xpago_id:
            return self._xpago_read_payment_refunded()
        try:
            remote = self.provider_id._send_api_request('GET', f'/v1/terminal-charges/{self.xpago_id}')
        except ValidationError as error:
            _logger.warning("XPago: could not read the charge %s: %s", self.external_id, error)
            return False
        if remote.get('status') != 'refunded':
            return False
        self._xpago_apply(remote)
        if not self.refunded_at:
            self.refunded_at = fields.Datetime.now()
        return self.state == 'refunded'

    def _xpago_read_payment_refunded(self):
        """The same, for a card payment taken on the terminal on its own: its payment says it."""
        self.ensure_one()
        if not self.payment_id:
            return False
        try:
            payment = self.provider_id._send_api_request('GET', f'/v1/payments/{self.payment_id}')
        except ValidationError as error:
            _logger.warning("XPago: could not read the payment of the charge %s: %s", self.external_id, error)
            return False
        if not isinstance(payment, dict) or payment.get('status') != 'refunded':
            return False
        self.write({'state': 'refunded',
                    'refunded_at': _parse_datetime(payment.get('refunded_at')) or fields.Datetime.now()})
        return True

    def action_xpago_refund(self):
        """Back office: refund a charge paid today, for example a sale cancelled after paying."""
        if not self.env.user.has_group('point_of_sale.group_pos_manager'):
            raise UserError(_("Only point of sale managers can refund terminal charges."))
        for charge in self:
            charge.sudo()._xpago_refund()
        return True

    def _xpago_on_state_changed(self):
        self._xpago_complete_orders()
        for charge in self.filtered(lambda c: c.state == 'confirmed' and not c.notified):
            if charge._xpago_sale_tells_it():
                continue  # The notice of its sale tells it, with the sale (see _xpago_notify_orphans).
            charge._xpago_notify_alone()

    def _xpago_notice_provider(self):
        self.ensure_one()
        company = self.config_id.company_id or self.payment_method_id.company_id or self.provider_id.company_id
        return self.env['payment.provider']._xpago_notice_provider(company) or self.provider_id

    def _xpago_sale_tells_it(self):
        """With "Notify every payment", the sale this charge pays is told with its products, so the charge waits for
        it instead of being told alone first."""
        self.ensure_one()
        provider = self._xpago_notice_provider()
        methods = provider.xpago_notify_pos_method_ids
        return provider._xpago_notifies_everything() and (not methods or self.payment_method_id in methods)

    def _xpago_notify_alone(self):
        self.ensure_one()
        self.notified = True
        self._xpago_notice_provider()._xpago_send_notice(lambda env, c=self: c.with_env(env)._xpago_notice())

    def _xpago_notice(self):
        env = self.env
        currency = self.currency_id
        rows = [
            (env._("How it was paid"), _join(
                self.payment_method_id.name, _card(self.card_brand, self.card_no),
                self._xpago_terms_text())),
            (env._("Where"), env._("Terminal at %s", self.config_id.name) if self.config_id else ''),
            (env._("Deposited in"), self.bank_account_id.name),
        ]
        note = env._("No sale on the register uses this payment yet.") if self._xpago_sale_tells_it() else None
        title = env._("Payment received: %s", format_amount(env, self.charged_amount or self.amount, currency))
        return title, rows, (), note

    @api.model
    def _xpago_notify_orphans(self):
        """The charges that waited for their sale and got none in time are told alone."""
        now = fields.Datetime.now()
        for charge in self.sudo().search([('state', '=', 'confirmed'), ('notified', '=', False),
                                          ('create_date', '>', now - timedelta(days=1)),
                                          ('create_date', '<=', now - CHARGE_WAITS_FOR_ITS_SALE)]):
            if not charge.pos_payment_id:
                charge._xpago_notify_alone()

    def _xpago_complete_orders(self):
        """Hook for orders a charge pays by itself (self-order kiosk)."""

    def _xpago_payment_values(self):
        """The card of an approved charge, as the point of sale payment stores it."""
        self.ensure_one()
        return {
            'transaction_id': self.payment_id or '',
            'payment_ref_no': self.operation_code or '',
            'payment_method_authcode': self.authorization_code or '',
            'card_type': self.card_type or '',
            'card_brand': self.card_brand or '',
            'card_no': self.card_no or '',
            'payment_method_issuer_bank': self.issuer_bank or '',
            'payment_method_payment_mode': self.entry_mode or '',
            'xpago_terms': self.terms if self.terms > 1 else 0,
            'xpago_with_interest': bool(self.surcharge_amount),
        }

    def _xpago_terms_text(self):
        self.ensure_one()
        if self.terms <= 1:
            return ''
        if self.surcharge_amount:
            return self.env._("%s months with interest", self.terms)
        return self.env._("%s months without interest", self.terms)

    def _xpago_surcharge_view(self):
        """The line the sale gets for what the customer paid for the months, or nothing."""
        self.ensure_one()
        if self.state != 'confirmed' or not self.surcharge_amount:
            return {}
        product = self.provider_id._xpago_installment_product()
        return {'amount': self.surcharge_amount, 'product_id': product.id if product else False,
                'terms': self.terms}

    def _xpago_public_view(self):
        """What the point of sale sees of the charge."""
        self.ensure_one()
        return {
            'id': self.id,
            'xpago_id': self.xpago_id,
            'state': self.state,
            'terminal_app_url': self.terminal_app_url or False,
            'expires_at': fields.Datetime.to_string(self.expires_at) if self.expires_at else False,
            'payment': self._xpago_payment_values() if self.state == 'confirmed' else {},
            'tip_amount': self.tip_amount or 0.0,
            'charged_amount': self.charged_amount or 0.0,
            'surcharge': self._xpago_surcharge_view(),
            'timed_out': self.timed_out,
            'offer': self.offered_payment if self.state == 'pending' and not self.offer_answered else False,
        }

    @api.model
    def _xpago_cron_refresh(self):
        """Read back the charges left open (a closed browser, a lost connection), and expire the old ones."""
        open_charges = self.search([('state', '=', 'pending'), ('create_date', '>', fields.Datetime.now() - timedelta(days=2))])
        open_charges._xpago_refresh()
        # A self-order kiosk's charge (it has its order) keeps the kiosk's own time limit.
        open_charges.filtered(lambda c: not c.pos_order_id and c._xpago_late())._xpago_cancel_if_late()
        self._xpago_notify_orphans()
        # The paid ones of the last day too: a refund made on the terminal app shows up here.
        for charge in self.sudo().search([('state', '=', 'confirmed'), ('create_date', '>', fields.Datetime.now() - timedelta(days=1))]):
            charge._xpago_read_refunded()
        self.search([('state', '=', 'pending'), ('create_date', '<=', fields.Datetime.now() - timedelta(days=2))]).write(
            {'state': 'expired'})


def _parse_datetime(value):
    try:
        return datetime.fromisoformat(value.replace('Z', '+00:00')).replace(tzinfo=None)
    except (TypeError, ValueError):
        return False
