/** @odoo-module */
// XUBAX - Delivery Receipt Signature - POS Bridge (Odoo 18)
// After the order is validated and synced, optionally pop the signature pad.
import { patch } from "@web/core/utils/patch";
import { PaymentScreen } from "@point_of_sale/app/screens/payment_screen/payment_screen";

patch(PaymentScreen.prototype, {
    async afterOrderValidation() {
        // Capture BEFORE super so the signature is on the order in time for the
        // auto-print and the receipt screen. The order is already synced here.
        if (this.pos.config.xb_capture_delivery_signature) {
            await this.pos.xbCaptureDeliverySignature(this.currentOrder);
        }
        return super.afterOrderValidation(...arguments);
    },
});
