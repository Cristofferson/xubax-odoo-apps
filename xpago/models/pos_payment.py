from odoo import api, fields, models


class PosPayment(models.Model):
    _inherit = 'pos.payment'

    xpago_card_funding = fields.Selection(
        [('credit', "Credit"), ('debit', "Debit"), ('prepaid', "Prepaid")], string="Credit or debit",
        compute='_compute_xpago_card_funding', help="Whether the card paid with is a credit, debit or prepaid card.")

    @api.depends('card_type')
    def _compute_xpago_card_funding(self):
        for payment in self:
            kind = (payment.card_type or '').upper()
            payment.xpago_card_funding = ('prepaid' if 'PREPAID' in kind else 'debit' if 'DEBIT' in kind
                                          else 'credit' if 'CREDIT' in kind else False)

    xpago_terms = fields.Integer(
        string="Months without interest", readonly=True,
        help="The months without interest of this XPago card payment (0 or 1: single payment). Printed on the voucher.",
    )
