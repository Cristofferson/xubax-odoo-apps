from odoo import models


# Below this amount the processor does not offer SPEI transfer, only card.
XPAGO_SPEI_MIN_AMOUNT = 200


class AccountMove(models.Model):
    _inherit = 'account.move'

    def _xpago_pays_online(self):
        """The invoice's company takes online payments with XPago."""
        self.ensure_one()
        return bool(self.env['payment.provider'].sudo().search_count([
            ('code', '=', 'xpago'),
            ('state', 'in', ('enabled', 'test')),
            ('company_id', '=', self.company_id.id),
        ], limit=1))

    def _xpago_invoice_offers_transfer(self):
        """The online payment of this invoice offers SPEI transfer, so its PDF may say so: XPago offers bank transfer
        for the invoice's company and what is left to pay reaches the processor's minimum. Otherwise, card only."""
        self.ensure_one()
        return bool(self.amount_residual >= XPAGO_SPEI_MIN_AMOUNT and self.env['payment.provider'].sudo().search_count([
            ('code', '=', 'xpago'),
            ('state', 'in', ('enabled', 'test')),
            ('company_id', '=', self.company_id.id),
            ('xpago_offer_bank_transfer', '=', True),
        ], limit=1))

    def _xpago_pay_block_enabled(self):
        """The pay block on the invoice PDF is turned on in the XPago settings of the invoice's company."""
        return bool(self.company_id.xpago_invoice_pay_qr)

    def _xpago_show_pay_qr(self):
        """The PDF says something about paying this invoice online (see _xpago_pay_status)."""
        self.ensure_one()
        return bool(self._xpago_pay_status())

    def _xpago_pay_link(self):
        """The link to pay what is left of the invoice online (Odoo's payment link, with its access token)."""
        self.ensure_one()
        wizard = self.env['payment.link.wizard'].sudo().with_context(
            active_id=self.id, active_model=self._name).create({
                'amount': self.amount_residual, 'res_model': self._name, 'res_id': self.id})
        return wizard.link

    def _xpago_pay_status(self):
        """What the invoice PDF says about paying it online, after the state of its payment. Empty when the PDF says
        nothing: the pay block is turned off, it is not a customer invoice, it is not posted, or the company does not
        take online payments with XPago. Otherwise a dict whose 'state' is one of:

        - 'due': nothing paid yet → «Pay this invoice online … [Pay now]»
        - 'partial': part paid → what was paid and what is left, and [Pay now]
        - 'pending': a payment is under way (a SPEI transfer not yet arrived): nothing to do but wait
        - 'paid': paid, with the date; when it came from a subscription with a saved card, says so
        - 'auto': a subscription charges the saved card by itself: no button
        - 'auto_failed': the subscription could not charge the saved card → [Pay now]
        """
        self.ensure_one()
        if not (self._xpago_pay_block_enabled() and self.move_type in ('out_invoice', 'out_receipt')
                and self.state == 'posted' and not self.currency_id.is_zero(self.amount_total)
                and self._xpago_pays_online()):
            return {}
        currency = self.currency_id
        card = self._xpago_subscription_card()
        status = {'card': card, 'transfer': False, 'paid_amount': 0.0, 'residual': self.amount_residual, 'date': False}
        if currency.is_zero(self.amount_residual):
            if self.payment_state not in ('paid', 'in_payment'):
                return {}
            payments = (self.invoice_payments_widget or {}).get('content') or []
            dates = [payment['date'] for payment in payments if payment.get('date')]
            status.update(state='paid', date=max(dates) if dates else False)
            return status
        transactions = self.sudo().transaction_ids
        if transactions.filtered(lambda tx: tx.state in ('pending', 'authorized')):
            status['state'] = 'pending'
            return status
        if card:
            last = transactions.sorted(lambda tx: (tx.create_date, tx.id))[-1:]
            status['state'] = 'auto_failed' if last.state in ('error', 'cancel') else 'auto'
            return status
        paid = self.amount_total - self.amount_residual
        if currency.compare_amounts(paid, 0) > 0:
            status.update(state='partial', paid_amount=paid)
        else:
            status['state'] = 'due'
        status['transfer'] = self._xpago_invoice_offers_transfer()
        return status

    def _xpago_subscription_order(self):
        """The subscription this invoice bills, if any (with the Subscriptions app)."""
        self.ensure_one()
        lines = self.sudo().invoice_line_ids
        if 'sale_line_ids' not in lines._fields:  # without the Sales app
            return self.env['res.partner'].browse()
        orders = lines.sale_line_ids.order_id
        if 'is_subscription' not in orders._fields:
            return orders.browse()
        return orders.filtered(lambda order: order.is_subscription)[:1]

    def _xpago_subscription_card(self):
        """«•••• 4242» when this invoice belongs to a running subscription that charges a saved card by itself;
        empty otherwise."""
        order = self._xpago_subscription_order()
        token = order.payment_token_id if order and 'payment_token_id' in order._fields else False
        if not token or order.subscription_state not in ('3_progress', '4_paused'):
            return ''
        details = (token.payment_details or '').strip()
        return '••••\u00a0%s' % details[-4:] if details else token.display_name  # kept on one line

    def _xpago_subscription_link(self):
        """The customer's page of the subscription, where the saved card can be changed."""
        order = self._xpago_subscription_order()
        if not order:
            return ''
        order._portal_ensure_token()
        return order.get_base_url() + order.get_portal_url()
