import logging
import pprint
from datetime import timedelta
from urllib.parse import parse_qsl, urlencode, urlparse

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

from odoo.addons.xpago import const
from odoo.addons.xpago.models.payment_notice import _customer, _join, _sale_summary
from odoo.tools import format_amount

_logger = logging.getLogger(__name__)


class PaymentTransaction(models.Model):
    _inherit = 'payment.transaction'

    xpago_terms = fields.Integer(string="Months", readonly=True, copy=False)
    xpago_surcharge_amount = fields.Monetary(
        string="Charge for the months", readonly=True, copy=False,
        help="What the customer paid on top for paying in months (a plan priced with interest). It is a line of the "
             "order and part of this payment.")
    xpago_card_id = fields.Char(string="XPago saved card", readonly=True, copy=False, index=True,
                                help="The saved card (XPago payment method) this payment was made on.")
    xpago_notified = fields.Boolean(readonly=True, copy=False)

    # === CHECKOUT === #

    def _get_specific_rendering_values(self, processing_values):
        """Override of `payment`: create the XPago checkout and send the customer to it."""
        if self.provider_code != 'xpago':
            return super()._get_specific_rendering_values(processing_values)
        if self._xpago_uses_card_checkout():
            return self._xpago_card_checkout()
        try:
            created = self._xpago_create_checkout(self._xpago_prepare_checkout_payload())
        except ValidationError as error:
            self._set_error(str(error))
            return {}
        url = created['checkout_url']
        self.provider_reference = created.get('id') or urlparse(url).path.rstrip('/').rsplit('/', 1)[-1]
        # The form is sent with GET, which drops the query string of its action: keep it as inputs.
        return {'api_url': url, 'url_params': dict(parse_qsl(urlparse(url).query)),
                **self._xpago_embed_values(url, const.PAYMENT_RETURN_ROUTE, self.provider_reference)}

    def _xpago_embed_values(self, url, return_route, checkout_id):
        """«Pay inside the page»: the address of the payment form to show in a frame of the page, and where the
        page goes once the form says it was paid (the same return as from XPago's own page, which reads the payment
        back from XPago: the frame's message proves nothing)."""
        if not self.provider_id.xpago_embedded_checkout:
            return {'embed_url': False, 'embed_return_url': False}
        parsed = urlparse(url)
        path = parsed.path.rstrip('/')
        # The page already shows the total next to the form: the form names it on its pay button only.
        embed_query = urlencode({**dict(parse_qsl(parsed.query)), 'showAmount': 'false'})
        embed = parsed._replace(path=path if path.endswith('/embed') else path + '/embed', query=embed_query).geturl()
        base_url = self.provider_id.get_base_url().rstrip('/')
        query = urlencode({'reference': self.reference, 'id': checkout_id or ''})
        return {'embed_url': embed, 'embed_return_url': f'{base_url}{return_route}?{query}'}

    def _xpago_create_checkout(self, payload):
        """Create the one-time checkout. When some months of the payload are not active in the XPago account, try
        once more with the ones that are: the customer is offered those instead of not being able to pay."""
        try:
            return self.provider_id._xpago_make_request('POST', '/v1/checkouts', json=payload,
                                          idempotency_key=f'checkout-{self.reference}')
        except ValidationError as error:
            body = _xpago_error_body(error)
            available = (body.get('details') or {}).get('available')
            if body.get('code') != 'installments_unavailable' or not isinstance(available, list) \
                    or 'installments' not in payload:
                raise
            _logger.warning("XPago: months %s of %s are not active in the XPago account",
                            (body.get('details') or {}).get('unavailable'), self.reference)
            terms = [term for term in payload['installments'] if term in available]
            payload = {key: value for key, value in payload.items() if key != 'installments'}
            if terms:
                payload['installments'] = terms
            return self.provider_id._xpago_make_request('POST', '/v1/checkouts', json=payload,
                                          idempotency_key=f'checkout-{self.reference}-{"-".join(map(str, terms)) or "all"}')

    def _xpago_rule_plan(self):
        """The payment rules applied to what is being paid (its order or invoice lines), as one part."""
        tx = self.sudo()  # the customer paying may not read the lines of the order
        Rule = tx.env['payment.xpago.rule']
        records = None
        if 'sale_order_ids' in tx and tx.sale_order_ids:
            records = tx.sale_order_ids.order_line
        elif 'invoice_ids' in tx and tx.invoice_ids:
            records = tx.invoice_ids.invoice_line_ids
        lines = Rule._xpago_lines_from_records(records) if records else []
        return Rule._xpago_plan(tx.company_id, 'online', lines, tx.amount, invoiced=tx._xpago_wants_invoice())[0]

    def _xpago_wants_invoice(self):
        """Whether this payment is for a sale invoiced to the customer, for the payment rules that look at the invoice:
        an invoice already stamped (in Mexico, its CFDI sent), an invoice still to be stamped that is not to the
        general public (a subscription charges the saved card on its draft invoice and posts it once paid), or an
        order where the customer asked for an invoice (Mexico: not to the general public)."""
        tx = self.sudo()
        invoices = tx.invoice_ids.filtered(
            lambda move: move.move_type == 'out_invoice' and move.state != 'cancel') if 'invoice_ids' in tx else []
        if invoices:
            if 'l10n_mx_edi_cfdi_state' not in invoices._fields:
                return True
            if any(invoice.l10n_mx_edi_cfdi_state == 'sent' for invoice in invoices):
                return True
            # Not stamped yet: it will be, to the customer unless it goes to the general public (or a global invoice).
            return any(
                not invoice.l10n_mx_edi_cfdi_to_public and not invoice.l10n_mx_edi_cfdi_state
                for invoice in invoices
            )
        orders = tx.sale_order_ids if 'sale_order_ids' in tx else []
        if orders and 'l10n_mx_edi_cfdi_to_public' in orders._fields:
            return any(not order.l10n_mx_edi_cfdi_to_public for order in orders)
        return False

    def _xpago_deposit_account(self):
        """The account the XPago payment rules give this payment; empty: the XPago default account."""
        return self.provider_id._xpago_bank_account_id(self._xpago_rule_plan()['account'])

    def _xpago_uses_card_checkout(self):
        """Saving the card, holding the amount or validating a card go through the card-saving checkout; a plain
        payment uses the one-time checkout."""
        # The card-saving checkout charges pesos only: a sale in dollars is paid once, without saving the card.
        tokenize = self.tokenize and not self.provider_id._xpago_dollar_sale(self.currency_id, self._xpago_seller())
        return tokenize or self.provider_id.capture_manually or self.operation == 'validation'

    def _xpago_card_checkout(self):
        base_url = self.provider_id.get_base_url().rstrip('/')
        customer = self._xpago_customer()
        if not all(customer.values()):
            self._set_error(_("To save a card, the customer needs a name, an email and a phone number."))
            return {}
        payload = {
            'reference': self.reference,
            'customer': customer,
            'return_url': base_url + const.CARD_RETURN_ROUTE,
            'expires_in_minutes': const.CARD_CHECKOUT_TTL_MINUTES,
        }
        if self.provider_id.xpago_embedded_checkout:
            payload['display'] = 'embedded'
        if self.operation != 'validation' and self.provider_id._xpago_dollar_sale(self.currency_id, self._xpago_seller()):
            self._set_error(_("XPago holds an amount and saves a card in pesos (MXN) only."))
            return {}
        if self.operation != 'validation':
            payload['collect'] = 'hold' if self.provider_id.capture_manually else 'charge'
            payload['amount'] = self.currency_id.round(self.amount)
        try:
            created = self.provider_id._xpago_make_request('POST', '/v1/saved-cards', json=payload,
                                             idempotency_key=f'card-{self.reference}')
        except ValidationError as error:
            self._set_error(str(error))
            return {}
        self.xpago_card_id = created['id']
        url = created['checkout_url']
        return {'api_url': url, 'url_params': dict(parse_qsl(urlparse(url).query)),
                **self._xpago_embed_values(url, const.CARD_RETURN_ROUTE, created['id'])}

    def _xpago_seller(self):
        """The business the customer pays: the company of the order or invoice (a branch, e.g. Anello), not the
        main company that owns the XPago connection."""
        tx = self.sudo()
        if 'sale_order_ids' in tx and tx.sale_order_ids:
            return tx.sale_order_ids[:1].company_id
        if 'invoice_ids' in tx and tx.invoice_ids:
            return tx.invoice_ids[:1].company_id
        return tx.company_id

    def _create_payment(self, **extra_create_values):
        """A sale of a branch (e.g. Anello) is paid into the branch, on the journal of the main company that holds the
        XPago connection (Odoo lets a branch use its parent's journals). Recorded in the main company instead, it
        could not name a customer the branch's website created for the branch only, and the payment would never be
        recorded nor the order confirmed."""
        seller = self._xpago_seller() if self.provider_code == 'xpago' else self.company_id
        if len(self) == 1 and seller != self.company_id and self.company_id in seller.parent_ids:
            extra_create_values.setdefault('company_id', seller.id)
            return super(PaymentTransaction, self.with_company(seller))._create_payment(**extra_create_values)
        return super()._create_payment(**extra_create_values)

    def _xpago_keep_payer_email(self, notification_data):
        """The customer had no email, so XPago asked for it on its page: keep it, so the order's confirmation and
        receipts reach them."""
        email = ((notification_data.get('customer') or {}).get('email') or '').strip()
        if not email or '@' not in email or self.partner_email:
            return
        self.partner_email = email
        partner = self.partner_id.sudo()
        if partner and not partner.email:
            partner.email = email

    def _xpago_customer(self):
        first, _space, last = (self.partner_name or '').strip().partition(' ')
        phone = ''.join(char for char in self.partner_phone or '' if char.isdigit())
        if phone and not (self.partner_phone or '').strip().startswith('+'):
            phone = '52' + phone[-10:] if len(phone) >= 10 else ''
        return {
            'email': (self.partner_email or '').strip(),
            'first_name': first.strip(),
            'last_name': last.strip() or first.strip(),
            'phone': '+' + phone if phone else '',
        }

    def _xpago_prepare_checkout_payload(self):
        base_url = self.provider_id.get_base_url().rstrip('/')
        payload = {
            'amount': self.currency_id.round(self.amount),
            'reference': self.reference,
            'description': f'{self._xpago_seller().name} – {self.reference}'[:255],
            'home_url': base_url,
            'return_url': base_url + const.PAYMENT_RETURN_ROUTE,
        }
        if self.provider_id.xpago_embedded_checkout:
            payload['display'] = 'embedded'
        payload.update(self.provider_id._xpago_currency_fields(self.currency_id, self._xpago_seller()))
        dollars = self.provider_id._xpago_dollar_sale(self.currency_id, self._xpago_seller())
        customer = self._xpago_customer()
        # XPago takes the customer whole or not at all; a partial one is filled in at checkout.
        if all(customer.values()):
            payload['customer'] = customer
        # The payment rules choose the account (by product, amount and invoice) and narrow the months the amount
        # allows.
        plan = self._xpago_rule_plan()
        # A sale in dollars is not split between accounts: it goes whole to the account of the plan.
        allocations = not dollars and self.provider_id._xpago_allocations(plan.get('by_account'), payload['amount'])
        account = self.provider_id._xpago_bank_account_id(plan['account'])
        if allocations:
            # Products of different accounts: the customer pays once and each account gets its part.
            payload['allocations'] = self.provider_id._xpago_allocations_payload(allocations)
        elif account:
            payload['deposit_account_id'] = account
        terms = self.provider_id._xpago_allowed_terms(self.amount)
        if plan['terms'] is not None:
            terms = plan['terms'] if terms is None else [t for t in terms if t in plan['terms']] or [1]
        if terms:
            payload['installments'] = terms
        if self._xpago_prices_months():
            # The customer pays the months: the checkout shows each plan's price and charges the one chosen.
            payload.update(self.provider_id._xpago_pricing_fields(
                self.provider_id.xpago_installment_pricing, self.currency_id, self._xpago_seller()))
        if self.provider_id.xpago_offer_bank_transfer and not dollars:  # a dollar price is paid by card only
            # The CLABE is made when the customer picks transfer on the page, so a link sent ahead does not hold one
            # that expires before it is opened.
            payload['methods'] = ['card', 'bank_transfer']
            payload['default_method'] = 'card'
        return payload

    def _xpago_prices_months(self):
        """Whether the customer may pay more for the months: only when the payment is for one order that can still
        take the line of that charge (an invoice already issued cannot)."""
        self.ensure_one()
        if not self.provider_id._xpago_priced_months(self.provider_id.xpago_installment_pricing):
            return False
        if 'invoice_ids' in self and self.invoice_ids:
            return False
        orders = self.sale_order_ids if 'sale_order_ids' in self else None
        return bool(orders) and len(orders) == 1 and orders.state in ('draft', 'sent', 'sale') and not orders.locked

    def _xpago_take_surcharge(self, payment):
        """The customer paid more for the months: the order gets the line «Charge for paying in months» and this
        payment the amount the card was really charged, so order, invoice and payment match."""
        self.ensure_one()
        surcharge = ((payment or {}).get('pricing') or {}).get('surcharge_amount') or 0.0
        if self.xpago_surcharge_amount or not isinstance(surcharge, (int, float)) or surcharge <= 0:
            return
        product = self.provider_id._xpago_installment_product()
        orders = self.sale_order_ids if 'sale_order_ids' in self else None
        if product and orders and len(orders) == 1:
            order = orders.sudo()
            taxes = product.taxes_id.filtered(lambda t: t.company_id in order.company_id.parent_ids)
            taxes = order.fiscal_position_id.map_tax(taxes) if order.fiscal_position_id else taxes
            terms = (payment or {}).get('installments')
            self.env['sale.order.line'].sudo().create({
                'order_id': order.id,
                'product_id': product.id,
                'name': _("Charge for paying in %s months", terms) if isinstance(terms, int) and terms > 1
                else product.display_name,
                'product_uom_qty': 1,
                'price_unit': surcharge,
                'tax_ids': [fields.Command.set(taxes.ids)],
                'sequence': max(order.order_line.mapped('sequence') or [10]) + 1,
            })
        else:
            _logger.warning("XPago: %s paid %s more for the months but has no order to hold the line",
                            self.reference, surcharge)
        self.write({'xpago_surcharge_amount': surcharge, 'amount': self.amount + surcharge})

    # === READING BACK === #

    def _xpago_fetch_payment_data(self):
        """XPago's view of the checkout. A return only says when to look; this is what decides."""
        self.ensure_one()
        if self.xpago_card_id:
            return self._xpago_fetch_card_data()
        return self.provider_id._xpago_make_request('GET', f'/v1/checkouts/{self.provider_reference}')

    def _xpago_fetch_card_data(self):
        """The saved card and the payment of this transaction on it."""
        card_id = self.xpago_card_id
        method = self.provider_id._xpago_make_request('GET', f'/v1/saved-cards/{card_id}')
        payment = None
        if self.provider_reference:
            payment = self.provider_id._xpago_make_request('GET', f'/v1/saved-cards/{card_id}/payments/{self.provider_reference}')
        elif self.operation != 'validation':
            listing = self.provider_id._xpago_make_request('GET', f'/v1/saved-cards/{card_id}/payments', params={'page_size': 50})
            items = [item for item in (listing or {}).get('data') or [] if isinstance(item, dict)]
            mine = [item for item in items if item.get('reference') == self.reference]
            # The checkout's own payment carries no reference of its own.
            untagged = sorted((item for item in items if not item.get('reference')), key=lambda item: item.get('created_at') or '')
            payment = mine[0] if mine else (untagged[-1] if untagged and not self.token_id else None)
        return {'reference': self.reference, 'xpago_card': method, 'xpago_payment': payment}

    @api.model
    def _xpago_cron_sync_pending(self):
        """Read back the checkouts still waiting, so a customer who paid and closed the page is not lost."""
        txs = self.search([
            ('provider_code', '=', 'xpago'),
            ('state', 'in', ('draft', 'pending')),
            '|', ('provider_reference', '!=', False), ('xpago_card_id', '!=', False),
            ('create_date', '>=', fields.Datetime.now() - timedelta(hours=const.SYNC_WINDOW_HOURS)),
        ])
        for tx in txs:
            try:
                with self.env.cr.savepoint():
                    tx._handle_notification_data('xpago', tx._xpago_fetch_payment_data())
            except ValidationError as error:
                _logger.warning("XPago: could not read back %s: %s", tx.reference, error)

    # === PROCESSING === #

    def _get_tx_from_notification_data(self, provider_code, notification_data):
        """Override of `payment`: the transaction is the one read back, or the one of the reference XPago
        gives back (`reference`)."""
        tx = super()._get_tx_from_notification_data(provider_code, notification_data)
        if provider_code != 'xpago' or len(tx) == 1:
            return tx
        reference = notification_data.get('reference')
        if not reference:
            raise ValidationError("XPago: " + _("Received data with missing reference."))
        tx = self.search([('reference', '=', reference), ('provider_code', '=', 'xpago')])
        if not tx:
            raise ValidationError("XPago: " + _("No transaction found matching reference %s.", reference))
        return tx

    def _process_notification_data(self, notification_data):
        """Override of `payment`: update the transaction from what XPago answered when asked."""
        super()._process_notification_data(notification_data)
        if self.provider_code != 'xpago':
            return
        _logger.info("XPago: processing %s with data:\n%s", self.reference, pprint.pformat(notification_data))
        if not self._xpago_amount_matches(notification_data):
            return
        if 'xpago_card' in notification_data or 'xpago_payment' in notification_data:
            self._xpago_apply_card_updates(notification_data)
        else:
            self._xpago_apply_checkout_updates(notification_data)
        if self.tokenize and self.state in ('authorized', 'done'):
            self._xpago_tokenize_from_notification_data(notification_data)

    def _xpago_amount_data(self, notification_data):
        """The amount and currency XPago reports, or None when nothing was paid yet."""
        if 'xpago_card' in notification_data or 'xpago_payment' in notification_data:
            payment = notification_data.get('xpago_payment')
            if not payment:
                return None  # The card is not saved yet: nothing was paid.
            conversion = payment.get('conversion') or {}
            if conversion.get('original_currency') and conversion.get('original_amount') is not None:
                # Priced in dollars: the card paid pesos, the sale is the dollars.
                return float(conversion['original_amount']), conversion['original_currency']
            held = payment.get('held_amount')
            return float(held if held is not None else payment.get('amount') or 0), payment.get('currency') or 'MXN'
        if notification_data.get('amount') is None:
            return None
        # The checkout keeps the cash price; once the months' charge is part of this payment, it is counted too.
        return (float(notification_data.get('amount') or 0) + (self.xpago_surcharge_amount or 0.0),
                notification_data.get('currency'))

    def _xpago_amount_matches(self, notification_data):
        """A payment of another amount or currency than the transaction's is never accepted."""
        if self.operation == 'validation':
            return True
        amount_data = self._xpago_amount_data(notification_data)
        if amount_data is None:
            return True
        amount, currency_code = amount_data
        if self.currency_id.compare_amounts(amount, self.amount) == 0 and (
                not currency_code or currency_code == self.currency_id.name):
            return True
        _logger.warning("XPago: %s expected %s %s and got %s %s", self.reference, self.amount,
                        self.currency_id.name, amount, currency_code)
        self._set_error(_("The amount or the currency of the payment does not match the transaction."))
        return False

    def _xpago_apply_checkout_updates(self, notification_data):
        if notification_data.get('id'):
            self.provider_reference = notification_data['id']
        status = notification_data.get('status')
        if status in const.STATUS_MAPPING['done'] or status in const.STATUS_MAPPING['pending']:
            self._xpago_keep_payer_email(notification_data)
        if status in const.STATUS_MAPPING['done']:
            terms = (notification_data.get('payment') or {}).get('installments') or notification_data.get('installments')
            if isinstance(terms, int) and terms > 1:
                self.xpago_terms = terms
            self._xpago_take_surcharge(notification_data.get('payment'))
            self._set_done()
        elif status in const.STATUS_MAPPING['canceled']:
            self._set_canceled()
        elif status in const.STATUS_MAPPING['pending']:
            clabe = notification_data.get('bank_transfer') or {}
            if clabe.get('status') == 'awaiting':
                # The customer chose to pay by transfer: the order waits for the money, which confirms it by itself.
                self._set_pending(state_message=_(
                    "We are waiting for your transfer to the CLABE ending in %s. Your order is confirmed by itself "
                    "as soon as the money arrives.", clabe.get('clabe_last4') or '····'))
            else:
                self._set_pending()
        else:
            _logger.warning("XPago: unknown status %s for %s", status, self.reference)
            self._set_error(_("XPago answered an unknown status: %s", status))

    def _xpago_apply_card_updates(self, notification_data):
        method = notification_data.get('xpago_card') or {}
        payment = notification_data.get('xpago_payment')
        if payment and payment.get('id'):
            self.provider_reference = payment['id']
        if self.operation == 'validation' or not payment:
            status = method.get('status')
            if status in ('expired', 'revoked'):
                self._set_canceled(state_message=_("The card was not saved in time."))
            elif status == 'active' and self.operation == 'validation':
                self._set_done()
            else:
                self._set_pending()
            return
        status = payment.get('status')
        if status in const.CARD_PAYMENT_STATUS['done']:
            self._set_done()
        elif status in const.CARD_PAYMENT_STATUS['authorized']:
            self._set_authorized()
        elif status in const.CARD_PAYMENT_STATUS['canceled']:
            self._set_canceled(state_message=_("The hold was released."))
        elif status in const.CARD_PAYMENT_STATUS['error']:
            self._set_error(_("The bank declined the card."))
        elif status in const.CARD_PAYMENT_STATUS['pending']:
            self._set_pending()
        else:
            _logger.warning("XPago: unknown card payment status %s for %s", status, self.reference)
            self._set_error(_("XPago answered an unknown status: %s", status))

    def _xpago_tokenize_from_notification_data(self, notification_data):
        """Save the card the customer saved in XPago as a payment token."""
        self.ensure_one()
        method = notification_data.get('xpago_card')
        if not method and self.xpago_card_id:
            method = self.provider_id._xpago_make_request('GET', f'/v1/saved-cards/{self.xpago_card_id}')
        if not method or method.get('status') != 'active':
            return
        token = self.env['payment.token'].create({
            'provider_id': self.provider_id.id,
            'payment_method_id': self.payment_method_id.id,
            'partner_id': self.partner_id.id,
            'provider_ref': method['id'],
            'payment_details': (method.get('card') or {}).get('last4') or '',
        })
        self.write({'token_id': token.id, 'tokenize': False})
        _logger.info("XPago: saved card %s as token %s for partner %s (%s)",
                     method['id'], token.id, self.partner_id.id, self.reference)

    # === TOKEN PAYMENTS, HOLDS AND REFUNDS === #

    def _send_payment_request(self):
        """Override of `payment`: charge (or hold) a saved card, for subscriptions and back-office payments."""
        super()._send_payment_request()
        if self.provider_code != 'xpago':
            return
        if not self.token_id:
            raise ValidationError("XPago: " + _("The transaction is not linked to a token."))
        card_id = self.token_id.provider_ref
        dollars = self.provider_id._xpago_dollar_sale(self.currency_id, self._xpago_seller())
        if dollars and self.provider_id.capture_manually:
            self._set_error(_("XPago holds an amount in pesos (MXN) only."))
            return
        body = {
            'amount': self.currency_id.round(self.amount),
            **self.provider_id._xpago_currency_fields(self.currency_id, self._xpago_seller()),
            'description': (self.reference or '')[:255],
            # The same reference sent again returns the first charge instead of a second one.
            'reference': self.reference,
            'hold': bool(self.provider_id.capture_manually),
        }
        if self.provider_id.sudo().xpago_saved_card_deposit_account:
            plan = self._xpago_rule_plan()
            allocations = not dollars and self.provider_id._xpago_allocations(plan.get('by_account'), body['amount'])
            account = self.provider_id._xpago_bank_account_id(plan['account'])
            if allocations:
                body['allocations'] = self.provider_id._xpago_allocations_payload(allocations)
            elif account:
                body['deposit_account_id'] = account
        self.xpago_card_id = card_id
        try:
            payment = self.provider_id._xpago_make_request('POST', f'/v1/saved-cards/{card_id}/payments', json=body,
                                             idempotency_key=f'charge-{self.reference}')
        except ValidationError as error:
            self._set_error(str(error))
            return
        self._handle_notification_data('xpago', {'reference': self.reference, 'xpago_payment': payment})

    def _xpago_card_transaction(self):
        """The transaction holding the saved card of this payment: itself, or the hold it was captured from (Odoo
        makes a child transaction for a partial capture, without the card)."""
        tx = self
        while tx and not tx.xpago_card_id and tx.source_transaction_id and tx.operation != 'refund':
            tx = tx.source_transaction_id
        return tx

    def _xpago_held_payment_path(self):
        """The XPago path of the payment made on a saved card that this transaction (or its source) holds."""
        source = self.source_transaction_id or self
        card = source._xpago_card_transaction()
        if card.xpago_card_id and source.provider_reference:
            return f'/v1/saved-cards/{card.xpago_card_id}/payments/{source.provider_reference}'
        if not source.xpago_card_id or not source.provider_reference:
            raise ValidationError(_("This payment was not made on a saved card."))
        return f'/v1/saved-cards/{source.xpago_card_id}/payments/{source.provider_reference}'

    def _send_capture_request(self, amount_to_capture=None):
        """Override of `payment`: capture a hold in full or in part. XPago captures a hold only once: the rest of
        a partial capture is freed by the bank on its own."""
        if self.provider_code != 'xpago':
            return super()._send_capture_request(amount_to_capture=amount_to_capture)
        path = self._xpago_held_payment_path()
        capture_child_tx = super()._send_capture_request(amount_to_capture=amount_to_capture)
        partial = bool(capture_child_tx)
        payment = self.provider_id._xpago_make_request(
            'POST', path + '/capture', json={'amount': self.currency_id.round(amount_to_capture)} if partial else None,
        )
        if partial:
            capture_child_tx.provider_reference = payment.get('id') or self.provider_reference
            # The captured payment is refunded through the saved card of the hold.
            capture_child_tx.xpago_card_id = self.xpago_card_id
            capture_child_tx._set_done()
            remainder = self._create_child_transaction(self.amount - capture_child_tx.amount)
            remainder._set_canceled(state_message=_("XPago captures a hold once; the bank frees the rest on its own."))
        else:
            self.provider_reference = payment.get('id') or self.provider_reference
            self._set_done()
        return capture_child_tx

    def _send_void_request(self, amount_to_void=None):
        """Override of `payment`: release a hold, which XPago does in full only."""
        if self.provider_code != 'xpago':
            return super()._send_void_request(amount_to_void=amount_to_void)
        if self.state != 'authorized':
            # The rest of a partially captured hold was already freed with its capture.
            return self.env['payment.transaction']
        if amount_to_void and self.currency_id.compare_amounts(amount_to_void, self.amount) < 0:
            raise ValidationError(_("XPago releases a hold in full only."))
        path = self._xpago_held_payment_path()
        void_child_tx = super()._send_void_request(amount_to_void=amount_to_void)
        self.provider_id._xpago_make_request('POST', path + '/release')
        self._set_canceled()
        return void_child_tx

    def _send_refund_request(self, amount_to_refund=None):
        """Override of `payment`: refund a payment in full: one made on a saved card any day, a checkout (online
        store, link, invoice) the same day."""
        if self.provider_code != 'xpago':
            return super()._send_refund_request(amount_to_refund=amount_to_refund)
        source = self
        refund_tx = super()._send_refund_request(amount_to_refund=amount_to_refund)
        if not source._xpago_card_transaction().xpago_card_id and source.provider_reference:
            # A checkout (online store, link, invoice) is refunded in full, the same day.
            refunded = self.provider_id._xpago_make_request(
                'POST', f'/v1/checkouts/{source.provider_reference}/refund', idempotency_key=f'refund-{refund_tx.reference}')
            refund_tx.provider_reference = refunded.get('payment_id') or source.provider_reference
            refund_tx._set_done()
            return refund_tx
        refunded = self.provider_id._xpago_make_request(
            'POST', refund_tx._xpago_held_payment_path() + '/refund', json={'reason': refund_tx.reference},
            idempotency_key=f'refund-{refund_tx.reference}')
        refund_tx.provider_reference = refunded.get('id') or self.provider_reference
        refund_tx._set_done()
        return refund_tx

    def _set_done(self, state_message=None, extra_allowed_states=()):
        txs = super()._set_done(state_message=state_message, extra_allowed_states=extra_allowed_states)
        for tx in txs.filtered(lambda t: t.provider_code == 'xpago' and t.operation != 'refund' and not t.xpago_notified):
            if tx.source_transaction_id.xpago_notified:
                continue  # The capture of a hold already notified when the hold was captured.
            (tx | tx.source_transaction_id).sudo().xpago_notified = True
            record = tx.invoice_ids[:1] if 'invoice_ids' in tx else None
            record = record or (tx.sale_order_ids[:1] if 'sale_order_ids' in tx else None)
            tx.provider_id._xpago_send_notice(lambda env, t=tx, r=record: t.with_env(env)._xpago_notice(r),
                                              record=record or None)
        return txs

    def _xpago_notice(self, record):
        env = self.env
        record = record.with_env(env) if record else record
        method = env._("Saved card") if self.token_id else (self.payment_method_id.name or env._("Online"))
        try:
            account_id = self._xpago_deposit_account()
            account = account_id and env['payment.xpago.bank.account'].search(
                [('provider_id', '=', self.provider_id.id), ('xpago_id', '=', account_id)], limit=1)
        except Exception:  # Only for the message: an account it cannot tell is left out.
            account = None
        rows = [
            (env._("How it was paid"), _join(
                env._("Online with XPago"), method, self.token_id.payment_details and f'•••• {self.token_id.payment_details}',
                self.xpago_terms > 1 and (env._("%s months with interest", self.xpago_terms)
                                          if self.xpago_surcharge_amount
                                          else env._("%s months without interest", self.xpago_terms)))),
            (env._("Customer"), _customer(env, self.partner_id, self.partner_name)),
            (env._("Deposited in"), account and account.name),
            (env._("Reference"), self.reference),
        ]
        title = env._("Payment received: %s", format_amount(env, self.amount, self.currency_id))
        return title, rows, [_sale_summary(env, record)], None


def _xpago_error_body(error):
    """The JSON body XPago answered with, read from the HTTP error behind a refused request."""
    seen = error
    while seen is not None:
        response = getattr(seen, 'response', None)
        if response is not None:
            try:
                body = response.json()
            except ValueError:
                return {}
            if isinstance(body, dict) and isinstance(body.get('error'), dict):
                body = body['error']
            return body if isinstance(body, dict) else {}
        seen = seen.__cause__ or seen.__context__
    return {}
