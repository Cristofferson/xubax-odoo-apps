/** @odoo-module **/
// XUBAX - Custody block on the POS receipt.
// The paper the customer walks out with is the only proof they left a piece
// behind, so it carries what was left, what it weighed and the terms they
// signed. Only receipts of a cart that took a piece in are touched; every
// other ticket in the shop prints exactly as it did before.

import { _t } from "@web/core/l10n/translation";
import { patch } from "@web/core/utils/patch";
import { OrderReceipt } from "@point_of_sale/app/screens/receipt_screen/receipt/order_receipt";
import { PosOrder } from "@point_of_sale/app/models/pos_order";

// Odoo 18 receipts render from export_for_printing(), so the custody summary
// travels in that data.
patch(PosOrder.prototype, {
    export_for_printing() {
        const result = super.export_for_printing(...arguments);
        result.xbJewelry = this.uiState?.xbJewelry || null;
        return result;
    },
});

// Read at print time, not at load: the labels must come out in the shop's
// language, not in the English they are written in here.
const serviceLabels = () => ({
    repair: _t("Repair"),
    custom: _t("Commission"),
    transform: _t("Transformation"),
});

patch(OrderReceipt.prototype, {
    /** The intake summary stashed on the cart, or null on any other sale. */
    get xbJewelry() {
        return this.props.data?.xbJewelry || null;
    },

    /**
     * Weight reads in grams with two decimals, the way the counter scale
     * shows it; zero means nobody weighed it, so it is left out entirely
     * rather than printed as "0.00 g".
     */
    get xbJewelryWeight() {
        const weight = this.xbJewelry?.weight || 0;
        return weight ? `${weight.toFixed(2)} g` : "";
    },

    get xbJewelryServiceLabel() {
        const jewelry = this.xbJewelry;
        return jewelry ? serviceLabels()[jewelry.serviceType] || "" : "";
    },
});
