/** @odoo-module */
import { patch } from "@web/core/utils/patch";
import { AlertDialog } from "@web/core/confirmation_dialog/confirmation_dialog";
import OrderPaymentValidation from "@point_of_sale/app/utils/order_payment_validation";
import { checkNonCashChange, blockMessage } from "@xb_pos_no_card_change/js/rule";

// Covers the payment screen and the fast payment buttons (both use OrderPaymentValidation).
patch(OrderPaymentValidation.prototype, {
    async isOrderValid(isForceValidate) {
        const valid = await super.isOrderValid(...arguments);
        if (!valid) {
            return valid;
        }
        const res = checkNonCashChange(this.order, this.pos.config);
        if (res) {
            const format = (v) =>
                this.pos.formatCurrency ? this.pos.formatCurrency(v) : this.pos.env.utils.formatCurrency(v);
            const msg = blockMessage(res, format);
            this.pos.dialog.add(AlertDialog, { title: msg.title, body: msg.body });
            return false;
        }
        return valid;
    },
});
