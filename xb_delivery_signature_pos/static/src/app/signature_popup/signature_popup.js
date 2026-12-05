// XUBAX - Delivery Receipt Signature - POS Bridge (Odoo 20 / Owl 3)
// A POS popup wrapping the native NameAndSignature pad. Used with
// makeAwaitable: confirm() resolves the awaitable with {name, signature}
// (base64 without the data-URL prefix); closing without confirming resolves
// undefined.
import { Component, proxy, t, useProps } from "@odoo/owl";
import { Dialog } from "@web/core/dialog/dialog";
import { NameAndSignature } from "@web/core/signature/name_and_signature";

export class DeliverySignaturePopup extends Component {
    static template = "xb_delivery_signature_pos.DeliverySignaturePopup";
    static components = { Dialog, NameAndSignature };
    props = useProps({
        title: t.string().optional(""),
        defaultName: t.string().optional(""),
        getPayload: t.function(),
        close: t.function(),
    });

    setup() {
        // The object NameAndSignature fills with the canvas accessors.
        this.signature = proxy({
            name: this.props.defaultName,
            isSignatureEmpty: true,
            getSignatureImage: () => "",
            resetSignature: () => {},
        });
    }

    get nameAndSignatureProps() {
        // mode "draw" opens the hand-drawing pad by default (finger/stylus).
        return { signature: this.signature, signatureType: "signature", mode: "draw" };
    }

    confirm() {
        const dataUrl = this.signature.getSignatureImage();
        const signature = dataUrl ? dataUrl.split(",")[1] : "";
        this.props.getPayload({ name: this.signature.name, signature });
        this.props.close();
    }

    cancel() {
        this.props.close();
    }
}
