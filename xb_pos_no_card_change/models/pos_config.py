from odoo import fields, models


class PosConfig(models.Model):
    _inherit = "pos.config"

    xb_block_noncash_change = fields.Boolean(
        string="No change on card payments",
        default=True,
        help="Block validating an order when card, transfer or other non-cash payments add up to more "
        "than the order total. Only cash (and methods marked as 'Can give change') may produce change.",
    )
