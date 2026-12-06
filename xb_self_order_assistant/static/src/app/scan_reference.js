/**
 * XUBAX - The kiosk reader also finds products by their reference (Internal Reference),
 * not only by barcode, even when the virtual seller is off. Labels usually carry the
 * reference: the model ("372086") or the version ("372086/BCO10/3/4.0").
 */
import { patch } from "@web/core/utils/patch";
import { _t } from "@web/core/l10n/translation";
import { SelfOrder } from "@pos_self_order/app/services/self_order_service";

patch(SelfOrder.prototype, {
    async setup(env, services) {
        // Registered before Odoo's own handler, so it runs first.
        services.barcode.bus.addEventListener("barcode_scanned", (ev) => this.xbScanReference(ev.detail.barcode));
        await super.setup(...arguments);
        const notification = this.notification;
        const notFound = String(_t("Product not found"));
        this.notification = Object.assign(Object.create(notification), {
            add: (message, options) => {
                if (String(message) === notFound && this.xbScanHandled) {
                    this.xbScanHandled = false;
                    return () => {};
                }
                return notification.add(message, options);
            },
        });
    },

    /** The template whose reference (or one of its versions') is the scanned code. */
    xbFindByReference(code) {
        if (!this.models) {
            return null;
        }
        const variant = this.models["product.product"].find((p) => p.default_code === code);
        if (variant) {
            return variant.product_tmpl_id;
        }
        // A version's reference ("373206/BCO10/3.0/ZR000") starts with its model's number ("373206/BCO").
        const model = code.split("/")[0];
        return (
            this.models["product.template"].find((t) => t.default_code === code) ||
            this.models["product.template"].find((t) => t.default_code && t.default_code.split("/")[0] === model) ||
            null
        );
    },

    xbScanReference(code) {
        this.xbScanHandled = false;
        code = (code || "").trim();
        // The virtual seller, when it is on, looks the code up itself (and talks about it).
        if (!code || !this.ordering || (this.xbVaHandlesScan && this.xbVaHandlesScan())) {
            return;
        }
        if (this.models["product.product"].some((p) => p.barcode === code)) {
            return; // Odoo's own handler opens it
        }
        const tmpl = this.xbFindByReference(code);
        if (!tmpl || !tmpl.self_order_available) {
            return;
        }
        this.xbScanHandled = true;
        this.router.navigate("product", { id: tmpl.id });
    },
});
