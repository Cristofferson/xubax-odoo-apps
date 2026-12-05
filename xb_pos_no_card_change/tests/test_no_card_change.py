from odoo.tests import tagged
from odoo.addons.point_of_sale.tests.test_frontend import TestPointOfSaleHttpCommon


@tagged("post_install", "-at_install")
class TestNoCardChange(TestPointOfSaleHttpCommon):

    def _run(self, tour):
        self.main_pos_config.with_user(self.pos_user).open_ui()
        self.env['ir.module.module'].search([('name', '=', 'point_of_sale')], limit=1).state = 'installed'
        self.start_tour("/pos/ui?config_id=%d" % self.main_pos_config.id, tour, login="pos_user")
    def _bank(self):
        return self.main_pos_config.payment_method_ids.filtered(lambda pm: pm.name == "Bank")[:1]

    def test_defaults(self):
        self.assertTrue(self.main_pos_config.xb_block_noncash_change)
        self.assertFalse(self._bank().xb_allow_change)

    def test_field_loaded_in_pos(self):
        PM = self.env["pos.payment.method"]
        if hasattr(PM, "_load_pos_data_fields"):
            self.assertIn("xb_allow_change", PM._load_pos_data_fields(self.main_pos_config))
        else:
            self.main_pos_config.with_user(self.pos_user).open_ui()
            params = self.main_pos_config.current_session_id._loader_params_pos_payment_method()
            self.assertIn("xb_allow_change", params["search_params"]["fields"])

    def test_card_overpayment_is_blocked_but_cash_change_works(self):
        self.assertTrue(self._bank())
        self._run("xb_no_card_change_block")
        orders = self.env["pos.order"].search([("session_id.config_id", "=", self.main_pos_config.id)])
        self.assertEqual(len(orders.filtered(lambda o: o.state in ("paid", "done", "invoiced"))), 1)
        paid = orders.filtered(lambda o: o.state in ("paid", "done", "invoiced"))
        self.assertFalse(paid.payment_ids.filtered(lambda p: p.payment_method_id.name == "Bank"))

    def test_method_marked_can_give_change(self):
        self._bank().xb_allow_change = True
        self._run("xb_no_card_change_allowed")
        paid = self.env["pos.order"].search([("session_id.config_id", "=", self.main_pos_config.id), ("state", "in", ("paid", "done", "invoiced"))])
        self.assertEqual(len(paid), 1)

    def test_rule_can_be_turned_off(self):
        self.main_pos_config.xb_block_noncash_change = False
        self._run("xb_no_card_change_allowed")
