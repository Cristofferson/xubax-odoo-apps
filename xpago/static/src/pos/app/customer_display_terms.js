/** @odoo-module */

import { _t } from "@web/core/l10n/translation";
import { patch } from "@web/core/utils/patch";
import { PosStore } from "@point_of_sale/app/store/pos_store";

/**
 * «Show months without interest on the customer display»: while the cashier builds the sale, the customer display
 * shows the months it can be paid in (those of the XPago payment rules, as the terminal will offer them) and how much
 * each month would be. Odoo is asked once the sale stops changing, never on every key press.
 *
 * In Odoo 17 the register renders the customer display itself (PosStore.customerDisplayHTML, template
 * point_of_sale.CustomerFacingDisplayOrder) and sends the HTML to the display window or the IoT box, every time
 * the sale changes. The months are added to that template (customer_display_terms.xml) and its styles are linked
 * from the display's head (static/src/customer_display/customer_display_terms.css).
 */
const WAIT_MS = 700;
const known = { key: null, months: [] }; // the months of the last sale asked
let timer = null;
let asking = null;

function saleOf(order) {
    const lines = order
        .get_orderlines()
        .filter((l) => l.product && l.get_quantity())
        .map((l) => ({ product_id: l.product.id, qty: l.get_quantity(), amount: l.get_price_with_tax() }));
    const total = order.get_total_with_tax();
    return { lines, total, key: `${order.uid}|${total}|${JSON.stringify(lines)}` };
}

function inProgress(pos, order) {
    return Boolean(
        pos.config.xpago_display_terms &&
            order &&
            !order.finalized &&
            order.get_current_screen_data?.()?.name !== "ReceiptScreen"
    );
}

patch(PosStore.prototype, {
    async customerDisplayHTML(closeUI = false) {
        if (!closeUI) {
            this._xpagoWatchDisplayTerms();
        }
        return super.customerDisplayHTML(...arguments);
    },

    /** What the customer display shows for this sale: false, or the title, the tiles and their texts. */
    xpagoDisplayTerms(order) {
        if (!inProgress(this, order)) {
            return false;
        }
        const sale = saleOf(order);
        if (known.key !== sale.key || !known.months.length || !(sale.total > 0)) {
            return false;
        }
        // Plain months: the cash price split. A plan the customer pays more for comes with its own price.
        const priced = known.months.some((m) => typeof m === "object" && m.surcharge > 0);
        const money = (value) => this.env.utils.formatCurrency(value);
        return {
            title: priced ? _t("Pay in months") : _t("Pay in months without interest"),
            months: _t("months"),
            perMonth: _t("/month"),
            lowest: _t("Lowest payment"),
            // When some plans cost the customer more, each tile says which: its total, or «without interest».
            terms: known.months.map((m) =>
                typeof m === "object"
                    ? {
                          months: m.months,
                          each: money(m.monthly),
                          note: m.surcharge > 0 ? _t("Total %s", money(m.total)) : _t("without interest"),
                      }
                    : { months: m, each: money(sale.total / m) }
            ),
        };
    },

    /** Asks Odoo for the months of the current sale once it stopped changing for a moment, then refreshes the
     *  display. A sale already asked is not asked again. */
    _xpagoWatchDisplayTerms() {
        const order = this.get_order();
        if (!inProgress(this, order)) {
            return;
        }
        const sale = saleOf(order);
        if (known.key === sale.key || asking === sale.key) {
            return;
        }
        clearTimeout(timer);
        timer = setTimeout(async () => {
            const current = this.get_order();
            if (!inProgress(this, current) || saleOf(current).key !== sale.key) {
                return; // it changed again: the next change asks
            }
            asking = sale.key;
            let months = [];
            try {
                if (sale.lines.length && sale.total > 0) {
                    months = await this.env.services.orm.silent.call("pos.config", "xpago_display_terms_for", [
                        [this.config.id],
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
            const now = this.get_order();
            if (inProgress(this, now) && saleOf(now).key === sale.key) {
                this.env.services.customer_display?.update();
            }
        }, WAIT_MS);
    },
});
