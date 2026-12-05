# -*- coding: utf-8 -*-
# XUBAX - Delivery Receipt Signature - POS Bridge
import logging

from odoo import _, fields, models

_logger = logging.getLogger(__name__)


class PosOrder(models.Model):
    _inherit = "pos.order"

    xb_delivery_signature = fields.Image(
        string="Delivery signature",
        copy=False,
        max_width=1024,
        max_height=1024,
        attachment=True,
    )
    xb_delivery_signed_by = fields.Char(string="Signed by", copy=False)
    xb_delivery_signed_on = fields.Datetime(string="Signed on", copy=False)

    def _export_for_ui(self, order):
        # Odoo 17: past orders reloaded in the POS (reprints) carry the signature.
        result = super()._export_for_ui(order)
        result["xb_delivery_signature"] = order.xb_delivery_signature or False
        result["xb_delivery_signed_by"] = order.xb_delivery_signed_by or ""
        return result

    def xb_set_delivery_signature(self, signature, signed_by=False):
        """Store the hand-over signature on the POS order and (optionally) mirror
        it to the linked Sale Order's native signature fields. Called from the
        POS frontend right after the order is validated/synced."""
        self.ensure_one()
        signed_on = fields.Datetime.now()
        signed_by = signed_by or (self.partner_id.name if self.partner_id else "") or ""
        self.write({
            "xb_delivery_signature": signature,
            "xb_delivery_signed_by": signed_by,
            "xb_delivery_signed_on": signed_on,
        })
        # POS orders created from sale.order (quotation/order/layaway) keep the
        # link through their lines' sale_order_origin_id (pos_sale).
        if self.company_id.xb_delivery_signature_mirror_so:
            sale_order = self.lines.mapped("sale_order_origin_id")[:1]
            if sale_order:
                sale_order.write({
                    "signature": signature,
                    "signed_by": signed_by,
                    "signed_on": signed_on,
                })
        # POS configs that deliver from stock generate their own stock.picking
        # directly (no sale.order in between). Mirror onto the picking's native
        # signature field so the delivery slip / picking form show the hand-over.
        self._xb_mirror_signature_to_pickings(signature, signed_by, signed_on)
        self._xb_log_stij_delivered(signed_by)
        return True

    def _xb_log_stij_delivered(self, signed_by):
        """Registra la entrega firmada del ticket POS en el ledger STIJ (si esta
        instalado), una linea por pieza. Enganche suave: sin dependencia dura,
        todo en try/except para no romper el cierre de la venta POS."""
        self.ensure_one()
        if "stij.lot.event" not in self.env:
            return
        try:
            lots = self.picking_ids.move_line_ids.lot_id
            if not lots:
                return
            Event = self.env["stij.lot.event"].sudo()
            who = signed_by or (self.partner_id.name if self.partner_id else "")
            note = _("Entrega firmada en POS por %(who)s (%(ref)s)") % {
                "who": who or _("cliente"),
                "ref": self.name or self.pos_reference or "",
            }
            for lot in lots:
                Event._record(
                    lot,
                    "delivered",
                    source="backend",
                    partner_id=self.partner_id.id if self.partner_id else False,
                    note=note,
                )
        except Exception:  # pragma: no cover - la trazabilidad nunca debe romper
            _logger.exception(
                "STIJ: no se pudo registrar la entrega del ticket POS %s", self.id
            )

    def _xb_mirror_signature_to_pickings(self, signature, signed_by, signed_on):
        """Copy the hand-over signature onto the POS order's own pickings."""
        for order in self:
            pickings = order.picking_ids.filtered(lambda p: not p.signature)
            if pickings:
                pickings.write({
                    "signature": signature,
                    "xb_delivery_signed_by": signed_by,
                    "xb_delivery_signed_on": signed_on,
                })
