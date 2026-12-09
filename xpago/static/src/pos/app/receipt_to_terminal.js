import { patch } from "@web/core/utils/patch";
import { PosTicketPrinterPlugin } from "@point_of_sale/app/plugins/pos_ticket_printer_plugin";

/** A register on a computer or a tablet that charged the card on an XPago terminal: its receipt is sent to that
 *  terminal, which prints it with the card voucher right under it, on one paper. The terminal waits 60 seconds after
 *  the approval for it; after that the voucher prints alone. */
patch(PosTicketPrinterPlugin.prototype, {
    async printOrderReceipt(options = {}) {
        const { order, basic, printBillActionTriggered } = options;
        const config = this.config;
        if (
            !basic &&
            !printBillActionTriggered &&
            order &&
            config.xpago_receipt_to_terminal &&
            !config.xpago_print_on_terminal
        ) {
            const sent = await this.xpagoSendReceipt(order).catch(() => false);
            // Without a printer of its own the register has nothing more to print: no browser print dialog.
            if (sent && !this.defaultPrinter && !(config.receipt_printer_ids || []).length) {
                await this.markReceiptAsPrinted(order);
                return { successful: true };
            }
        }
        return await super.printOrderReceipt(...arguments);
    },

    /** The card payments of XPago terminals in this order whose receipt has not gone to the terminal yet. */
    xpagoReceiptLines(order) {
        return order.payment_ids.filter(
            (line) =>
                line.payment_method_id?.payment_provider === "xpago" &&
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
        const data = this.getOrderReceiptData(order, { basic: false, simplified: false });
        const iframe = await this.generateIframe("point_of_sale.pos_order_receipt", data);
        // The terminal's paper: 58 mm at 8 dots per millimetre.
        const doc = iframe.contentDocument || iframe.contentWindow.document;
        const style = doc.createElement("style");
        style.textContent = "#pos-receipt { width: 384px !important; }";
        (doc.head || doc.body).appendChild(style);
        const canvas = await this.generateImage(iframe);
        const image = canvas.toDataURL("image/png").replace("data:image/png;base64,", "");
        let sent = 0;
        const byMethod = {};
        for (const line of lines) {
            (byMethod[line.payment_method_id.id] ||= []).push(line.transaction_id);
        }
        for (const [methodId, paymentIds] of Object.entries(byMethod)) {
            const result = await this.data.call("pos.payment.method", "xpago_send_receipt", [
                [parseInt(methodId)],
                paymentIds,
                image,
            ]);
            sent += result?.sent || 0;
        }
        return sent > 0;
    },
});
