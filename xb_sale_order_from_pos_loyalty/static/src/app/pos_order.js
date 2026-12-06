/** @odoo-module */
// XUBAX - The ticket printed when a quotation, order or layaway is CREATED at the POS
// earns no loyalty points yet (nothing is paid), so it must not print them as "Won".
// For each loyalty line of that ticket we hand the receipt the sentence to print
// instead. Advance and settlement tickets are real payments and keep Odoo's line.
import { _t } from "@web/core/l10n/translation";
import { patch } from "@web/core/utils/patch";
import { PosOrder } from "@point_of_sale/app/models/pos_order";

function pendingText(kind, points) {
    if (kind === "quotation") {
        return _t("You could earn %(points)s loyalty points if you confirm this quotation", { points });
    }
    const texts = {
        order: _t("You will earn %(points)s loyalty points when this order is paid in full", { points }),
        layaway: _t("You will earn %(points)s loyalty points when this layaway is paid in full", { points }),
        order_layaway: _t(
            "You will earn %(points)s loyalty points when this order / layaway is paid in full",
            { points }
        ),
    };
    return texts[kind] || "";
}

patch(PosOrder.prototype, {
    export_for_printing() {
        const result = super.export_for_printing(...arguments);
        const created = this.uiState?.xbSaleOrder;
        result.xbLoyaltyPending = {};
        if (created?.type) {
            // A quotation already confirmed reads as an order, like the header.
            const kind =
                created.type === "quotation" && created.state === "sale" ? "order" : created.type;
            for (const stat of result.loyaltyStats || []) {
                if (stat.points?.won) {
                    result.xbLoyaltyPending[stat.couponId] = pendingText(kind, stat.points.won);
                }
            }
        }
        return result;
    },
});
