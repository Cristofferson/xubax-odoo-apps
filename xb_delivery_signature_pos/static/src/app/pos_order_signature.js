/** @odoo-module */
// XUBAX - Delivery Receipt Signature - POS Bridge (Odoo 18)
// Hand the signature to the receipt: the one just captured (in memory) or the
// one saved on the order (reprints of past orders).
import { patch } from "@web/core/utils/patch";
import { PosOrder } from "@point_of_sale/app/models/pos_order";

patch(PosOrder.prototype, {
    export_for_printing() {
        const result = super.export_for_printing(...arguments);
        const fresh = this.uiState?.xbDeliverySignature;
        if (this.config.xb_delivery_signature_on_receipt) {
            if (fresh) {
                result.xbDeliverySignature = fresh;
            } else if (this.xb_delivery_signature) {
                result.xbDeliverySignature = {
                    image: "data:image/png;base64," + this.xb_delivery_signature,
                    name: this.xb_delivery_signed_by || "",
                };
            }
        }
        return result;
    },
});
