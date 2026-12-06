from odoo.tests import tagged
from odoo.addons.point_of_sale.tests.test_frontend import TestPointOfSaleHttpCommon


@tagged("post_install", "-at_install")
class TestXbJewelryTour(TestPointOfSaleHttpCommon):
    def test_jewelry_button_opens_the_counter(self):
        self.main_pos_config.write({"xb_jewelry_enabled": True})
        self.pos_user.write({("group_ids" if "group_ids" in self.pos_user._fields else "groups_id"): [(4, self.env.ref("xb_jewelry_service.group_jewelry_counter").id)]})
        self.main_pos_config.with_user(self.pos_user).open_ui()
        self.start_pos_tour("XbJewelryOpens", login="pos_user")
