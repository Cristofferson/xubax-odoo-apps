/** @odoo-module **/
import * as Chrome from "@point_of_sale/../tests/pos/tours/utils/chrome_util";
import { registry } from "@web/core/registry";

registry.category("web_tour.tours").add("XbDeliveryOpens", {
    steps: () =>
        [
            Chrome.startPoS(),
            { content: "delivery button in the top bar", trigger: ".xb-delivery-button", run: "click" },
            { content: "the delivery orders window opens", trigger: ".xb-delivery-orders-dialog" },
            { content: "the test order shows up", trigger: ".xb-order-card" },
        ].flat(),
});
