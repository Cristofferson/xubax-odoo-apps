import { patch } from "@web/core/utils/patch";
import { _t } from "@web/core/l10n/translation";
import { formatCurrency } from "@point_of_sale/app/models/utils/currency";
import { PosOrder } from "@point_of_sale/app/models/pos_order";
import { Chrome } from "@point_of_sale/app/pos_app";

/**
 * «Show months without interest on the customer display»: while the cashier builds the sale, the customer display
 * shows the months it can be paid in (those of the XPago payment rules, as the terminal will offer them) and how much
 * each month would be. Odoo is asked once the sale stops changing, never on every key press.
 */
const WAIT_MS = 700;
const known = { key: null, months: [] }; // the months of the last sale asked
let timer = null;
let asking = null;

function saleOf(order) {
    const lines = order.lines
        .filter((l) => l.product_id && l.qty)
        .map((l) => ({ product_id: l.product_id.id, qty: l.qty, amount: l.get_price_with_tax() }));
    const total = order.get_total_with_tax();
    return { lines, total, key: `${order.uuid}|${total}|${JSON.stringify(lines)}` };
}

patch(PosOrder.prototype, {
    getCustomerDisplayData() {
        const data = super.getCustomerDisplayData(...arguments);
        // The display merges every message into what it already shows: the months always go, empty when none apply.
        data.xpagoTerms = [];
        if (!this.config?.xpago_display_terms || this.finalized) {
            return data;
        }
        const sale = saleOf(this);
        if (known.key === sale.key && known.months.length && sale.total > 0) {
            // Plain months: the cash price split. A plan the customer pays more for comes with its own price.
            const priced = known.months.some((m) => typeof m === "object" && m.surcharge > 0);
            data.xpagoTermsTitle = priced ? _t("Pay in months") : _t("Pay in months without interest");
            data.xpagoTermsMonths = _t("months");
            data.xpagoTermsPerMonth = _t("/month");
            data.xpagoTermsLowest = _t("Lowest payment");
            // When some plans cost the customer more, each tile says which: its total, or «without interest».
            data.xpagoTerms = known.months.map((m) =>
                typeof m === "object"
                    ? {
                          months: m.months,
                          each: formatCurrency(m.monthly, this.currency),
                          note:
                              m.surcharge > 0
                                  ? _t("Total %s", formatCurrency(m.total, this.currency))
                                  : _t("without interest"),
                      }
                    : { months: m, each: formatCurrency(sale.total / m, this.currency) }
            );
        }
        return data;
    },
});

patch(Chrome.prototype, {
    sendOrderToCustomerDisplay(selectedOrder, scaleData) {
        super.sendOrderToCustomerDisplay(...arguments);
        this.xpagoScaleData = scaleData;
        if (!this.pos.config.xpago_display_terms || !selectedOrder || selectedOrder.finalized) {
            return;
        }
        const sale = saleOf(selectedOrder);
        if (known.key === sale.key || asking === sale.key) {
            return;
        }
        clearTimeout(timer);
        timer = setTimeout(async () => {
            const current = this.pos.get_order();
            if (!current || saleOf(current).key !== sale.key) {
                return; // it changed again: the next change asks
            }
            asking = sale.key;
            let months = [];
            try {
                if (sale.lines.length && sale.total > 0) {
                    months = await this.pos.data.call("pos.config", "xpago_display_terms_for", [
                        [this.pos.config.id],
                        { lines: sale.lines, total: sale.total },
                    ]);
                }
            } catch {
                months = []; // the display is a courtesy: it never stops the sale
            } finally {
                asking = null;
            }
            known.key = sale.key;
            known.months = months || [];
            const now = this.pos.get_order();
            if (now && !now.finalized && saleOf(now).key === sale.key) {
                this.sendOrderToCustomerDisplay(now, this.xpagoScaleData);
            }
        }, WAIT_MS);
    },
});
