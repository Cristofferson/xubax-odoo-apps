from odoo import fields, models


class PosPaymentMethod(models.Model):
    _inherit = "pos.payment.method"

    xb_allow_change = fields.Boolean(
        string="Can give change",
        help="Allow this non-cash method to be paid above the order total (the difference is returned as cash "
        "change). Cash methods can always give change.",
    )
