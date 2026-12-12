import { patch } from "@web/core/utils/patch";
import { _t } from "@web/core/l10n/translation";
import { formatCurrency } from "@point_of_sale/app/models/utils/currency";
import { CustomerDisplayPosAdapter } from "@point_of_sale/app/customer_display/customer_display_adapter";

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
        .map((l) => ({ product_id: l.product_id.id, qty: l.qty, amount: l.priceIncl }));
    const total = order.priceIncl ?? order.totalDue;
    return { lines, total, key: `${order.uuid}|${total}|${JSON.stringify(lines)}` };
}

patch(CustomerDisplayPosAdapter.prototype, {
    formatOrderData(order) {
        super.formatOrderData(order);
        this.xpagoOrder = order;
        if (!order.config_id?.xpago_display_terms || order.finalized) {
            return;
        }
        const sale = saleOf(order);
        if (known.key === sale.key && known.months.length && sale.total > 0) {
            // Plain months: the cash price split. A plan the customer pays more for comes with its own price.
            const priced = known.months.some((m) => typeof m === "object" && m.surcharge > 0);
            this.data.xpagoTermsTitle = priced ? _t("Pay in months") : _t("Pay in months without interest");
            this.data.xpagoTermsMonths = _t("months");
            this.data.xpagoTermsPerMonth = _t("/month");
            this.data.xpagoTermsLowest = _t("Lowest payment");
            // When some plans cost the customer more, each tile says which: its total, or «without interest».
            this.data.xpagoTerms = known.months.map((m) =>
                typeof m === "object"
                    ? {
                          months: m.months,
                          each: formatCurrency(m.monthly, order.currency),
                          note:
                              m.surcharge > 0
                                  ? _t("Total %s", formatCurrency(m.total, order.currency))
                                  : _t("without interest"),
                      }
                    : { months: m, each: formatCurrency(sale.total / m, order.currency) }
            );
        }
    },

    dispatch(pos) {
        super.dispatch(pos);
        const order = this.xpagoOrder;
        if (!order?.config_id?.xpago_display_terms || order.finalized) {
            return;
        }
        const sale = saleOf(order);
        if (known.key === sale.key || asking === sale.key) {
            return;
        }
        clearTimeout(timer);
        timer = setTimeout(async () => {
            const current = pos.getOrder();
            if (!current || saleOf(current).key !== sale.key) {
                return; // it changed again: the next change asks
            }
            asking = sale.key;
            let months = [];
            try {
                if (sale.lines.length && sale.total > 0) {
                    months = await pos.data.call("pos.config", "xpago_display_terms_for", [
                        [pos.config.id],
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
            const now = pos.getOrder();
            if (now && saleOf(now).key === sale.key) {
                const adapter = new CustomerDisplayPosAdapter();
                adapter.formatOrderData(now);
                adapter.dispatch(pos);
            }
        }, WAIT_MS);
    },
});
