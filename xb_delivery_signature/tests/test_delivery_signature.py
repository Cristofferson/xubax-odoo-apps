# -*- coding: utf-8 -*-
import base64

from odoo.tests import Form, HttpCase, TransactionCase, tagged

# 1x1 PNG
SIG = base64.b64encode(base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
)).decode()


@tagged("post_install", "-at_install")
class TestDeliverySignature(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.company.write({
            "xb_delivery_signature_required": True,
            "xb_delivery_signature_mandatory": False,
            "xb_delivery_signature_portal": True,
            "xb_delivery_signature_mirror_so": True,
        })
        cls.partner = cls.env["res.partner"].create({"name": "Cliente Prueba"})
        cls.product = cls.env["product.product"].create({
            "name": "Producto firma", "type": "consu", "list_price": 10.0,
        })
        cls.so = cls.env["sale.order"].create({
            "partner_id": cls.partner.id,
            "order_line": [(0, 0, {"product_id": cls.product.id, "product_uom_qty": 1})],
        })
        cls.so.action_confirm()
        cls.picking = cls.so.picking_ids[:1]

    def _set_done_qty(self, picking):
        for move in picking.move_ids:
            move.quantity = move.product_uom_qty
            if "picked" in move._fields:
                move.picked = True

    def test_01_feature_visibility(self):
        self.assertTrue(self.picking)
        self.assertTrue(self.picking.xb_show_delivery_signature)
        self.company.xb_delivery_signature_required = False
        self.picking.invalidate_recordset(["xb_show_delivery_signature"])
        self.assertFalse(self.picking.xb_show_delivery_signature)

    def test_02_apply_mirrors_to_sale_order(self):
        self.picking._xb_apply_signature(SIG, "Juan Recibe")
        self.assertTrue(self.picking.signature)
        self.assertEqual(self.picking.xb_delivery_signed_by, "Juan Recibe")
        self.assertTrue(self.picking.xb_delivery_signed_on)
        self.assertTrue(self.so.signature)
        self.assertEqual(self.so.signed_by, "Juan Recibe")

    def test_03_no_mirror_when_disabled(self):
        self.company.xb_delivery_signature_mirror_so = False
        self.picking._xb_apply_signature(SIG, "Ana")
        self.assertTrue(self.picking.signature)
        self.assertFalse(self.so.signature)

    def test_04_mandatory_blocks_validation_until_signed(self):
        self.company.xb_delivery_signature_mandatory = True
        self._set_done_qty(self.picking)
        action = self.picking.button_validate()
        self.assertIsInstance(action, dict)
        self.assertEqual(action.get("res_model"), "xb.delivery.signature.wizard")
        self.assertNotEqual(self.picking.state, "done")
        wizard = self.env["xb.delivery.signature.wizard"].browse(action["res_id"])
        wizard.signature = SIG
        wizard.action_sign()
        self.assertEqual(self.picking.state, "done")
        self.assertTrue(self.picking.signature)

    def test_05_optional_does_not_block(self):
        self._set_done_qty(self.picking)
        self.picking.button_validate()
        self.assertEqual(self.picking.state, "done")
        self.assertFalse(self.picking.signature)

    def test_06_manual_button_and_slip(self):
        action = self.picking.action_xb_request_signature()
        self.assertEqual(action["res_model"], "xb.delivery.signature.wizard")
        wizard = self.env["xb.delivery.signature.wizard"].browse(action["res_id"])
        self.assertFalse(wizard.validate_after)
        wizard.write({"signature": SIG, "signed_by": "Pedro"})
        wizard.action_sign()
        self.assertEqual(self.picking.xb_delivery_signed_by, "Pedro")
        html = self.env["ir.actions.report"]._render_qweb_html(
            "stock.action_report_delivery", self.picking.ids)[0]
        self.assertIn(b"Pedro", html)


@tagged("post_install", "-at_install")
class TestDeliverySignaturePortal(HttpCase):

    def test_portal_sign_page(self):
        company = self.env.company
        company.write({"xb_delivery_signature_required": True,
                       "xb_delivery_signature_portal": True})
        partner = self.env["res.partner"].create({"name": "Cliente Portal"})
        product = self.env["product.product"].create({"name": "P", "type": "consu"})
        so = self.env["sale.order"].create({
            "partner_id": partner.id,
            "order_line": [(0, 0, {"product_id": product.id, "product_uom_qty": 1})],
        })
        so.action_confirm()
        picking = so.picking_ids[:1]
        token = so._portal_ensure_token()
        url = "/my/delivery/%s/sign?access_token=%s" % (picking.id, token)
        res = self.url_open(url)
        self.assertEqual(res.status_code, 200)
        self.assertIn(picking.name, res.text)
        # Wrong token -> redirected away from the page
        res = self.url_open("/my/delivery/%s/sign?access_token=bad" % picking.id)
        self.assertNotIn("Confirm receipt", res.text)
        # Accept the signature through the JSON route
        res = self.make_jsonrpc_request(
            "/my/delivery/%s/sign/accept?access_token=%s" % (picking.id, token),
            {"name": "Firmante", "signature": SIG},
        )
        self.assertTrue(res.get("force_refresh"))
        picking.invalidate_recordset()
        self.assertEqual(picking.xb_delivery_signed_by, "Firmante")
        # The page now shows the confirmation with the signature image
        res = self.url_open(url)
        self.assertEqual(res.status_code, 200)
        self.assertIn("data:image/png;base64,", res.text)
        self.assertIn("Firmante", res.text)
