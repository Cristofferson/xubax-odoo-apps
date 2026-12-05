/** @odoo-module */
// XUBAX - Delivery Receipt Signature - POS Bridge (Odoo 17)
// Hand the signature to the receipt: the one just captured (in memory) or the
// one saved on the order (reprints of past orders loaded from the server).
import { patch } from "@web/core/utils/patch";
import { Order } from "@point_of_sale/app/store/models";

patch(Order.prototype, {
    init_from_JSON(json) {
        super.init_from_JSON(...arguments);
        if (json.xb_delivery_signature) {
            this.xbDeliverySignature = {
                image: "data:image/png;base64," + json.xb_delivery_signature,
                name: json.xb_delivery_signed_by || "",
            };
        }
    },
    export_for_printing() {
        const result = super.export_for_printing(...arguments);
        if (this.pos.config.xb_delivery_signature_on_receipt && this.xbDeliverySignature) {
            result.xbDeliverySignature = this.xbDeliverySignature;
        }
        return result;
    },
});
