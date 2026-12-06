# -*- coding: utf-8 -*-
from odoo.tests import tagged
from odoo.addons.pos_self_order.tests.self_order_common_test import SelfOrderCommonTest


@tagged("post_install", "-at_install")
class TestAssistantQuotation(SelfOrderCommonTest):
    def setUp(self):
        super().setUp()
        self.pos_config.write({"self_ordering_mode": "kiosk", "xb_va_enabled": True, "xb_kiosk_quotation": True})
        self.conv = self.env["xb.va.conversation"].create({"config_id": self.pos_config.id})

    def _printer(self):
        if "receipt_printer_ids" in self.pos_config._fields:
            self.pos_config.write({"other_devices": True, "receipt_printer_ids": [(0, 0, {
                "name": "Counter", "printer_type": "epson_epos", "printer_ip": "192.168.0.10",
                "use_type": "receipt"})]})
        else:
            self.pos_config.write({"other_devices": True, "epson_printer_ip": "192.168.0.10"})

    def _tool_names(self):
        return [t["name"] for t in self.conv._xb_va_extra_tools()]

    def test_no_tool_without_a_way_to_hand_it_over(self):
        """Without printer or WhatsApp the seller does not offer the quotation."""
        self.assertNotIn("cotizacion_del_carrito", self._tool_names())

    def test_tool_with_the_kiosk_printer(self):
        self._printer()
        tool = next(t for t in self.conv._xb_va_extra_tools() if t["name"] == "cotizacion_del_carrito")
        self.assertEqual(tool["input_schema"]["properties"]["forma"]["enum"], ["imprimir"])
        ui = {"actions": []}
        answer = self.conv._xb_va_tool_cotizacion_del_carrito({"forma": "imprimir"}, ui)
        self.assertEqual(ui["actions"], [{"type": "kiosk_quote", "mode": "print"}])
        self.assertIn("kiosco", answer)

    def test_not_on_the_customer_phone(self):
        self._printer()
        self.conv.presence = "phone"
        self.assertNotIn("cotizacion_del_carrito", self._tool_names())
