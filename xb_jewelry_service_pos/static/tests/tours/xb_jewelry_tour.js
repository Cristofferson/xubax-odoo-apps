/** @odoo-module **/
import * as Chrome from "@point_of_sale/../tests/pos/tours/utils/chrome_util";
import * as ProductScreen from "@point_of_sale/../tests/pos/tours/utils/product_screen_util";
import * as Dialog from "@point_of_sale/../tests/generic_helpers/dialog_util";
import { registry } from "@web/core/registry";

registry.category("web_tour.tours").add("XbJewelryOpens", {
    steps: () =>
        [
            Chrome.startPoS(),
            Dialog.confirm("Open Register"),
            ProductScreen.addOrderline("Wall Shelf Unit", 1),
            ProductScreen.clickControlButton("Jewelry"),
            {
                content: "the jewelry counter menu opens",
                trigger: ".o_xb_jewelry .o_xb_big_action:contains('Receive a piece')",
            },
            {
                content: "and offers to deliver finished pieces",
                trigger: ".o_xb_jewelry .o_xb_big_action:contains('Deliver a finished piece')",
            },
        ].flat(),
});
