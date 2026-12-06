# -*- coding: utf-8 -*-
from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestQuotationRawBT(TransactionCase):
    def test_both_settings_reach_the_kiosk(self):
        config = self.env["pos.config"].create({"name": "Kiosk"})
        config.write({"payment_method_ids": [(5, 0)], "self_ordering_mode": "kiosk",
                      "xb_kiosk_quotation": True, "xb_rawbt": True})
        self.assertTrue(config._xb_rawbt_data())
        self.assertTrue(config.xb_enable_sale_order, "kiosk quotations turn on the POS quotations")
