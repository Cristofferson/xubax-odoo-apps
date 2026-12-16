# -*- coding: utf-8 -*-
from odoo import models


class SaleOrder(models.Model):
    _inherit = "sale.order"

    def _xb_online_payments(self):
        """Payments (account.payment) created by the online transactions of the order."""
        return self.sudo().transaction_ids.filtered(
            lambda tx: tx.state in ("authorized", "done")
        ).payment_id

    def action_xb_view_online_payments(self):
        self.ensure_one()
        payments = self._xb_online_payments()
        action = self.env["ir.actions.actions"]._for_xml_id("account.action_account_payments")
        action["context"] = {"create": False}
        if len(payments) == 1:
            action.update({
                "views": [(self.env.ref("account.view_account_payment_form").id, "form")],
                "res_id": payments.id,
            })
        else:
            action["domain"] = [("id", "in", payments.ids)]
        return action
