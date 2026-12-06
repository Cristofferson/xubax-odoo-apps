from odoo.tests import tagged
from odoo.addons.point_of_sale.tests.test_frontend import TestPointOfSaleHttpCommon


@tagged("post_install", "-at_install")
class TestXbDeliveryTour(TestPointOfSaleHttpCommon):
    def test_delivery_window_shows_orders(self):
        account = self.env["xb.delivery.account"].create({
            "provider": "uber_eats",
            "config_id": self.main_pos_config.id,
            "client_id": "tour-client",
            "client_secret": "tour-secret",
            "external_store_id": "tour-store",
        })
        self.main_pos_config.with_user(self.pos_user).open_ui()
        if not self.main_pos_config.current_session_id:
            self.env["pos.session"].create(
                {"config_id": self.main_pos_config.id, "user_id": self.pos_user.id}
            )
            self.main_pos_config.invalidate_recordset(["current_session_id"])
        session = self.main_pos_config.current_session_id
        if session.state != "opened":
            session.set_opening_control(0, "")
        product = self.env["product.product"].search([("available_in_pos", "=", True)], limit=1)
        self.env["xb.delivery.test.order"].create({
            "account_id": account.id,
            "product_ids": [(6, 0, product.product_tmpl_id.ids)],
        }).action_create_test_order()
        self.start_pos_tour("XbDeliveryOpens", login="pos_user")
