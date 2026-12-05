// XUBAX - Delivery Receipt Signature - POS Bridge (Odoo 20)
// Open the signature popup and persist the result on the synced pos.order.
import { patch } from "@web/core/utils/patch";
import { PosStore } from "@point_of_sale/app/services/pos_store";
import { makeAwaitable } from "@point_of_sale/app/utils/make_awaitable_dialog";
import { _t } from "@web/core/l10n/translation";
import { DeliverySignaturePopup } from "@xb_delivery_signature_pos/app/signature_popup/signature_popup";

patch(PosStore.prototype, {
    async xbCaptureDeliverySignature(order) {
        const partnerName = order.getPartnerName?.() || order.getPartner?.()?.name || "";
        const payload = await makeAwaitable(this.dialog, DeliverySignaturePopup, {
            title: _t("Delivery receipt signature"),
            defaultName: partnerName,
        });
        if (!payload || !payload.signature) {
            return; // customer skipped / closed
        }
        // Odoo 20 prints the receipt from the order's own data, so keep the
        // signature on the local record; the receipt template reads it there.
        // Same shape as a binary field read from the server: {content: base64}.
        order.xb_delivery_signature = { content: payload.signature };
        order.xb_delivery_signed_by = payload.name || partnerName || "";
        const orderId = typeof order.id === "number" && order.id > 0 ? order.id : false;
        if (!orderId) {
            return;
        }
        try {
            await this.data.call("pos.order", "xb_set_delivery_signature", [
                [orderId],
                payload.signature,
                payload.name,
            ]);
        } catch {
            this.notification.add(_t("Could not save the delivery signature."), {
                type: "warning",
            });
        }
    },
});
