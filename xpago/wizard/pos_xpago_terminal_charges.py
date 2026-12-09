from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError

KINDS = ('manual', 'reference', 'cashback', 'donation')


class PosXpagoTerminalCharges(models.TransientModel):
    """What an XPago terminal may charge besides the sales Odoo sends it. XPago refuses any other charge on the
    terminal, whatever app version it runs; an online terminal hides it within seconds."""
    _name = 'pos.xpago.terminal.charges'
    _description = "What an XPago terminal may charge"

    payment_method_id = fields.Many2one('pos.payment.method', required=True, readonly=True)
    terminal_serial = fields.Char(related='payment_method_id.xpago_terminal_serial')
    terminal_xpago_id = fields.Char(readonly=True)
    allow_manual = fields.Boolean(
        string="Amounts typed on the terminal",
        help="The cashier types an amount on the terminal and charges it there. Such a charge is tied to no sale of "
             "Odoo: turn it off so every card payment comes from a sale.")
    allow_reference = fields.Boolean(
        string="Referenced payments", help="The customer brings a payment code from a checkout and pays it here.")
    allow_cashback = fields.Boolean(
        string="Cash withdrawal", help="The customer takes cash out with the card (the cash comes out of your till).")
    allow_donation = fields.Boolean(string="Donations and round-up")

    @api.model
    def default_get(self, fields_list):
        values = super().default_get(fields_list)
        method = self.env['pos.payment.method'].browse(
            values.get('payment_method_id') or self.env.context.get('active_id')).exists()
        if not method or method.use_payment_terminal != 'xpago' or not method.xpago_terminal_serial:
            raise UserError(_("Open an XPago terminal payment method with its serial number."))
        terminal = method._xpago_read_terminal()
        kinds = set(terminal.get('allowed_charges') or [])
        values.update({'payment_method_id': method.id, 'terminal_xpago_id': terminal['id'],
                       **{f'allow_{kind}': kind in kinds for kind in KINDS}})
        return values

    def action_apply(self):
        self.ensure_one()
        # The sales Odoo sends always stay on: without them the terminal could not charge any sale of Odoo.
        kinds = ['integrations'] + [kind for kind in KINDS if self[f'allow_{kind}']]
        provider = self.payment_method_id.xpago_provider_id
        try:
            provider._xpago_make_request('PATCH', f'/v1/terminals/{self.terminal_xpago_id}',
                                       json={'allowed_charges': kinds})
        except ValidationError as error:
            raise UserError(_("XPago did not change the terminal.\n%s", error)) from error
        return {'type': 'ir.actions.client', 'tag': 'display_notification', 'params': {
            'type': 'success', 'title': _("Terminal %s", self.terminal_serial),
            'message': _("Saved. The terminal shows the change within seconds."),
            'next': {'type': 'ir.actions.act_window_close'}}}
