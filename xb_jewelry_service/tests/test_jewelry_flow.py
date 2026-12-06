import base64

from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged

PNG = base64.b64encode(
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08"
    b"\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc\xf8\x0f\x00\x00"
    b"\x01\x01\x00\x05\x18\xd8N\x00\x00\x00\x00IEND\xaeB`\x82"
)
PNG = PNG.decode()  # Odoo 20 binary fields take str, not bytes


@tagged("post_install", "-at_install")
class TestJewelryFlow(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.company.write({
            "xb_require_intake_signature": True,
            "xb_require_delivery_signature": True,
            "xb_delivery_balance_policy": "block",
            "xb_warranty_days": 30,
        })
        cls.customer = cls.env["res.partner"].create({"name": "Cliente prueba"})
        cls.jeweler = cls.env["res.partner"].create(
            {"name": "Joyero prueba", "is_jeweler": True}
        )
        cls.piece = cls.env["xb.jewelry.piece"].create({
            "partner_id": cls.customer.id,
            "description": "Cadena de oro",
            "weight_g": 10.0,
        })

    def _repair(self, **vals):
        values = {
            "partner_id": self.customer.id,
            "jewelry_piece_id": self.piece.id,
            "xb_service_type": "repair",
        }
        values.update(vals)
        return self.env["repair.order"].create(values)

    def _photos(self, repair):
        for kind in repair.missing_photo_kind_ids:
            self.env["xb.jewelry.photo"].create({
                "kind_id": kind.id,
                "image": PNG,
                "piece_id": repair.jewelry_piece_id.id,
                "repair_id": repair.id,
            })

    def _ready(self, repair):
        self._photos(repair)
        repair.write({
            "jeweler_id": self.jeweler.id,
            "intake_signature": PNG,
            "intake_signed_by": "Cliente",
        })
        repair._action_repair_confirm()

    def test_required_photos_listed(self):
        repair = self._repair()
        self.assertTrue(repair.missing_photo_kind_ids, "intake photos are required")
        self._photos(repair)
        self.assertFalse(repair.missing_photo_kind_ids)

    def test_workshop_guards(self):
        repair = self._repair()
        repair._action_repair_confirm()
        with self.assertRaises(UserError):  # photos missing
            repair.action_repair_start()
        self._photos(repair)
        with self.assertRaises(UserError):  # no signature
            repair.action_repair_start()
        repair.intake_signature = PNG
        with self.assertRaises(UserError):  # no jeweler
            repair.action_repair_start()
        repair.jeweler_id = self.jeweler
        repair.action_repair_start()
        self.assertEqual(repair.state, "under_repair")

    def test_board_cannot_skip_guard(self):
        repair = self._repair()
        repair._action_repair_confirm()
        with self.assertRaises(UserError):
            repair.write({"state": "under_repair"})

    def test_full_cycle_with_rework_and_warranty(self):
        repair = self._repair()
        self._ready(repair)
        repair.action_repair_start()
        repair.action_receive_from_workshop()
        self.assertEqual(repair.state, "inspection")
        with self.assertRaises(UserError):  # empty checklist
            repair.action_qc_pass()
        repair.action_qc_fail()
        self.assertEqual((repair.state, repair.rework_count), ("rework", 1))
        repair.action_send_back_to_workshop()
        repair.action_receive_from_workshop()
        repair.write({k: True for k in (
            "qc_weight_ok", "qc_stones_ok", "qc_size_ok", "qc_solder_ok", "qc_finish_ok")})
        repair.action_qc_pass()
        self.assertEqual(repair.state, "done")
        self.assertTrue(repair.warranty_until)
        with self.assertRaises(UserError):  # delivery signature missing
            repair.action_deliver()
        repair.delivery_signature = PNG
        repair.action_deliver()
        self.assertEqual(repair.state, "delivered")

    def test_cannot_deliver_unfinished(self):
        repair = self._repair()
        repair._action_repair_confirm()
        with self.assertRaises(UserError):
            repair.action_deliver()

    def test_weight_difference(self):
        repair = self._repair(weight_after_g=9.5)
        self.assertAlmostEqual(repair.weight_diff_g, -0.5, places=3)

    def test_balance_blocks_delivery_unless_settling(self):
        product = self.env["product.product"].create(
            {"name": "Servicio de joyería", "type": "service", "list_price": 500}
        )
        order = self.env["sale.order"].create({
            "partner_id": self.customer.id,
            "order_line": [(0, 0, {"product_id": product.id, "product_uom_qty": 1})],
        })
        order.action_confirm()
        repair = self._repair(sale_order_id=order.id)
        self.assertGreater(repair._xb_balance_due(), 0)
        repair.delivery_signature = PNG
        with self.assertRaises(UserError):
            repair._check_ready_for_delivery()
        repair.with_context(xb_balance_being_settled=True)._check_ready_for_delivery()

    def test_default_terms_filled_per_language(self):
        # Only untouched defaults are filled: custom terms are never overwritten.
        self.company.xb_intake_terms = "<p>Mis propios términos</p>"
        self.company._xb_fill_default_terms_translations()
        self.assertIn("Mis propios", self.company.xb_intake_terms)
