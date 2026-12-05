/** @odoo-module */
// XUBAX - Delivery Receipt Signature - POS Bridge (Odoo 17)
// A POS popup wrapping the native NameAndSignature pad. Confirm returns
// {name, signature} (base64 without the data-URL prefix).
import { useState } from "@odoo/owl";
import { AbstractAwaitablePopup } from "@point_of_sale/app/popup/abstract_awaitable_popup";
import { NameAndSignature } from "@web/core/signature/name_and_signature";
import { _t } from "@web/core/l10n/translation";

export class DeliverySignaturePopup extends AbstractAwaitablePopup {
    static template = "xb_delivery_signature_pos.DeliverySignaturePopup";
    static components = { NameAndSignature };
    static defaultProps = {
        title: _t("Delivery receipt signature"),
        defaultName: "",
        confirmKey: false,
        cancelKey: "Escape",
    };

    setup() {
        super.setup();
        this.signature = useState({
            name: this.props.defaultName,
            getSignatureImage: () => "",
            resetSignature: () => {},
        });
    }

    get nameAndSignatureProps() {
        // mode "draw" opens the hand-drawing pad by default (finger/stylus).
        return { signature: this.signature, signatureType: "signature", mode: "draw" };
    }

    async getPayload() {
        const dataUrl = this.signature.getSignatureImage();
        return { name: this.signature.name, signature: dataUrl ? dataUrl.split(",")[1] : "" };
    }
}
