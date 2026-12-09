import { patch } from "@web/core/utils/patch";
import { PosStore } from "@point_of_sale/app/store/pos_store";
import { OrderReceipt } from "@point_of_sale/app/screens/receipt_screen/receipt/order_receipt";

/** A register on a computer or a tablet that charged the card on an XPago terminal: its receipt is sent to that
 *  terminal, which prints it with the card voucher right under it, on one paper. The terminal waits 60 seconds after
 *  the approval for it; after that the voucher prints alone. */
patch(PosStore.prototype, {
    async printReceipt(options = {}) {
        const order = options.order || this.get_order();
        const config = this.config;
        if (
            !options.basic &&
            !options.printBillActionTriggered &&
            order &&
            config.xpago_receipt_to_terminal &&
            !config.xpago_print_on_terminal
        ) {
            const sent = await this.xpagoSendReceipt(order).catch(() => false);
            // Without a printer of its own the register has nothing more to print: no browser print dialog.
            if (sent && !this.printer.device) {
                return { successful: true };
            }
        }
        return await super.printReceipt(...arguments);
    },

    /** The card payments of XPago terminals in this order whose receipt has not gone to the terminal yet. */
    xpagoReceiptLines(order) {
        return order.payment_ids.filter(
            (line) =>
                line.payment_method_id?.use_payment_terminal === "xpago" &&
                line.amount > 0 &&
                line.transaction_id &&
                !line.xpagoReceiptSent
        );
    },

    async xpagoSendReceipt(order) {
        const lines = this.xpagoReceiptLines(order);
        if (!lines.length) {
            return false;
        }
        lines.forEach((line) => (line.xpagoReceiptSent = true));
        const canvas = await this.printer.renderer.toCanvas(
            OrderReceipt,
            {
                data: this.orderExportForPrinting(order),
                formatCurrency: this.env.utils.formatCurrency,
                basic_receipt: false,
            },
            { addClass: "pos-receipt-print" }
        );
        const image = canvas.toDataURL("image/png").replace("data:image/png;base64,", "");
        let sent = 0;
        const byMethod = {};
        for (const line of lines) {
            (byMethod[line.payment_method_id.id] ||= []).push(line.transaction_id);
        }
        for (const [methodId, paymentIds] of Object.entries(byMethod)) {
            const result = await this.env.services.orm.silent.call(
                "pos.payment.method",
                "xpago_send_receipt",
                [[parseInt(methodId)], paymentIds, image]
            );
            sent += result?.sent || 0;
        }
        return sent > 0;
    },
});
