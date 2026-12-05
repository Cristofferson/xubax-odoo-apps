# -*- coding: utf-8 -*-
"""Hook into Odoo's UBL / Factur-X / CII import (Odoo 17).

In Odoo 17 each format fills the bill lines itself (UBL in a batch, CII one
line at a time), so the hook sits right after each of them: the line already
carries Odoo's own product guess, quantity and price.
"""
import logging

from odoo import models

_logger = logging.getLogger(__name__)


def _xb_vbp_apply(line, code, name, barcode):
    move = line.move_id
    if not move:
        return
    keep = {
        'name': line.name,
        'quantity': line.quantity,
        'price_unit': line.price_unit,
        'discount': line.discount,
        'tax_ids': [(6, 0, line.tax_ids.ids)],
    }
    try:
        product = move._xb_vbp_handle_line({
            'code': code,
            'name': name or line.name,
            'barcode': barcode,
            'price_unit': line.price_unit * (1.0 - (line.discount or 0.0) / 100.0),
            'quantity': line.quantity,
            'uom_id': False,
            'product_id': line.product_id.id or False,
        })
    except Exception as err:  # noqa: BLE001 - never break the import
        _logger.warning("Could not handle imported line: %s", err)
        return
    if product and product != line.product_id:
        line.product_id = product
        # Changing the product recomputes name/price/taxes: keep the file's.
        line.write(keep)


class AccountEdiXmlUbl20(models.AbstractModel):
    _inherit = 'account.edi.xml.ubl_20'

    def _import_fill_invoice_line_form_batched(self, trees, invoice_lines, qty_factor):
        logs = super()._import_fill_invoice_line_form_batched(trees, invoice_lines, qty_factor)
        for tree, line in zip(trees, invoice_lines):
            _xb_vbp_apply(
                line,
                self._find_value('./cac:Item/cac:SellersItemIdentification/cbc:ID', tree),
                self._find_value('./cac:Item/cbc:Name', tree),
                self._find_value("./cac:Item/cac:StandardItemIdentification/cbc:ID[@schemeID='0160']", tree),
            )
        return logs


class AccountEdiXmlCii(models.AbstractModel):
    _inherit = 'account.edi.xml.cii'

    def _import_fill_invoice_line_form(self, journal, tree, invoice_form, invoice_line, qty_factor):
        logs = super()._import_fill_invoice_line_form(journal, tree, invoice_form, invoice_line, qty_factor)
        _xb_vbp_apply(
            invoice_line,
            self._find_value('.//ram:SpecifiedTradeProduct/ram:SellerAssignedID', tree),
            self._find_value('.//ram:SpecifiedTradeProduct/ram:Name', tree),
            self._find_value('.//ram:SpecifiedTradeProduct/ram:GlobalID', tree),
        )
        return logs
