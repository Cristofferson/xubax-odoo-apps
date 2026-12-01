from odoo import _, fields, models


class PaymentXpagoBankAccount(models.Model):
    """A bank account XPago deposits in, as XPago lists it. Accounts are added and removed in XPago only."""
    _name = 'payment.xpago.bank.account'
    _description = "XPago deposit account"
    _order = 'sequence, id'

    provider_id = fields.Many2one('payment.provider', required=True, ondelete='cascade', index=True)
    xpago_id = fields.Char(string="XPago id", required=True, readonly=True)
    name = fields.Char(required=True, readonly=True)
    is_default = fields.Boolean(string="XPago default", readonly=True,
                                help="Where XPago deposits a sale that names no account.")
    sequence = fields.Integer(readonly=True)
    active = fields.Boolean(default=True, readonly=True)
    xpago_no_fee = fields.Boolean(
        string="Receives its whole amount (no fee)",
        help="When one charge is split between accounts, this account receives its whole part and the rest of the "
             "charge pays the XPago fee. For money you collect on behalf of someone else, such as a consignment "
             "supplier.",
    )

    _sql_constraints = [
        ('xpago_id_unique', 'unique(provider_id, xpago_id)', "This XPago account already exists."),
    ]

    def _compute_display_name(self):
        for account in self:
            account.display_name = f"{account.name} ({_('XPago default')})" if account.is_default else account.name
