from odoo import api, fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    pos_xpago_show_account = fields.Boolean(related='pos_config_id.xpago_show_account', readonly=False)
    pos_xpago_split = fields.Boolean(related='pos_config_id.xpago_split', readonly=False)
    pos_xpago_cashier_terms = fields.Boolean(related='pos_config_id.xpago_cashier_terms', readonly=False)
    pos_xpago_installment_pricing = fields.Selection(related='pos_config_id.xpago_installment_pricing', readonly=False)
    pos_xpago_terms_offered = fields.Char(related='pos_config_id.xpago_terms_offered', readonly=False)
    pos_xpago_terms_interest_free = fields.Char(related='pos_config_id.xpago_terms_interest_free', readonly=False)
    pos_xpago_display_terms = fields.Boolean(related='pos_config_id.xpago_display_terms', readonly=False)
    pos_xpago_tip_mode = fields.Selection(related='pos_config_id.xpago_tip_mode', readonly=False, required=True)
    pos_xpago_print_on_terminal = fields.Boolean(related='pos_config_id.xpago_print_on_terminal', readonly=False)
    pos_xpago_receipt_to_terminal = fields.Boolean(related='pos_config_id.xpago_receipt_to_terminal', readonly=False)
    pos_xpago_return_to_odoo = fields.Boolean(related='pos_config_id.xpago_return_to_odoo', readonly=False)
    pos_xpago_voucher_on_receipt = fields.Boolean(related='pos_config_id.xpago_voucher_on_receipt', readonly=False)
    pos_xpago_voucher_merchant = fields.Char(related='pos_config_id.xpago_voucher_merchant', readonly=False)
    pos_xpago_voucher_credit_text = fields.Text(related='pos_config_id.xpago_voucher_credit_text', readonly=False)
    pos_xpago_voucher_debit_text = fields.Text(related='pos_config_id.xpago_voucher_debit_text', readonly=False)
    pos_xpago_voucher_signature = fields.Boolean(related='pos_config_id.xpago_voucher_signature', readonly=False)

    xpago_needs_connect = fields.Boolean(compute='_compute_xpago_needs_connect')
    xpago_calculator_charge = fields.Boolean(related='company_id.xpago_calculator_charge', readonly=False)
    # Odoo's own «QR-code link on PDF» of the invoices: the same switch, shown among XPago's functions.
    xpago_invoice_pay_qr = fields.Boolean(
        related='company_id.link_qr_code', readonly=False, string="Pay button on invoices")

    @api.depends('company_id')
    def _compute_xpago_needs_connect(self):
        for settings in self:
            settings.xpago_needs_connect = bool(self.env['payment.provider']._xpago_providers_to_connect(settings.company_id))

    def action_xpago_connect(self):
        return self.env['payment.provider'].action_xpago_connect()
