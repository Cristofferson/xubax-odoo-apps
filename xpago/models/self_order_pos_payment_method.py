from odoo import _, api, models
from odoo.exceptions import UserError
from odoo.osv import expression


class PosPaymentMethod(models.Model):
    _inherit = 'pos.payment.method'

    def _payment_request_from_kiosk(self, order):
        """Send the order's amount to the terminal beside the kiosk. The charge pays the order by itself once the
        card is approved, and the kiosk hears it through its payment status channel."""
        if self.use_payment_terminal == 'xpago_spei':
            # The CLABE is made out to who pays: the kiosk asks for them first (see _xpago_kiosk_transfer).
            raise UserError(_("A transfer at the kiosk needs who pays: name, phone and email."))
        if self.use_payment_terminal != 'xpago':
            return super()._payment_request_from_kiosk(order)
        provider = self.sudo().xpago_provider_id
        account = self._xpago_kiosk_account(order, provider)
        charge = self.env['pos.xpago.charge'].sudo()._xpago_create(
            self.sudo(), provider, order.amount_total, order.session_id, order.uuid, order=order, account=account,
            allocations=self._xpago_kiosk_allocations(order, provider))
        return {'xpago_charge_id': charge.id, 'state': charge.state}

    def _xpago_kiosk_allocations(self, order, provider):
        """One card payment of the kiosk deposited in the accounts of its products, when the provider splits."""
        if not provider.xpago_allocate:
            return None
        Rule = self.env['payment.xpago.rule'].sudo()
        plan = Rule._xpago_plan(order.company_id, 'kiosk', Rule._xpago_lines_from_records(order.sudo().lines),
                                order.amount_total, config=order.config_id, invoiced=bool(order.to_invoice))
        return provider._xpago_allocations(plan[0].get('by_account'), order.currency_id.round(order.amount_total))

    def _xpago_kiosk_account(self, order, provider):
        """The account of the XPago payment rules of what the customer ordered, paid by card or by transfer as
        this payment method takes it."""
        Rule = self.env['payment.xpago.rule'].sudo()
        plan = Rule._xpago_plan(order.company_id, 'kiosk', Rule._xpago_lines_from_records(order.sudo().lines),
                                order.amount_total, config=order.config_id, invoiced=bool(order.to_invoice),
                                paid_with='transfer' if self.use_payment_terminal == 'xpago_spei' else 'card')
        return plan[0]['account'] if provider._xpago_bank_account_id(plan[0]['account']) else \
            self.sudo()._xpago_charge_account(provider)

    def _xpago_kiosk_transfer(self, order, customer):
        """The CLABE of a kiosk order. A CLABE of this order still waiting for the same amount is shown again (the
        customer may be paying it right now); money that already arrived pays the order."""
        self.ensure_one()
        if self.use_payment_terminal != 'xpago_spei':
            raise UserError(_("This payment method does not take XPago transfers."))
        provider = self.sudo().xpago_provider_id
        if provider.state == 'disabled':
            raise UserError(_("XPago is disabled. An administrator can enable it in the XPago payment provider."))
        Transfer = self.env['pos.xpago.transfer'].sudo()
        currency = order.currency_id
        mine = Transfer.search([('payment_method_id', '=', self.id), ('pos_order_id', '=', order.id),
                                ('state', 'in', ('awaiting', 'paid'))], order='id desc', limit=10)
        mine._xpago_refresh()
        mine._xpago_complete_kiosk_orders()
        same = mine.filtered(lambda t: not currency.compare_amounts(t.amount, order.amount_total))
        reuse = same.filtered(lambda t: t.state == 'paid')[:1] or same.filtered(lambda t: t.state == 'awaiting')[:1]
        if reuse:
            return reuse
        transfer = Transfer._xpago_create(
            self.sudo(), provider, order.amount_total, order.session_id, order.uuid,
            self._xpago_transfer_customer(customer or {}), account=self._xpago_kiosk_account(order, provider))
        transfer.pos_order_id = order.id
        transfer._xpago_complete_kiosk_orders()  # a transfer can be paid the moment it is read back
        return transfer

    @api.model
    def _load_pos_self_data_domain(self, data):
        domain = super()._load_pos_self_data_domain(data)
        config = data['pos.config']['data'][0]
        if config['self_ordering_mode'] == 'kiosk':
            domain = expression.OR([
                [('use_payment_terminal', 'in', ('xpago', 'xpago_spei')), ('id', 'in', config['payment_method_ids'])],
                domain or [('id', '=', False)],
            ])
        return domain
