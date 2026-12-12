import { patch } from "@web/core/utils/patch";
import { _t } from "@web/core/l10n/translation";
import { formatCurrency } from "@web/core/currency";
import { CustomerDisplayTerminalPlugin } from "@point_of_sale/app/plugins/customer_display_terminal_plugin";

/**
 * «Show months without interest on the customer display»: while the cashier builds the sale, the customer display
 * shows the months it can be paid in (those of the XPago payment rules, as the terminal will offer them) and how much
 * each month would be. Odoo is asked once the sale stops changing, never on every key press, and only while a
 * customer display is connected.
 */
const WAIT_MS = 700;

function saleOf(order) {
    const lines = order.lines
        .filter((l) => l.product_id && l.qty)
        .map((l) => ({ product_id: l.product_id.id, qty: l.qty, amount: l.priceIncl }));
    const total = order.priceIncl ?? order.totalDue;
    return { lines, total, key: `${order.uuid}|${total}|${JSON.stringify(lines)}` };
}

function shows(order) {
    return Boolean(order?.config?.xpago_display_terms && !order.finalized);
}

patch(CustomerDisplayTerminalPlugin.prototype, {
    _buildDisplayPayload(order) {
        const payload = super._buildDisplayPayload(order);
        // The display merges every payload into what it shows: always say which months, even none.
        payload.xpagoTerms = [];
        const known = this.xpagoKnown;
        if (!shows(order) || !known) {
            return payload;
        }
        const sale = saleOf(order);
        if (known.key === sale.key && known.months.length && sale.total > 0) {
            // Plain months: the cash price split. A plan the customer pays more for comes with its own price.
            const priced = known.months.some((m) => typeof m === "object" && m.surcharge > 0);
            const currency = order.currency.id;
            Object.assign(payload, {
                xpagoTermsTitle: priced ? _t("Pay in months") : _t("Pay in months without interest"),
                xpagoTermsMonths: _t("months"),
                xpagoTermsPerMonth: _t("/month"),
                xpagoTermsLowest: _t("Lowest payment"),
                // When some plans cost the customer more, each tile says which: its total, or «without interest».
                xpagoTerms: known.months.map((m) =>
                    typeof m === "object"
                        ? {
                              months: m.months,
                              each: formatCurrency(m.monthly, currency),
                              note:
                                  m.surcharge > 0
                                      ? _t("Total %s", formatCurrency(m.total, currency))
                                      : _t("without interest"),
                          }
                        : { months: m, each: formatCurrency(sale.total / m, currency) }
                ),
            });
        }
        return payload;
    },

    sendOrder(order) {
        super.sendOrder(order);
        this.xpagoOrder = order;
        if (!this.isReady || !this.hasConnectedDisplay || !shows(order)) {
            return;
        }
        const sale = saleOf(order);
        if (this.xpagoKnown?.key === sale.key || this.xpagoAsking === sale.key) {
            return;
        }
        clearTimeout(this.xpagoTimer);
        this.xpagoTimer = setTimeout(async () => {
            if (this.xpagoOrder !== order || saleOf(order).key !== sale.key) {
                return; // it changed again: the next change asks
            }
            this.xpagoAsking = sale.key;
            let months = [];
            try {
                if (sale.lines.length && sale.total > 0) {
                    months = await this.orm.silent.call("pos.config", "xpago_display_terms_for", [
                        [order.config.id],
                        { lines: sale.lines, total: sale.total },
                    ]);
                }
            } catch {
                months = []; // the display is a courtesy: it never stops the sale
            } finally {
                this.xpagoAsking = null;
            }
            this.xpagoKnown = { key: sale.key, months: months || [] };
            if (this.xpagoOrder === order && saleOf(order).key === sale.key && shows(order)) {
                this.sendOrder(order);
            }
        }, WAIT_MS);
    },
});
