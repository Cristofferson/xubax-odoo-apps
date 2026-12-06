# -*- coding: utf-8 -*-
import json

from odoo.tests import tagged

from odoo.addons.pos_self_order.tests.self_order_common_test import SelfOrderCommonTest


@tagged("post_install", "-at_install")
class TestKioskQuotation(SelfOrderCommonTest):

    def setUp(self):
        super().setUp()
        self.env.company.country_id = self.env.ref("base.mx")
        self.pos_config.write({
            "self_ordering_mode": "kiosk",
            "xb_kiosk_quotation": True,
            "other_devices": True,
            "receipt_printer_ids": [(0, 0, {"name": "Counter", "printer_type": "epson_epos",
                                            "printer_ip": "192.168.0.10", "use_type": "receipt"})],
        })
        self.pos_config.with_user(self.pos_user).open_ui()
        self.pos_config.current_session_id.set_opening_control(0, "")

    def _quote(self, **params):
        values = {
            "access_token": self.pos_config.access_token,
            "name": "Ana López",
            "phone": "443 123 4567",
            "lines": [{"template_id": self.cola.product_tmpl_id.id, "ptav_ids": [], "qty": 2}],
            "send_whatsapp": False,
        }
        values.update(params)
        response = self.url_open(
            "/xb_kiosk/quotation",
            data=json.dumps({"jsonrpc": "2.0", "method": "call", "params": values}),
            headers={"Content-Type": "application/json"},
        )
        body = response.json()
        self.assertIn("result", body, body.get("error"))
        return body["result"]

    def test_quotation_like_the_pos(self):
        """The kiosk cart becomes a quotation made like the POS ones."""
        result = self._quote()
        self.assertTrue(result.get("ok"), result)
        order = self.env["sale.order"].search([("name", "=", result["name"])])
        self.assertEqual(order.state, "sent")
        self.assertEqual(order.xb_so_kind, "quotation")
        self.assertEqual(order.origin, self.pos_config.name)
        self.assertFalse(order.user_id, "Nobody sold it yet")
        self.assertTrue(order.validity_date)
        self.assertAlmostEqual(order.amount_untaxed, 4.4)  # 2 × 2.20, taxes of the test company apart
        self.assertEqual(order.partner_id.phone_sanitized, "+524431234567")
        # The ticket image is drawn by wkhtmltoimage, which Odoo switches off in tests:
        # the quotation is saved anyway.
        self.assertIn("image", result)

    def test_customer_found_by_mobile(self):
        """The same mobile, written differently, is the same customer."""
        first = self._quote()
        second = self._quote(name="Ana", phone="+52 (443) 123-4567")
        orders = self.env["sale.order"].search([("name", "in", [first["name"], second["name"]])])
        self.assertEqual(len(orders), 2)
        self.assertEqual(len(orders.partner_id), 1)

    def test_invalid_mobile(self):
        before = self.env["sale.order"].search_count([])
        result = self._quote(phone="123")
        self.assertTrue(result.get("error"))
        self.assertEqual(self.env["sale.order"].search_count([]), before)

    def test_switched_off(self):
        self.pos_config.xb_kiosk_quotation = False
        result = self._quote()
        self.assertTrue(result.get("error"))

    def test_whatsapp_without_add_on(self):
        """Without the WhatsApp add-on there is no WhatsApp: the quotation is made anyway."""
        if "xb_quotation_wa_template_id" in self.env["pos.config"]._fields:
            self.skipTest("The WhatsApp add-on is installed")
        self.assertFalse(self.pos_config._xb_kiosk_quotation_modes()["whatsapp"])
        result = self._quote(send_whatsapp=True)
        self.assertTrue(result.get("ok"), result)
        self.assertIsNone(result["whatsapp"])

    def test_email_instead_of_mobile(self):
        """A kiosk that asks for the email: no mobile needed, the quotation goes by email."""
        self.pos_config.xb_kiosk_contact = "email"
        modes = self.pos_config._xb_kiosk_quotation_modes()
        self.assertTrue(modes["email"])
        self.assertFalse(modes["whatsapp"])
        self.assertTrue(self._quote(phone="", email="no-at-sign").get("error"))
        result = self._quote(phone="", email="Ana.Lopez@Example.com ", send_email=True)
        self.assertTrue(result.get("ok"), result)
        self.assertIs(result["email"], True)
        order = self.env["sale.order"].search([("name", "=", result["name"])])
        self.assertEqual(order.partner_id.email, "ana.lopez@example.com")
        self.assertFalse(order.partner_id.phone)
        message = order.message_ids.filtered("attachment_ids")[:1]
        self.assertIn(order.partner_id, message.partner_ids)
        self.assertTrue(message.attachment_ids, "The quotation PDF goes with the email")
        # The same email is the same customer.
        again = self._quote(phone="", email="ana.lopez@example.com", name="Ana")
        self.assertEqual(
            self.env["sale.order"].search([("name", "=", again["name"])]).partner_id, order.partner_id)

    def test_mobile_and_email(self):
        """Both asked: a customer found by mobile gets the email they were missing."""
        first = self._quote()
        partner = self.env["sale.order"].search([("name", "=", first["name"])]).partner_id
        self.assertFalse(partner.email)
        self.pos_config.xb_kiosk_contact = "both"
        self.assertTrue(self._quote(email="").get("error"), "The email is required")
        result = self._quote(email="ana@example.com")
        self.assertTrue(result.get("ok"), result)
        self.assertEqual(self.env["sale.order"].search([("name", "=", result["name"])]).partner_id, partner)
        self.assertEqual(partner.email, "ana@example.com")

    def test_mobile_only_by_default(self):
        """Kiosks keep asking for the mobile only: no email delivery."""
        modes = self.pos_config._xb_kiosk_quotation_modes()
        self.assertEqual(modes["contact"], "phone")
        self.assertFalse(modes["email"])
        result = self._quote(email="ana@example.com", send_email=True)
        self.assertTrue(result.get("ok"), result)
        self.assertIsNone(result["email"])
