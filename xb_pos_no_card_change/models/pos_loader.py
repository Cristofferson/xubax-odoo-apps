from odoo import api, models


class PosPaymentMethod(models.Model):
    _inherit = "pos.payment.method"

    @api.model
    def _load_pos_data_fields(self, config):
        fields = super()._load_pos_data_fields(config)
        if fields and "xb_allow_change" not in fields:
            fields = list(fields) + ["xb_allow_change"]
        return fields
