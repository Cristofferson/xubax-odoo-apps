/** @odoo-module */
import { _t } from "@web/core/l10n/translation";

// Works with the payment line / order APIs of Odoo 17, 18.0, 18.x SaaS, 19 and 20.
function amountOf(line) {
    if (typeof line.getAmount === "function") {
        return line.getAmount();
    }
    if (typeof line.get_amount === "function") {
        return line.get_amount();
    }
    return line.amount || 0;
}

function linesOf(order) {
    if (typeof order.get_paymentlines === "function") {
        return order.get_paymentlines();
    }
    return order.payment_ids || [];
}

function totalOf(order) {
    if (typeof order.getTotalWithTax === "function") {
        return order.getTotalWithTax();
    }
    if (typeof order.get_total_with_tax === "function") {
        return order.get_total_with_tax();
    }
    return order.priceIncl || 0;
}

export function canGiveChange(method) {
    return Boolean(method && (method.type === "cash" || method.is_cash_count || method.xb_allow_change));
}

/**
 * Returns null when the order is fine, or {nonCash, total, methods} when card / transfer
 * payments add up to more than the order total (that excess would become cash change).
 */
export function checkNonCashChange(order, config) {
    if (!order || !config || !config.xb_block_noncash_change) {
        return null;
    }
    const total = totalOf(order);
    if (!total) {
        return null;
    }
    const sign = total < 0 ? -1 : 1;
    let nonCash = 0;
    const methods = [];
    for (const line of linesOf(order)) {
        if (line.is_change) {
            continue;
        }
        const method = line.payment_method_id || line.payment_method;
        if (!method || canGiveChange(method)) {
            continue;
        }
        const amount = amountOf(line);
        nonCash += amount;
        if (amount && !methods.includes(method.name)) {
            methods.push(method.name);
        }
    }
    if (sign * nonCash - sign * total > 0.005) {
        return { nonCash, total, methods };
    }
    return null;
}

export function blockMessage(res, formatCurrency) {
    const fill = (text, values) => text.replace(/%\((\w+)\)s/g, (m, key) => values[key]);
    return {
        title: _t("No change on card payments"),
        body: fill(
            _t(
                "The non-cash payments (%(methods)s) add up to %(paid)s but the order total is %(total)s.\n\nOnly cash can give change. Please correct the amounts."
            ),
            {
                methods: res.methods.join(", "),
                paid: formatCurrency(Math.abs(res.nonCash)),
                total: formatCurrency(Math.abs(res.total)),
            }
        ),
    };
}
