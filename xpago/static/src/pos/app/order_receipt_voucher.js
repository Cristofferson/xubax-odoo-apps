import { _t } from "@web/core/l10n/translation";
import { patch } from "@web/core/utils/patch";
import { PosOrder } from "@point_of_sale/app/models/pos_order";

patch(PosOrder.prototype, {
    /** The receipt is drawn from this export (also when it is reprinted, emailed or sent by WhatsApp), so the
     *  vouchers of the cards charged on XPago terminals travel in it. */
    export_for_printing() {
        const result = super.export_for_printing(...arguments);
        result.xpago_vouchers = this.xpagoVouchers();
        return result;
    },

    xpagoVouchers() {
        const config = this.config;
        // On the terminal's own printer the terminal adds its certified voucher under this receipt.
        if (
            !config.xpago_voucher_on_receipt ||
            config.xpago_print_on_terminal ||
            config.xpago_receipt_to_terminal
        ) {
            return [];
        }
        return this.payment_ids
            .filter(
                (line) =>
                    !line.is_change &&
                    line.payment_method_id?.use_payment_terminal === "xpago" &&
                    line.get_amount() !== 0 &&
                    (line.card_no || line.transaction_id)
            )
            .map((line) => {
                const type = (line.card_type || "").toUpperCase();
                const debit = type.includes("DEBIT");
                // A refund paid back to the card: the customer keeps which card gets the money back.
                const refund = line.get_amount() < 0;
                return {
                    uuid: line.uuid,
                    card_brand: line.card_brand || "",
                    card_no: line.card_no || "",
                    funding: debit ? _t("Debit") : type.includes("CREDIT") ? _t("Credit") : "",
                    terms: line.xpago_terms || 0,
                    with_interest: Boolean(line.xpago_with_interest),
                    bank: line.payment_method_issuer_bank || "",
                    authorization: line.payment_method_authcode || "",
                    // The operation the processor gave; its internal id (transaction_id) stays out of the ticket.
                    operation: line.payment_ref_no || "",
                    entry_mode: line.payment_method_payment_mode || "",
                    merchant: config.xpago_voucher_merchant || "",
                    refund,
                    amount: Math.abs(line.get_amount()),
                    legend: refund ? "" : (debit ? config.xpago_voucher_debit_text : config.xpago_voucher_credit_text) || "",
                    // Chip and contactless are verified by PIN or need nothing: only a swiped or keyed card is signed.
                    signature:
                        !refund &&
                        Boolean(config.xpago_voucher_signature) &&
                        !["CHIP", "CONTACTLESS"].includes((line.payment_method_payment_mode || "").toUpperCase()),
                };
            });
    },
});
