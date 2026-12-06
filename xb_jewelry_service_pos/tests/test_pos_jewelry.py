from odoo.exceptions import UserError
from odoo.tests import tagged

from odoo.addons.xb_jewelry_service.tests.test_jewelry_flow import PNG
from odoo.addons.point_of_sale.tests.common import TestPoSCommon


@tagged("post_install", "-at_install")
class TestPosJewelry(TestPoSCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.config = cls.basic_config
        cls.env.company.write({
            "xb_require_intake_signature": True,
            "xb_require_delivery_signature": True,
            "xb_delivery_balance_policy": "block",
        })
        cls.customer = cls.env["res.partner"].create({"name": "Cliente caja"})
        # The cashier taking pieces in works the jewelry counter.
        cls.env.user.write({
            ("group_ids" if "group_ids" in cls.env.user._fields else "groups_id"):
                [(4, cls.env.ref("xb_jewelry_service.group_jewelry_counter").id)],
        })
        cls.Repair = cls.env["repair.order"]

    def _receive(self, **extra):
        vals = {
            "partner_id": self.customer.id,
            "pos_config_id": self.config.id,
            "description": "Anillo de oro",
            "weight_g": 4.2,
            "signature": PNG,
            "signed_by": "Cliente caja",
        }
        vals.update(extra)
        return self.Repair.xb_pos_receive_piece(vals)

    def test_settings_and_catalogs(self):
        settings = self.Repair.xb_pos_settings(self.config.id)
        self.assertIsInstance(settings, dict)
        self.assertIsInstance(self.Repair.xb_pos_piece_types(), list)

    def test_receive_requires_customer_and_signature(self):
        with self.assertRaises(UserError):
            self.Repair.xb_pos_receive_piece({"pos_config_id": self.config.id})
        with self.assertRaises(UserError):
            self._receive(signature=False)

    def test_receive_creates_piece_and_order(self):
        data = self._receive(photos=[])
        repair = self.Repair.browse(data["id"])
        self.assertEqual(repair.state, "confirmed")
        self.assertEqual(repair.jewelry_piece_id.description, "Anillo de oro")
        self.assertAlmostEqual(repair.jewelry_piece_id.weight_g, 4.2)
        self.assertTrue(repair.intake_signature)
        found = self.Repair.xb_pos_search("Anillo")
        self.assertIn(repair.id, [r["id"] for r in found])

    def test_commission_with_customer_gold(self):
        data = self._receive(service_type="custom", input_pieces=[
            {"description": "Cadena rota", "weight_g": 3.0},
            {"description": "Arete suelto", "weight_g": 1.0},
        ])
        repair = self.Repair.browse(data["id"])
        self.assertEqual(repair.xb_service_type, "custom")
        self.assertEqual(len(repair.xb_input_piece_ids), 2)

    def test_reuses_existing_sale_order(self):
        order = self.env["sale.order"].sudo().create({"partner_id": self.customer.id})
        data = self._receive(sale_order_id=order.id)
        self.assertEqual(data["sale_order"]["sale_order_id"], order.id)
        self.assertTrue(data["sale_order"]["reused"])
        open_orders = self.Repair.xb_pos_open_orders(self.customer.id, self.config.id)
        self.assertIn(order.id, [o["id"] for o in open_orders])
        held = self.Repair.xb_pos_for_sale_order(order.id)
        self.assertEqual(held["id"], data["id"])
        self.assertFalse(held["ready"])

    def test_deliver_requires_signature_and_done(self):
        repair = self.Repair.browse(self._receive()["id"])
        with self.assertRaises(UserError):
            self.Repair.xb_pos_deliver(repair.id)
        with self.assertRaises(UserError):  # still at the counter, not done
            self.Repair.xb_pos_deliver(repair.id, signature=PNG)
        repair.with_context(xb_skip_state_guard=True).write({"state": "done"})
        res = self.Repair.xb_pos_deliver(repair.id, signature=PNG, signed_by="X")
        self.assertEqual(repair.state, "delivered")
        self.assertTrue(res)

    def test_dispatch_needs_workshop_group(self):
        repair = self.Repair.browse(self._receive()["id"])
        jeweler = self.env["res.partner"].create({"name": "Joyero", "is_jeweler": True})
        user = self.env["res.users"].sudo().create({
            "name": "Cajera", "login": "cajera_xb_jw",
            "group_ids" if "group_ids" in self.env["res.users"]._fields else "groups_id":
                [(6, 0, [self.env.ref("base.group_user").id])],
        })
        with self.assertRaises(UserError):
            self.Repair.with_user(user).xb_pos_dispatch([repair.id], jeweler.id)
