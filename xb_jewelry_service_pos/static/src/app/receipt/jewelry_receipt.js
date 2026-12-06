// XUBAX - Custody block on the POS receipt (Odoo 20).
// The paper the customer walks out with is the only proof they left a piece
// behind, so it carries what was left, what it weighed and the terms they
// signed. Only receipts of a cart that took a piece in are touched.
import { _t } from "@web/core/l10n/translation";
import { patch } from "@web/core/utils/patch";
import { GeneratePrinterData } from "@point_of_sale/app/utils/printer/generate_printer_data";

// Read at print time so the labels come out in the shop's language.
const serviceLabels = () => ({
    repair: _t("Repair"),
    custom: _t("Commission"),
    transform: _t("Transformation"),
});

patch(GeneratePrinterData.prototype, {
    generateReceiptData() {
        const data = super.generateReceiptData(...arguments);
        const jw = this.order?.uiState?.xbJewelry;
        if (jw && data.extra_data) {
            const weight = jw.weight || 0;
            data.extra_data.xb_jewelry = {
                service: serviceLabels()[jw.serviceType] || "",
                name: jw.name || "",
                piece: jw.piece || "",
                piece_type: jw.pieceType || "",
                // Zero means nobody weighed it: left out, not printed as 0.00 g.
                weight: weight ? `${weight.toFixed(2)} g` : "",
                metal: jw.metal || "",
                spec: jw.spec || "",
                terms: jw.terms || "",
                signed_by: jw.signedBy || "",
            };
        }
        return data;
    },
});
