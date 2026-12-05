/** @odoo-module */
// XUBAX - Delivery Receipt Signature - POS Bridge (Odoo 17)
// Open the signature popup and persist the result on the synced pos.order.
import { patch } from "@web/core/utils/patch";
import { PosStore } from "@point_of_sale/app/store/pos_store";
import { _t } from "@web/core/l10n/translation";
import { DeliverySignaturePopup } from "@xb_delivery_signature_pos/app/signature_popup/signature_popup";

patch(PosStore.prototype, {
    async xbCaptureDeliverySignature(order) {
        const partnerName = order.get_partner_name?.() || order.get_partner?.()?.name || "";
        const { confirmed, payload } = await this.popup.add(DeliverySignaturePopup, {
            title: _t("Delivery receipt signature"),
            defaultName: partnerName,
        });
        if (!confirmed || !payload || !payload.signature) {
            return; // customer skipped / closed
        }
        // Keep it on the order so the receipt printed right after shows it.
        order.xbDeliverySignature = {
            image: "data:image/png;base64," + payload.signature,
            name: payload.name || partnerName || "",
        };
        const orderId = order.server_id;
        if (!orderId) {
            return;
        }
        try {
            await this.orm.call("pos.order", "xb_set_delivery_signature", [
                [orderId],
                payload.signature,
                payload.name,
            ]);
        } catch {
            this.env.services.notification.add(_t("Could not save the delivery signature."), {
                type: "warning",
            });
        }
    },
});
