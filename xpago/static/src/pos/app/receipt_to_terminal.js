/** @odoo-module */

import { patch } from "@web/core/utils/patch";
import { PosPrinterService } from "@point_of_sale/app/printer/pos_printer_service";
import { htmlToCanvas } from "@point_of_sale/app/printer/render_service";
import { OrderReceipt } from "@point_of_sale/app/screens/receipt_screen/receipt/order_receipt";

/** A register on a computer or a tablet that charged the card on an XPago terminal: its receipt is sent to that
 *  terminal, which prints it with the card voucher right under it, on one paper. The terminal waits 60 seconds after
 *  the approval for it; after that the voucher prints alone. */
patch(PosPrinterService.prototype, {
    async print(component, props, options) {
        const config = this.pos?.config;
        if (
            component === OrderReceipt &&
            config?.xpago_receipt_to_terminal &&
            !config.xpago_print_on_terminal &&
            !props?.data?.isBill
        ) {
            const sent = await this.xpagoSendReceipt(this.pos.get_order(), component, props).catch(() => false);
            // Without a printer of its own the register has nothing more to print: no browser print dialog.
            if (sent && !this.hardware_proxy.printer) {
                return true;
            }
        }
        return await super.print(...arguments);
    },

    /** The card payments of XPago terminals in this order whose receipt has not gone to the terminal yet. */
    xpagoReceiptLines(order) {
        return (order?.get_paymentlines() || []).filter(
            (line) =>
                line.payment_method?.use_payment_terminal === "xpago" &&
                line.amount > 0 &&
                line.transaction_id &&
                !line.xpagoReceiptSent
        );
    },

    async xpagoSendReceipt(order, component, props) {
        const lines = this.xpagoReceiptLines(order);
        if (!lines.length) {
            return false;
        }
        lines.forEach((line) => (line.xpagoReceiptSent = true));
        const el = await this.renderer.toHtml(component, props);
        const canvas = await htmlToCanvas(el, { addClass: "pos-receipt-print" });
        const image = canvas.toDataURL("image/png").replace("data:image/png;base64,", "");
        let sent = 0;
        const byMethod = {};
        for (const line of lines) {
            (byMethod[line.payment_method.id] ||= []).push(line.transaction_id);
        }
        for (const [methodId, paymentIds] of Object.entries(byMethod)) {
            const result = await this.pos.env.services.orm.silent.call(
                "pos.payment.method",
                "xpago_send_receipt",
                [[parseInt(methodId)], paymentIds, image]
            );
            sent += result?.sent || 0;
        }
        return sent > 0;
    },
});
