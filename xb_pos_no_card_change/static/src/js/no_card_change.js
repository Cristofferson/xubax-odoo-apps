/** @odoo-module */
import { patch } from "@web/core/utils/patch";
import { PaymentScreen } from "@point_of_sale/app/screens/payment_screen/payment_screen";
import { ErrorPopup } from "@point_of_sale/app/errors/popups/error_popup";
import { checkNonCashChange, blockMessage } from "@xb_pos_no_card_change/js/rule";

patch(PaymentScreen.prototype, {
    async _isOrderValid(isForceValidate) {
        const valid = await super._isOrderValid(...arguments);
        if (!valid) {
            return valid;
        }
        const res = checkNonCashChange(this.currentOrder, this.pos.config);
        if (res) {
            const msg = blockMessage(res, (v) => this.env.utils.formatCurrency(v));
            await this.popup.add(ErrorPopup, { title: msg.title, body: msg.body });
            return false;
        }
        return valid;
    },
});
