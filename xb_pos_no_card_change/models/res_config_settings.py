from odoo import fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    pos_xb_block_noncash_change = fields.Boolean(
        related="pos_config_id.xb_block_noncash_change", readonly=False,
    )
