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
            this.data.xpagoTermsTitle = _t("Pay in months without interest");
            this.data.xpagoTermsMonths = _t("months");
            this.data.xpagoTermsPerMonth = _t("/month");
            this.data.xpagoTermsLowest = _t("Lowest payment");
            this.data.xpagoTerms = known.months.map((months) => ({
                months,
                each: formatCurrency(sale.total / months, order.currency),
            }));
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
