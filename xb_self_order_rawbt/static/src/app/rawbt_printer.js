import { patch } from "@web/core/utils/patch";
import { _t } from "@web/core/l10n/translation";
import { BasePrinter } from "@point_of_sale/app/utils/printer/base_printer";
import { SelfOrder } from "@pos_self_order/app/services/self_order_service";

/** Sends the kiosk's tickets to the RawBT app of the tablet, as ESC/POS. */
export class RawBTPrinter extends BasePrinter {
    setup({ printer, width, method, format }) {
        super.setup({ printer });
        this.width = width || 576;
        this.method = method || "intent";
        this.format = format || "bands";
    }

    async sendPrintingJob(canvas) {
        const [b64, png] = window.XbRawBT.job(canvas, this.width, this.format);
        // RawBT gives no answer back: once Android has the job, it is printed.
        window.XbRawBT.send(b64, this.method, png);
        return { result: true };
    }

    openCashbox() {}

    getActionError() {
        return {
            successful: false,
            canRetry: true,
            message: {
                title: _t("The ticket could not be printed"),
                body: _t("Check that the RawBT app is installed and connected to the printer."),
            },
        };
    }

    getResultsError() {
        return this.getActionError();
    }
}

patch(SelfOrder.prototype, {
    initHardware() {
        super.initHardware(...arguments);
        const rawbt = this.config?._xb_rawbt;
        if (this.config.self_ordering_mode === "kiosk" && rawbt && window.XbRawBT) {
            // Odoo 20 prints through pos.printer records: RawBT is the kiosk's own printer.
            const printer = { id: 0, name: "RawBT", printer_type: "xb_rawbt",
                              paper_size: rawbt.width === 384 ? 58 : 80 };
            printer._instance = new RawBTPrinter({ printer, ...rawbt });
            this.ticketPrinter.defaultPrinter = printer;
        }
    },
});
