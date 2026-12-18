import base64
import io
import logging
from datetime import timedelta
from urllib.parse import quote

from PIL import Image

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

from odoo.addons.xpago.models.pos_xpago_charge import LOOSE_WINDOW, OFFER_WINDOW, _parse_datetime

_logger = logging.getLogger(__name__)

# The terminal's paper: 58 mm at 8 dots per millimetre.
RECEIPT_WIDTH = 384
RECEIPT_MAX_BASE64 = 512 * 1024


def _receipt_png(image):
    """The receipt the register drew (base64 PNG or JPEG, with or without its data: prefix) as the terminal wants it:
    a black and white PNG 384 dots wide, in base64."""
    raw = base64.b64decode(image.split(',', 1)[1] if image.startswith('data:') else image)
    picture = Image.open(io.BytesIO(raw))
    picture.load()
    if picture.mode in ('RGBA', 'LA', 'P'):
        background = Image.new('RGB', picture.size, 'white')
        background.paste(picture.convert('RGBA'), mask=picture.convert('RGBA').split()[-1])
        picture = background
    picture = picture.convert('L')
    if picture.width != RECEIPT_WIDTH:
        picture = picture.resize((RECEIPT_WIDTH, max(1, round(picture.height * RECEIPT_WIDTH / picture.width))),
                                 Image.LANCZOS)
    picture = picture.point(lambda value: 255 if value > 160 else 0).convert('1')
    out = io.BytesIO()
    picture.save(out, format='PNG', optimize=True)
    encoded = base64.b64encode(out.getvalue()).decode()
    if len(encoded) > RECEIPT_MAX_BASE64:
        raise UserError(_("The receipt is too long for the terminal."))
    return encoded


class PosPaymentMethod(models.Model):
    _inherit = 'pos.payment.method'

    xpago_provider_id = fields.Many2one(
        'payment.provider', string="XPago account", domain="[('code', '=', 'xpago')]",
        default=lambda self: self.env['payment.provider'].search(
            [('code', '=', 'xpago'), ('company_id', 'in', self.env.company.parent_ids.ids)], order='company_id desc', limit=1),
        help="The XPago account this terminal charges with: its XPago key and whether it is in test mode.",
    )
    xpago_terminal_serial = fields.Char(
        string="Terminal S/N", help="The serial number on the back of the terminal (after S/N).",
    )
    xpago_open_terminal_app = fields.Boolean(
        string="Odoo runs on this terminal",
        help="Bring the charge app to the front when the point of sale runs on the terminal itself.",
    )
    xpago_wake_terminal = fields.Boolean(
        string="Open the charge app on the terminal", default=True,
        help="When the point of sale sends an amount, the terminal opens its charge app by itself, whatever it is "
             "showing. Needs the Odoo app on the terminal (it is on by default there).",
    )
    xpago_card_timeout = fields.Integer(
        string="Cancel the charge after (seconds)", default=120,
        help="When the customer does not present the card in this time, the charge is cancelled on the terminal and "
             "the cashier is told. 0: wait until the terminal gives up.",
    )

    xpago_choose_account = fields.Boolean(
        string="The cashier chooses the account",
        help="Before sending the amount to the terminal, the cashier picks the deposit account; this terminal's account comes selected.",
    )

    def _get_payment_terminal_selection(self):
        return super()._get_payment_terminal_selection() + [('xpago', "XPago")]

    @api.model
    def _load_pos_data_fields(self, config_id):
        return super()._load_pos_data_fields(config_id) + [
            'xpago_open_terminal_app', 'xpago_choose_account', 'xpago_card_timeout']

    @api.constrains('use_payment_terminal', 'xpago_provider_id', 'xpago_terminal_serial')
    def _check_xpago_terminal(self):
        for method in self.filtered(lambda m: m.use_payment_terminal == 'xpago'):
            if not method.xpago_provider_id or not method.xpago_terminal_serial:
                raise UserError(_("Choose the XPago account and write the serial number of the terminal."))

    def _xpago_check_access(self):
        self.ensure_one()
        if not self.env.user.has_group('point_of_sale.group_pos_user'):
            raise AccessError(_("Only point of sale users can charge on XPago terminals."))
        if self.use_payment_terminal != 'xpago':
            raise UserError(_("This payment method does not use an XPago terminal."))
        provider = self.sudo().xpago_provider_id
        if provider.state == 'disabled':
            raise UserError(_("XPago is disabled. An administrator can enable it in the XPago payment provider."))
        return provider

    def _xpago_charge_account(self, provider, chosen_id=None, rule_account_id=None):
        """The cashier's choice when this terminal lets her choose, else the account of the payment rules of the sale
        (empty: the XPago default account)."""
        Account = self.env['payment.xpago.bank.account'].sudo()
        chosen = Account.browse(int(chosen_id)).exists() if chosen_id and self.xpago_choose_account else Account
        rule_account = Account.browse(int(rule_account_id)).exists() if rule_account_id else Account
        # Only an account a payment rule names can come from the plan of the register.
        if rule_account and not self.env['payment.xpago.rule'].sudo().search_count(
                [('bank_account_id', '=', rule_account.id)], limit=1):
            rule_account = Account
        for account in (chosen, rule_account):
            if provider._xpago_bank_account_id(account):
                return account
        return Account

    def _xpago_charge(self, charge_id):
        charge = self.env['pos.xpago.charge'].sudo().browse(int(charge_id)).exists()
        if not charge or charge.payment_method_id != self:
            raise UserError(_("This XPago charge does not exist."))
        return charge

    # Called by the point of sale

    def xpago_create_charge(self, data):
        """Send the amount to the terminal. Returns the charge as the point of sale sees it."""
        provider = self._xpago_check_access()
        uuid = data.get('order_uuid') or ''
        # A sale never has two charges alive on the terminal: the ones of this sale still open (the register reloaded
        # or gave up while waiting) are asked to XPago and cancelled first. A card approved in the meantime shows up
        # as paid here instead of being charged again.
        self._xpago_close_open_charges(uuid)
        paid = self._xpago_charge_paid_unused(uuid, (data.get('amount') or 0.0) + (data.get('tip_amount') or 0.0),
                                              taken=data.get('taken_payment_ids'))
        if paid:
            # «Retry» after the register gave up on a card that was approved after all: that charge pays the sale,
            # and nothing goes to the terminal again.
            return paid._xpago_public_view()
        skipped = [p for p in data.get('skip_payment_ids') or [] if isinstance(p, str)]
        if data.get('skip_payment_ids') is None:
            earlier = self._xpago_earlier_terminal_payment(provider, data)
            if earlier is not None:
                return earlier
        session = self.env['pos.session'].browse(data.get('session_id')).exists()
        account = self._xpago_charge_account(provider, data.get('bank_account_id'), data.get('rule_account_id'))
        terms = [int(t) for t in data.get('terms') or [] if isinstance(t, (int, float)) and int(t) >= 1]
        # The cashier who picks the account by hand sends the whole charge there.
        allocations = None if data.get('bank_account_id') else self._xpago_charge_allocations(
            provider, data.get('allocations'), data.get('amount') or 0.0)
        charge = self.env['pos.xpago.charge'].sudo()._xpago_create(
            self.sudo(), provider, data.get('amount') or 0.0, session, data.get('order_uuid') or '', account=account,
            tip_amount=data.get('tip_amount') or 0.0, terms=terms, allocations=allocations,
            collect_tip=session.config_id.xpago_tip_mode == 'terminal' and data.get('ask_tip', True) is not False)
        if skipped:
            charge.offer_answered = True  # the cashier already said the earlier payment is not this sale's
        return charge._xpago_public_view()

    def _xpago_earlier_terminal_payment(self, provider, data):
        """Before sending the amount: a card payment this terminal took on its own in the last minutes, of this
        amount and in no sale (the cashier typed it on the terminal: LAMUR 29-nov, $2,750). When it belongs to an
        earlier charge of this same sale it pays the sale; otherwise the register asks the cashier
        (``{'state': 'offer', 'offer': …}``). None when there is none, or XPago does not answer: the charge goes out."""
        Charge = self.env['pos.xpago.charge'].sudo()
        uuid = data.get('order_uuid') or ''
        currency = self.company_id.currency_id or self.env.company.currency_id
        amount, tip = data.get('amount') or 0.0, data.get('tip_amount') or 0.0
        if amount <= 0 or not self.xpago_terminal_serial:
            return None  # the charge itself refuses it
        taken = {t for t in data.get('taken_payment_ids') or [] if isinstance(t, str)}
        now = fields.Datetime.now()
        since = (now - OFFER_WINDOW).strftime('%Y-%m-%dT%H:%M:%S.000Z')
        try:
            answer = provider._xpago_make_request(
                'GET', '/v1/payments', params={'created_from': since, 'status': ['paid'], 'limit': 100})
        except ValidationError:
            return None  # never stop a charge for this
        payments = [p for p in (answer or {}).get('data') or [] if isinstance(p, dict)]
        for payment in sorted(payments, key=lambda p: p.get('created_at') or '', reverse=True):
            if not Charge._xpago_is_loose(payment) or payment['terminal_serial'] != self.xpago_terminal_serial \
                    or payment['id'] in taken or not Charge._xpago_payment_matches(payment, amount, tip, currency) \
                    or not self._xpago_recent(payment, now - OFFER_WINDOW) \
                    or not Charge._xpago_unclaimed(provider, payment['id']):
                continue
            target = Charge._xpago_loose_target(provider, payment)
            if target:
                if target.order_uuid == uuid and target.payment_method_id == self:
                    Charge._xpago_take_loose_payment(provider, payment)
                    return target._xpago_public_view()
                continue  # it belongs to the charge of another sale
            return {'state': 'offer', 'offer': Charge._xpago_offer_view(payment)}
        return None

    @api.model
    def _xpago_recent(self, payment, since):
        paid_at = _parse_datetime(payment.get('created_at'))
        return bool(paid_at) and paid_at >= since

    def xpago_take_terminal_payment(self, data):
        """The cashier says a card payment the terminal took on its own pays this sale. ``payment_id``; with
        ``charge_id`` the charge still waiting for the card that offered it (Odoo cancels that wait); without it the
        payment was found before anything was sent, and ``order_uuid``, ``session_id`` and ``amount`` say the sale.
        Returns the paid charge as the point of sale sees it; ``double_payment`` when the terminal had just charged
        the card for that waiting charge too."""
        provider = self._xpago_check_access()
        Charge = self.env['pos.xpago.charge'].sudo()
        payment_id = str(data.get('payment_id') or '')
        gone = UserError(_("That payment of the terminal is no longer available: it is already in a sale, it was "
                           "refunded, or it is of another amount."))
        if not payment_id or payment_id in (data.get('taken_payment_ids') or []):
            raise gone
        try:
            payment = provider._xpago_make_request('GET', f'/v1/payments/{payment_id}')
        except ValidationError as error:
            raise UserError(_("XPago did not answer. Try again.\n%s", error)) from error
        if not isinstance(payment, dict) or payment.get('id') != payment_id or not Charge._xpago_is_loose(payment) \
                or payment['terminal_serial'] != self.xpago_terminal_serial \
                or not self._xpago_recent(payment, fields.Datetime.now() - LOOSE_WINDOW) \
                or not Charge._xpago_unclaimed(provider, payment_id):
            raise gone
        currency = self.company_id.currency_id or self.env.company.currency_id
        if data.get('charge_id'):
            charge = self._xpago_charge(data['charge_id'])
            if (charge.offered_payment or {}).get('payment_id') != payment_id \
                    or not Charge._xpago_payment_matches(payment, charge.amount, charge.tip_amount, currency):
                raise gone
            if not charge._xpago_take_offered(payment):
                return dict(charge._xpago_public_view(), double_payment=Charge._xpago_offer_view(payment))
            return charge._xpago_public_view()
        amount = data.get('amount') or 0.0
        if amount <= 0 or not Charge._xpago_payment_matches(payment, amount, data.get('tip_amount') or 0.0, currency):
            raise gone
        session = self.env['pos.session'].browse(data.get('session_id')).exists()
        charge = Charge._xpago_create_from_payment(self.sudo(), provider, session, data.get('order_uuid') or '',
                                                   payment, amount)
        return charge._xpago_public_view()

    def xpago_decline_terminal_payment(self, charge_id):
        """The cashier says the payment the terminal took on its own is not this sale's: keep waiting for the card."""
        self._xpago_check_access()
        charge = self._xpago_charge(charge_id)
        charge.offer_answered = True
        return charge._xpago_public_view()

    def _xpago_close_open_charges(self, uuid):
        """Ask XPago for the charges of this sale still waiting for the card and cancel them. Returns them."""
        if not uuid:
            return self.env['pos.xpago.charge']
        open_charges = self.env['pos.xpago.charge'].sudo().search(
            [('payment_method_id', '=', self.id), ('order_uuid', '=', uuid), ('state', '=', 'pending')])
        open_charges._xpago_refresh()
        for charge in open_charges.filtered(lambda c: c.state == 'pending'):
            charge._xpago_find_loose_payment()
            if charge.state == 'pending':
                charge._xpago_cancel()
        return open_charges

    def xpago_cancel_order_charges(self, data):
        """«Cancel» on a line the register no longer follows (it reloaded while waiting): cancel the charges of this
        sale still waiting on the terminal. Returns the approved one nobody uses yet, if the card was paid after all."""
        self._xpago_check_access()
        uuid = data.get('order_uuid') or ''
        self._xpago_close_open_charges(uuid)
        paid = self._xpago_charge_paid_unused(uuid, data.get('amount') or 0.0, taken=data.get('taken_payment_ids'))
        return paid._xpago_public_view() if paid else {'state': 'cancelled'}

    def _xpago_read_terminal(self):
        """This method's terminal as XPago has it: its id and what it may charge."""
        self.ensure_one()
        try:
            return self.xpago_provider_id._xpago_make_request(
                'GET', f'/v1/terminals/by-serial/{quote(self.xpago_terminal_serial.strip(), safe="")}')
        except ValidationError as error:
            raise UserError(_("XPago did not find the terminal %(serial)s in your account.\n%(error)s",
                              serial=self.xpago_terminal_serial, error=error)) from error

    def action_xpago_terminal_charges(self):
        self.ensure_one()
        return {**self.env['ir.actions.act_window']._for_xml_id('xpago.pos_xpago_terminal_charges_action'),
                'context': {'active_id': self.id, 'default_payment_method_id': self.id}}

    def xpago_send_receipt(self, payment_ids, image):
        """Odoo's receipt of a sale paid on an XPago terminal from a register that is not the terminal: the terminal
        prints it with the card voucher right under it. Only the first receipt of each paid charge, while the
        terminal still holds the voucher; a receipt that does not go through leaves the voucher printing alone."""
        self._xpago_check_access()
        charges = self.env['pos.xpago.charge'].sudo().search([
            ('payment_method_id', 'in', self.ids), ('payment_id', 'in', list(payment_ids or [])),
            ('state', '=', 'confirmed'), ('receipt_sent', '=', False), ('xpago_id', '!=', False),
            ('create_date', '>', fields.Datetime.now() - timedelta(minutes=30))])
        charges = charges.filtered(lambda c: c.config_id.xpago_receipt_to_terminal)
        if not charges or not image:
            return {'sent': 0}
        png = _receipt_png(image)
        sent = 0
        for charge in charges:
            charge.receipt_sent = True  # once, also when it fails: the terminal accepts a receipt only once
            try:
                charge.provider_id._xpago_make_request('POST', f'/v1/terminal-charges/{charge.xpago_id}/receipt',
                                                     json={'image': png})
                sent += 1
            except ValidationError as error:
                _logger.warning("XPago: the receipt of %s did not reach the terminal: %s", charge.external_id, error)
        return {'sent': sent}

    def xpago_charge_status(self, charge_id):
        self._xpago_check_access()
        charge = self._xpago_charge(charge_id)
        charge._xpago_refresh()
        return charge._xpago_public_view()

    def xpago_force_check(self, data):
        """«Force done» on an XPago line: Odoo asks XPago first. Returns the charge of this sale for this amount when
        XPago approved it and no payment of Odoo uses it yet; else only its state (``pending``, ``cancelled``…,
        ``unmatched`` for an approved charge of another amount or already used, ``none`` without a charge)."""
        self._xpago_check_access()
        uuid = data.get('order_uuid') or ''
        if not uuid:
            return {'state': 'none'}
        charges = self.env['pos.xpago.charge'].sudo().search(
            [('payment_method_id', '=', self.id), ('order_uuid', '=', uuid)], order='id desc', limit=10)
        if not charges:
            return {'state': 'none'}
        charges._xpago_refresh()
        paid = self._xpago_charge_paid_unused(uuid, data.get('amount') or 0.0, charges,
                                              taken=data.get('taken_payment_ids'))
        if paid:
            return paid._xpago_public_view()
        state = charges[0].state
        return {'state': 'unmatched' if state == 'confirmed' else state}

    def _xpago_charge_paid_unused(self, uuid, amount, charges=None, taken=None):
        """The approved charge of this sale for this amount (with or without its tip) that no payment of Odoo uses
        yet. ``taken``: the payment ids the other lines of the sale on the register already hold (that sale is not
        saved yet): a second card of the same amount is a new charge, never the first card again (LAMUR 24-nov)."""
        if charges is None:
            charges = self.env['pos.xpago.charge'].sudo().search(
                [('payment_method_id', '=', self.id), ('order_uuid', '=', uuid), ('state', '=', 'confirmed')],
                order='id desc', limit=10) if uuid else self.env['pos.xpago.charge']
        if not charges:
            return charges
        used = set(self.env['pos.payment'].sudo().search([
            ('payment_method_id', '=', self.id),
            ('transaction_id', 'in', [c.payment_id for c in charges if c.payment_id]),
        ]).mapped('transaction_id')) | {t for t in taken or [] if isinstance(t, str) and t}
        currency = self.company_id.currency_id or self.env.company.currency_id

        def same_amount(charge):
            return any(not currency.compare_amounts(value, amount) for value in
                       (charge.amount, charge.amount + (charge.tip_amount or 0.0), charge.charged_amount or 0.0))

        for charge in charges:
            if charge.state == 'confirmed' and charge.payment_id not in used and same_amount(charge):
                return charge
        return charges.browse()

    def xpago_installment_quote(self, data):
        """What the sale costs in each plan on this register, for the cashier to tell the customer before charging:
        ``{'priced': bool, 'plans': {months: {'amount', 'monthly_amount', 'surcharge_amount'}}}``. ``priced`` is false
        when the business pays the months (each plan costs the cash price). ``data``: ``amount``, ``terms``,
        ``session_id``."""
        provider = self._xpago_check_access()
        session = self.env['pos.session'].browse(data.get('session_id')).exists()
        config = session.config_id
        amount = data.get('amount') or 0.0
        if not config or amount <= 0:
            return {'priced': False, 'plans': {}}
        terms = [int(t) for t in data.get('terms') or [] if isinstance(t, (int, float)) and int(t) > 1]
        plans, priced = config._xpago_quote_terms(provider, amount, terms)
        if not priced:
            return {'priced': False, 'plans': {}}
        return {'priced': True, 'plans': {str(months): plan for months, plan in plans.items()}}

    def xpago_timeout_charge(self, charge_id):
        """The customer did not present the card in time: cancel the charge, unless XPago says it was just paid."""
        self._xpago_check_access()
        charge = self._xpago_charge(charge_id)
        charge._xpago_cancel_if_late(force=True)
        return charge._xpago_public_view()

    def xpago_cancel_charge(self, charge_id):
        self._xpago_check_access()
        charge = self._xpago_charge(charge_id)
        charge._xpago_cancel()
        return charge._xpago_public_view()

    def xpago_refund_charge(self, data):
        """A refund order paid back with this method: the terminal charge of the original sale for that amount goes
        back to the same card. XPago refunds a terminal charge in full and the same day only."""
        self._xpago_check_access()
        amount = -(data.get('amount') or 0.0)
        if amount <= 0:
            raise UserError(_("A refund is paid back with a negative amount."))
        orders = self.env['pos.order'].browse(data.get('refunded_order_ids') or []).exists()
        payments = orders.sudo().payment_ids.filtered(lambda p: p.payment_method_id == self and p.transaction_id)
        Charge = self.env['pos.xpago.charge'].sudo()
        charges = Charge.search([('payment_method_id', '=', self.id), ('state', 'in', ('confirmed', 'refunded')), '|',
                                 ('payment_id', 'in', payments.mapped('transaction_id')), ('pos_order_id', 'in', orders.ids)])
        # A charge refunded outside Odoo (terminal app, dashboard) is paid back here once: its refund order links it.
        linked = self.env['pos.payment'].sudo().search([
            ('payment_method_id', '=', self.id), ('amount', '<', 0),
            ('transaction_id', 'in', charges.filtered(lambda c: c.state == 'refunded').mapped('payment_id')),
        ]).mapped('transaction_id')
        charges = charges.filtered(lambda c: c.state == 'confirmed' or c.payment_id not in linked)
        currency = self.company_id.currency_id or self.env.company.currency_id
        charge = charges.filtered(lambda c: not currency.compare_amounts(c.amount, amount))[:1]
        if not charge:
            if charges:
                raise UserError(_(
                    "XPago gives back a card payment in full only. Refund %(amounts)s, or pay this refund another way.",
                    amounts=", ".join(currency.format(c.amount) for c in charges)))
            raise UserError(_("No card payment of this method was found in the original sale."))
        if charge.state == 'confirmed':
            try:
                charge._xpago_refund()
            except UserError as error:
                code = getattr(error, 'xpago_code', None)
                if code not in ('refund_fee_not_covered', 'refund_on_terminal'):
                    raise
                # The processor keeps its fee and today's card sales do not cover it, or the payment was taken on
                # the terminal on its own: its terminal app refunds anyway. The register waits for that refund
                # (xpago_refund_status) and completes the line.
                message = _(
                    "The processor does not accept this refund from Odoo: today's card sales do not cover its fee. "
                    "Refund it on the terminal (Transactions › the charge › Refund charge). The register is waiting "
                    "and completes it on its own; then press Validate.") if code == 'refund_fee_not_covered' else _(
                    "This card payment was taken on the terminal on its own, so Odoo cannot give it back. Refund it "
                    "on the terminal (Transactions › the charge › Refund charge). The register is waiting and "
                    "completes it on its own; then press Validate.")
                return {'state': charge.state, 'wait_on_terminal': True, 'charge_id': charge.id, 'message': message,
                        'stop_label': _("Stop waiting")}
        return {'state': charge.state, 'payment': charge._xpago_payment_values()}

    def xpago_refund_status(self, data):
        """The register waiting for a refund made on the terminal: ``refunded`` with the card once it is done."""
        self._xpago_check_access()
        charge = self.env['pos.xpago.charge'].sudo().search(
            [('id', '=', int(data.get('charge_id') or 0)), ('payment_method_id', '=', self.id)], limit=1)
        if not charge:
            raise UserError(_("No card payment of this method was found in the original sale."))
        if charge.state == 'confirmed':
            charge._xpago_read_refunded()
        if charge.state != 'refunded':
            return {'state': charge.state}
        linked = self.env['pos.payment'].sudo().search_count([
            ('payment_method_id', '=', self.id), ('amount', '<', 0), ('transaction_id', '=', charge.payment_id)])
        if linked:
            raise UserError(_("This charge was already refunded."))
        return {'state': 'refunded', 'payment': charge._xpago_payment_values()}

    def xpago_plan(self, data):
        """How the register charges this sale, by the XPago payment rules: one part, or one per account and months
        when the point of sale splits the charge. ``data``: ``session_id``, ``lines`` (``product_id``, ``qty``,
        ``amount`` with taxes), ``total`` (the sale), ``amount`` (this payment) and ``to_invoice`` (the cashier
        pressed «Invoice»).

        The months go to the terminal with the charge: it only offers those (one fixes the plan)."""
        if self.use_payment_terminal == 'xpago_spei':
            self._xpago_transfer_check_access()  # a transfer asks the same rules for its account
        else:
            self._xpago_check_access()
        session = self.env['pos.session'].browse(data.get('session_id')).exists()
        config = session.config_id
        Product = self.env['product.product'].with_context(active_test=False)
        lines = [{'product': Product.browse(int(line['product_id'])).exists(), 'qty': line['qty'],
                  'unit_price': (line.get('amount') or 0.0) / line['qty'], 'amount': line.get('amount') or 0.0}
                 for line in data.get('lines') or [] if line.get('product_id') and line.get('qty')]
        total, amount = data.get('total') or 0.0, data.get('amount') or 0.0
        company = self.company_id or self.env.company
        # Splitting only makes sense when this payment is the whole sale.
        split = bool(config.xpago_split) and not company.currency_id.compare_amounts(total, amount)
        provider = self.sudo().xpago_provider_id
        # The spot transfer (SPEI) of the register is one CLABE for one account: it is never split.
        allocate = bool(provider.xpago_allocate) and self.use_payment_terminal != 'xpago_spei'
        paid_with = 'transfer' if self.use_payment_terminal == 'xpago_spei' else 'card'
        parts = self.env['payment.xpago.rule']._xpago_plan(company, 'pos', lines, total, config=config, split=split,
                                                           invoiced=bool(data.get('to_invoice')), allocate=allocate,
                                                           paid_with=paid_with)
        if len(parts) == 1:
            parts[0]['amount'] = amount
        for part in parts:
            # The months the provider allows for this amount («Months without interest by amount»), as online.
            part['terms'] = provider._xpago_terms_within(part['amount'], part['terms'] or None) or part['terms']
            part['allocations'] = provider._xpago_allocations(part.get('by_account'), part['amount']) \
                if allocate else None
        return {
            'show_account': bool(config.xpago_show_account),
            'parts': [{'amount': part['amount'],
                       'account_id': part['account'].id if provider._xpago_bank_account_id(part['account']) else False,
                       'account_name': part['account'].name if provider._xpago_bank_account_id(part['account']) else '',
                       'allocations': [{'account_id': a['account'].id, 'account_name': a['account'].name,
                                        'amount': a['amount']} for a in part['allocations']]
                       if part['allocations'] else False,
                       'terms': part['terms'] or False,
                       'rules': part['rules'].mapped('name')} for part in parts],
        }

    def _xpago_charge_allocations(self, provider, allocations, amount):
        """The split of a register charge between deposit accounts that the register sends back from its plan,
        checked again here: only this provider's active accounts, at most the charge. None: no split."""
        if not allocations or not provider.xpago_allocate or not isinstance(allocations, list):
            return None
        currency = self.company_id.currency_id or self.env.company.currency_id
        Account = self.env['payment.xpago.bank.account'].sudo()
        by_account = []
        for item in allocations:
            if not isinstance(item, dict):
                return None
            account = Account.browse(int(item.get('account_id') or 0)).exists()
            share = item.get('amount')
            if not account or not provider._xpago_bank_account_id(account) or not isinstance(share, (int, float)):
                return None
            by_account.append((account, float(share)))
        leftover = amount - sum(share for _account, share in by_account)
        if currency.compare_amounts(leftover, 0) > 0:
            by_account.append((Account, leftover))  # what the plan left goes to the default account
        # Shares bigger than the charge (the cashier lowered the amount) shrink with it.
        return provider._xpago_allocations(by_account, amount)
