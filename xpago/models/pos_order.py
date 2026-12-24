from odoo import models


class PosOrder(models.Model):
    _inherit = 'pos.order'

    def _compute_l10n_mx_edi_payment_method_id(self):
        """Mexico (l10n_mx_edi_pos): the CFDI "forma de pago" comes fixed from the payment method,
        so every XPago card payment was invoiced as one single form. Use the card the terminal
        actually read instead: credit -> 04, debit/prepaid -> 28."""
        parent = getattr(super(), '_compute_l10n_mx_edi_payment_method_id', None)
        if parent is None:  # l10n_mx_edi_pos not installed: nothing to do
            return
        parent()
        credit = self.env.ref('l10n_mx_edi.payment_method_tarjeta_de_credito', raise_if_not_found=False)
        debit = self.env.ref('l10n_mx_edi.payment_method_tarjeta_debito', raise_if_not_found=False)
        for order in self:
            top = order.payment_ids.sorted(lambda p: -p.amount)[:1]
            if not top or top.payment_method_id.use_payment_terminal != 'xpago':
                continue
            funding = top.xpago_card_funding
            if funding == 'credit' and credit:
                order.l10n_mx_edi_payment_method_id = credit
            elif funding in ('debit', 'prepaid') and debit:
                order.l10n_mx_edi_payment_method_id = debit
