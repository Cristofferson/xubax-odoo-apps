import { Component, t, useProps } from "@odoo/owl";
import { Dialog } from "@web/core/dialog/dialog";
import { _t } from "@web/core/l10n/translation";

export class PartnerReminderPopup extends Component {
    static template = "xb_special_dates.PartnerReminderPopup";
    static components = { Dialog };
    props = useProps({
        partnerName: t.string().optional(""),
        reminders: t.array(),
        close: t.function(),
    });

    get title() {
        return _t("🎉 Special Date Today!");
    }

    onClose() {
        this.props.close();
    }
}
