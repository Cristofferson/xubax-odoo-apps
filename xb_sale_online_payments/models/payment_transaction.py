# -*- coding: utf-8 -*-
import logging

from odoo import SUPERUSER_ID, _, models

_logger = logging.getLogger(__name__)


class PaymentTransaction(models.Model):
    _inherit = "payment.transaction"

    def _finalize_post_processing(self):
        # Odoo 17: the payment of the transaction exists once this has run.
        super()._finalize_post_processing()
        # Only what the customer paid online for a sales order. The receipt is Odoo's
        # own "Payment Receipt" (template + report of the account app): it is not an
        # invoice and nothing is sent to the tax authority.
        txs = self.filtered(
            lambda tx: tx.state == "done" and tx.operation != "validation"
            and tx.sale_order_ids and tx.payment_id and not tx.payment_id.is_move_sent
        )
        for tx in txs:
            try:
                with self.env.cr.savepoint():
                    tx._xb_send_payment_receipt()
            except Exception:  # noqa: BLE001 - a receipt never blocks a payment
                _logger.exception("xb: payment receipt of transaction %s not sent", tx.reference)

    def _xb_send_payment_receipt(self):
        self.ensure_one()
        tx = self.with_user(SUPERUSER_ID).with_company(self.company_id)
        payment = tx.payment_id
        orders = tx.sale_order_ids
        if not payment.partner_id.email:
            orders._message_log(body=_(
                "The payment receipt %(payment)s was not e-mailed: the customer has no e-mail.",
                payment=payment.name,
            ))
            return False
        template = tx.env.ref("account.mail_template_data_payment_receipt", raise_if_not_found=False)
        if not template:
            return False
        lang = payment.partner_id.lang or tx.env.lang
        author = orders[:1].user_id.partner_id or payment.company_id.partner_id
        payment.with_context(lang=lang).message_post_with_source(
            template,
            author_id=author.id,
            message_type="comment",
            subtype_xmlid="mail.mt_comment",
            email_layout_xmlid="mail.mail_notification_light",
        )
        payment.mark_as_sent()
        orders._message_log(body=_(
            "Payment receipt %(payment)s e-mailed to %(email)s.",
            payment=payment.name, email=payment.partner_id.email,
        ))
        return True
