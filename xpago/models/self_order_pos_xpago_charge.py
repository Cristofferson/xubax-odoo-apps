from datetime import timedelta

from odoo import api, fields, models


class PosXpagoCharge(models.Model):
    _inherit = 'pos.xpago.charge'

    def _xpago_complete_orders(self):
        """A kiosk order is paid by its charge: the approved card becomes its payment and the kiosk is told."""
        super()._xpago_complete_orders()
        for charge in self.filtered('pos_order_id'):
            order = charge.pos_order_id.sudo()
            if charge.state == 'confirmed' and order.state == 'draft':
                charge._xpago_add_surcharge_line(order)
                order.add_payment({
                    'amount': charge.amount + (charge.surcharge_amount or 0.0),
                    'payment_method_id': charge.payment_method_id.id,
                    'pos_order_id': order.id,
                    'payment_status': 'done',
                    **charge._xpago_payment_values(),
                })
                order.action_pos_order_paid()
                order._send_order()
                charge._xpago_notify_kiosk(order, 'Success')
            elif charge.state in ('cancelled', 'expired') and order.state == 'draft':
                charge._xpago_notify_kiosk(order, 'fail')

    def _xpago_notify_kiosk(self, order, payment_result):
        """Tell the kiosk how the payment ended, on the channel it listens to while the customer pays."""
        config = order.config_id
        if config.self_ordering_mode != 'kiosk':
            return
        config._notify('PAYMENT_STATUS', {
            'payment_result': payment_result,
            'data': {
                'pos.order': order.read(order._load_pos_self_data_fields(config.id), load=False),
                'pos.order.line': order.lines.read(order.lines._load_pos_self_data_fields(config.id), load=False),
                # The card of the payment, for the voucher of the ticket the kiosk prints.
                'pos.payment': order.payment_ids.read(order.payment_ids._load_pos_self_data_fields(config.id), load=False),
            },
        })

    def _xpago_add_surcharge_line(self, order):
        """What the customer paid for the months becomes a line of the kiosk order, so the order costs what the card
        paid."""
        self.ensure_one()
        view = self._xpago_surcharge_view()
        if not view or not view.get('product_id'):
            return
        product = self.env['product.product'].sudo().browse(view['product_id'])
        taxes = product.taxes_id.filtered(lambda t: t.company_id == order.company_id)
        taxes = order.fiscal_position_id.map_tax(taxes) if order.fiscal_position_id else taxes
        line = self.env['pos.order.line'].sudo().create({
            'order_id': order.id,
            'product_id': product.id,
            'full_product_name': product.with_context(lang=order.partner_id.lang or self.env.lang).display_name,
            'qty': 1,
            'price_unit': view['amount'],
            'discount': 0,
            'tax_ids': [(6, 0, taxes.ids)],
            'price_subtotal': 0.0,
            'price_subtotal_incl': 0.0,
        })
        tax_values = taxes.compute_all(view['amount'], order.currency_id, 1, product=product,
                                       partner=order.partner_id)
        line.write({'price_subtotal': tax_values['total_excluded'],
                    'price_subtotal_incl': tax_values['total_included']})
        order._compute_prices()

    @api.model
    def _xpago_cron_refresh(self):
        """The kiosk cancels its unpaid charge itself; this catches the kiosks that closed or lost their connection
        before, so their terminal does not stay waiting for a card."""
        self._xpago_cancel_abandoned_kiosk_charges()
        return super()._xpago_cron_refresh()

    @api.model
    def _xpago_cancel_abandoned_kiosk_charges(self):
        now = fields.Datetime.now()
        for charge in self.sudo().search([('state', '=', 'pending'), ('pos_order_id', '!=', False), ('config_id', '!=', False)]):
            timeout = charge.config_id.xpago_kiosk_timeout
            # A minute more than the kiosk's own timer: the kiosk normally cancels first.
            if timeout > 0 and charge.create_date <= now - timedelta(seconds=timeout + 60):
                charge._xpago_cancel()
