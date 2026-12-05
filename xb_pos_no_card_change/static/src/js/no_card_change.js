/** @odoo-module */
import { patch } from "@web/core/utils/patch";
import { AlertDialog } from "@web/core/confirmation_dialog/confirmation_dialog";
import { PaymentScreen } from "@point_of_sale/app/screens/payment_screen/payment_screen";
import { checkNonCashChange, blockMessage } from "@xb_pos_no_card_change/js/rule";

// Odoo 18.0 and the 18.x SaaS versions (same screen, different method names: see rule.js).
patch(PaymentScreen.prototype, {
    async _isOrderValid(isForceValidate) {
        const valid = await super._isOrderValid(...arguments);
        if (!valid) {
            return valid;
        }
        const res = checkNonCashChange(this.currentOrder, this.pos.config);
        if (res) {
            const msg = blockMessage(res, (v) => this.env.utils.formatCurrency(v));
            this.dialog.add(AlertDialog, { title: msg.title, body: msg.body });
            return false;
        }
        return valid;
    },
});
