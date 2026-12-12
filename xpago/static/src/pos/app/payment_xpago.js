import { _t } from "@web/core/l10n/translation";
import { PaymentInterface } from "@point_of_sale/app/payment/payment_interface";
import { AlertDialog, ConfirmationDialog } from "@web/core/confirmation_dialog/confirmation_dialog";
import { register_payment_method } from "@point_of_sale/app/store/pos_store";
import { makeAwaitable } from "@point_of_sale/app/store/make_awaitable_dialog";
import { SelectionPopup } from "@point_of_sale/app/utils/input_popups/selection_popup";

import { waitForCharge } from "@xpago/pos/app/charge_wait";

/** The card or transfer payments the other lines of this sale already hold. The sale is not saved until it is
 *  validated, so Odoo cannot see them: without them, a second card of the same amount would get the first card's
 *  approved charge back instead of a charge of its own (one voucher printed twice, the second card never charged). */
export function takenPaymentIds(order, line) {
    return (order?.payment_ids || [])
        .filter((p) => p !== line && p.uuid !== line?.uuid && p.transaction_id)
        .map((p) => p.transaction_id);
}

export class PaymentXpago extends PaymentInterface {
    setup() {
        super.setup(...arguments);
        this.charges = {}; // payment line uuid -> {id, cancelled}
    }

    _call(method, args) {
        return this.env.services.orm.silent.call("pos.payment.method", method, [
            [this.payment_method_id.id],
            ...args,
        ]);
    }

    async send_payment_request(uuid) {
        await super.send_payment_request(...arguments);
        // The payment screen may show another sale than the current one (a register reloaded or switched sales):
        // the payment line knows its own sale.
        const line =
            this.pos.models["pos.payment"].find((p) => p.uuid === uuid) || this.pos.get_order().get_paymentline_by_uuid(uuid);
        const order = line.pos_order_id || this.pos.get_order();
        if (line.amount < 0) {
            return this._refund(order, line);
        }
        if (line.amount === 0) {
            this._showError(_t("XPago terminals only charge positive amounts."));
            return false;
        }
        // The XPago payment rules decide the account and the months of this charge, or split it in parts.
        if (!line.xpagoPart) {
            const parts = await this._plan(order, line);
            if (!parts) {
                return false;
            }
        }
        const part = line.xpagoPart || {};
        const accountId = await this._chooseAccount(part);
        if (accountId === false) {
            return false;
        }
        const terms = await this._chooseTerms(part, line);
        if (terms === null) {
            return false;
        }
        if (!accountId && this.pos.config.xpago_show_account && (part.allocations || part.account_name)) {
            this.env.services.notification.add(
                [_t("Deposit: %s", this._accountText(part)), this._termsText(terms)].filter(Boolean).join(" · "),
                { type: "info" }
            );
        }
        // A tip the cashier already added goes as a tip (the terminal shows it apart and does not ask), when this card
        // pays the whole order; otherwise the tip mode of the point of sale decides whether the terminal asks.
        const tillTip = this._tillTip(order, line);
        line.set_payment_status("waitingCapture");
        const request = {
            amount: line.amount - tillTip,
            tip_amount: tillTip,
            ask_tip: !line.xpagoNoTipScreen,
            terms: terms || false,
            session_id: this.pos.session?.id,
            order_uuid: order.uuid,
            bank_account_id: accountId,
            rule_account_id: part.account_id || false,
            // One card payment deposited in several accounts (unless the cashier picked one account by hand).
            allocations: (!accountId && part.allocations) || false,
            taken_payment_ids: takenPaymentIds(order, line),
        };
        let charge;
        try {
            charge = await this._call("xpago_create_charge", [request]);
            // The terminal already took a card payment of this amount on its own, in no sale (the amount was typed
            // on the terminal): the cashier says whether it is this sale's, before the card is asked for again.
            const skipped = [];
            while (charge.state === "offer") {
                const yes = await this._askTerminalPayment(charge.offer, false);
                if (yes === null) {
                    return false;
                }
                if (yes) {
                    charge = await this._call("xpago_take_terminal_payment", [
                        { ...request, payment_id: charge.offer.payment_id },
                    ]);
                    break;
                }
                skipped.push(charge.offer.payment_id);
                charge = await this._call("xpago_create_charge", [{ ...request, skip_payment_ids: skipped }]);
            }
        } catch (error) {
            this._showError(error.data?.message || error.message || String(error));
            return false;
        }
        this.charges[uuid] = { id: charge.id, cancelled: false };
        line.set_payment_status("waitingCard");
        if (this.payment_method_id.xpago_open_terminal_app && charge.terminal_app_url) {
            this._openTerminalApp(charge.terminal_app_url);
        }
        const result = await this._waitForResult(uuid, charge, order);
        delete this.charges[uuid];
        if (result.state === "confirmed") {
            Object.assign(line, result.payment);
            // The customer chose a tip on the terminal: it becomes the order's tip line, and this payment the amount
            // the card was really charged, so the closing matches the terminal.
            const tip = result.tip_amount || 0;
            let added = 0;
            if (!tillTip && tip > 0 && this.pos.config.tip_product_id) {
                await this.pos.set_tip(tip);
                added += tip;
            }
            // The customer paid the months (a plan with interest): what the plan added becomes a line of the sale,
            // and this payment what the card was really charged.
            const surcharge = result.surcharge?.amount || 0;
            if (surcharge > 0 && (await this._addSurchargeLine(order, result.surcharge))) {
                added += surcharge;
            }
            if (added > 0) {
                line.set_amount(line.amount + added);
            }
            // Next part of a split sale: selected, so the cashier only presses Send.
            const next = order.payment_ids.find(
                (p) => p.xpagoPart && p !== line && p.get_payment_status() === "pending"
            );
            if (next) {
                order.select_paymentline(next);
            }
            return true;
        }
        if (result.timed_out) {
            this._showError(
                _t(
                    "The card was not presented in %s seconds, so the charge was cancelled on the terminal. When the customer is ready, press Send again.",
                    this.payment_method_id.xpago_card_timeout
                )
            );
        } else if (result.state === "expired") {
            this._showError(_t("The charge expired on the terminal before it was paid."));
        }
        return false;
    }

    /** Adds the line «Charge for paying in months» of `surcharge.amount` to the sale, its taxes included in the
     *  price, so the sale costs what the card paid. False when the product is not on the register. */
    async _addSurchargeLine(order, surcharge) {
        const product = this.pos.models["product.product"].get(surcharge.product_id);
        if (!product) {
            return false;
        }
        const amount = surcharge.amount;
        const added = await this.pos.addLineToOrder(
            { product_id: product, product_tmpl_id: product.product_tmpl_id, price_unit: amount, qty: 1 },
            order,
            {},
            false
        );
        // Its tax should include the price; if it does not, the price is brought down so the line still costs
        // exactly what was charged.
        for (let i = 0; i < 3 && added; i++) {
            const incl = added.get_price_with_tax();
            if (!incl || Math.abs(incl - amount) < 0.005) {
                break;
            }
            added.set_unit_price((added.price_unit * amount) / incl);
        }
        return true;
    }

    /** The tip line of the order, when this payment line pays the whole order (no other payment, no split). */
    _tillTip(order, line) {
        const tip = order.get_tip?.() || 0;
        if (tip <= 0 || order.payment_ids.some((p) => p !== line)) {
            return 0;
        }
        return line.amount > tip ? tip : 0;
    }

    _termsText(terms) {
        if (!terms) {
            return "";
        }
        const months = terms.filter((t) => t > 1);
        if (!months.length) {
            return _t("Single payment");
        }
        const pricing = this.pos.config.xpago_installment_pricing;
        const free = String(this.pos.config.xpago_terms_interest_free || "")
            .split(/[,;\s]+/)
            .map((t) => parseInt(t, 10));
        const withInterest =
            pricing === "with_interest" ||
            (pricing === "per_term" && months.some((m) => !free.includes(m)));
        return withInterest
            ? _t("Months: %s", months.join(", "))
            : _t("Months without interest: %s", months.join(", "));
    }

    /** Ask Odoo how this payment is charged. With several parts (different accounts or months), the cashier
     *  confirms and the payment line becomes one line per part, each sent to the terminal on its own. */
    async _plan(order, line) {
        let plan;
        try {
            plan = await this._call("xpago_plan", [
                {
                    session_id: this.pos.session?.id,
                    total: order.get_total_with_tax(),
                    amount: line.amount,
                    to_invoice: Boolean(order.is_to_invoice?.()),
                    lines: order.lines.map((l) => ({
                        product_id: l.product_id?.id,
                        qty: l.qty,
                        amount: l.get_price_with_tax(),
                    })),
                },
            ]);
        } catch {
            line.xpagoPart = {};
            return []; // the rules must never stop a charge
        }
        const parts = plan.parts || [];
        if (parts.length <= 1) {
            line.xpagoPart = parts[0] || {};
            return parts;
        }
        const money = (value) => this.env.utils.formatCurrency(value);
        const summary = parts
            .map(
                (p, i) =>
                    `${i + 1}. ${money(p.amount)}` +
                    (plan.show_account && (p.allocations || p.account_name) ? ` → ${this._accountText(p)}` : "") +
                    (this._termsText(p.terms) ? ` (${this._termsText(p.terms)})` : "")
            )
            .join("\n");
        // The dialog keeps line breaks (text-prewrap).
        const intro = _t(
            "Its products go to different accounts or allow different months, so the customer pays each part with the card:"
        );
        const ok = await new Promise((resolve) =>
            this.env.services.dialog.add(
                ConfirmationDialog,
                {
                    title: _t("This sale is charged in %s parts", parts.length),
                    body: `${intro}\n\n${summary}`,
                    confirmLabel: _t("Charge the first part"),
                    cancelLabel: _t("Cancel"),
                    confirm: () => resolve(true),
                    cancel: () => resolve(false),
                },
                { onClose: () => resolve(false) }
            )
        );
        if (!ok) {
            return null;
        }
        line.set_amount(parts[0].amount);
        line.xpagoPart = parts[0];
        for (const part of parts.slice(1)) {
            const extra = this.pos.models["pos.payment"].create({
                pos_order_id: order,
                payment_method_id: this.payment_method_id,
            });
            extra.set_amount(part.amount);
            extra.set_payment_status("pending");
            extra.xpagoPart = part;
            extra.xpagoNoTipScreen = true; // the terminal asks for the tip on the first part only
        }
        return parts;
    }

    /** «The cashier chooses the months»: the cashier picks single payment or one plan among those the payment rules
     *  allow (or the months of the account, when no rule decides), and the terminal gets only that plan. Otherwise
     *  the months of the rules go as they are and the terminal lets the customer choose among them.
     *  Returns the months to send, false for no limit, or null when the cashier closes the list. */
    async _chooseTerms(part = {}, line = null) {
        if (!this.pos.config.xpago_cashier_terms) {
            return part.terms || false;
        }
        let options = part.terms && part.terms.length ? part.terms : null;
        if (!options) {
            const offered = String(this.pos.config.xpago_terms_offered || "")
                .split(/[,;\s]+/)
                .map((t) => parseInt(t, 10))
                .filter((t) => t > 1);
            options = [1, ...offered];
        }
        options = [...new Set(options)].sort((a, b) => a - b);
        if (options.length <= 1) {
            return options.length ? options : [1];
        }
        const total = line ? line.amount : 0;
        const amount = this.env.utils.formatCurrency(total);
        // When the customer pays the months, each plan shows what it really costs (as the terminal will charge it).
        let quote = { priced: false, plans: {} };
        try {
            quote = await this._call("xpago_installment_quote", [
                { amount: total, terms: options, session_id: this.pos.config.current_session_id?.id },
            ]);
        } catch {
            quote = { priced: false, plans: {} }; // the terminal still shows each plan's price
        }
        const fmt = (value) => this.env.utils.formatCurrency(value);
        const label = (months) => {
            if (months === 1) {
                return _t("Single payment");
            }
            const plan = quote.priced && quote.plans?.[String(months)];
            if (plan && plan.surcharge_amount > 0) {
                return _t("%(months)s months: %(each)s per month (total %(total)s)", {
                    months,
                    each: fmt(plan.monthly_amount),
                    total: fmt(plan.amount),
                });
            }
            return _t("%(months)s months without interest (%(each)s per month)", {
                months,
                each: fmt(total / months),
            });
        };
        const picked = await makeAwaitable(this.env.services.dialog, SelectionPopup, {
            title: _t("How does the customer pay %s?", amount),
            list: options.map((months) => ({
                id: months,
                label: label(months),
                isSelected: months === 1,
                item: months,
            })),
        });
        return picked ? [picked] : null;
    }

    /** Where a part is deposited: its account, or each account and its share when the charge is split. */
    _accountText(part) {
        if (part.allocations?.length) {
            return part.allocations
                .map((a) => `${a.account_name} ${this.env.utils.formatCurrency(a.amount)}`)
                .join(" + ");
        }
        return part.account_name || "";
    }

    async _chooseAccount(part = {}) {
        // When this terminal lets the cashier choose, ask for the deposit account before charging; the account of
        // the payment rules comes selected.
        const method = this.payment_method_id;
        const accounts = this.pos.models["payment.xpago.bank.account"]?.getAll() || [];
        if (!method.xpago_choose_account || accounts.length < 2) {
            return null;
        }
        const preset = part.account_id;
        const picked = await makeAwaitable(this.env.services.dialog, SelectionPopup, {
            title: _t("Deposit account"),
            list: accounts.map((account) => ({
                id: account.id,
                label: account.name,
                isSelected: account.id === preset,
                item: account.id,
            })),
        });
        return picked || false;
    }

    async _waitForResult(uuid, charge, order) {
        // Stop asking once the payment line is gone (removed, or the order was left) or the point of sale closes.
        const active = () => Boolean(this.charges[uuid] && !this.charges[uuid].stopped && order.get_paymentline_by_uuid(uuid));
        // «Force done» may hand over the approved charge it already read (force_done.js).
        // Past the payment method's time without a card, Odoo cancels the charge (unless XPago says it was paid).
        const timeout = (this.payment_method_id.xpago_card_timeout || 0) * 1000;
        const deadline = timeout > 0 ? Date.now() + timeout : 0;
        const read = (current) => {
            if (this.charges[uuid]?.forced) {
                return this.charges[uuid].forced;
            }
            if (deadline && Date.now() >= deadline) {
                return this._call("xpago_timeout_charge", [current.id]);
            }
            return this._call("xpago_charge_status", [current.id]);
        };
        const refresh = async (current) => {
            const next = await read(current);
            // The terminal took a card payment of this amount on its own just before this charge (typed on the
            // terminal while the cashier was pressing Card): the cashier says whether it is this sale's.
            if (next?.state === "pending" && next.offer && this.charges[uuid] && !this.charges[uuid].offerAsked) {
                this.charges[uuid].offerAsked = true;
                return this._answerOfferWhileWaiting(next, order, uuid, active);
            }
            return next;
        };
        return waitForCharge(charge, refresh, active, deadline);
    }

    /** Ask the cashier about a card payment the terminal took on its own. Resolves true (it is this sale's), false
     *  (it is not) or null (the dialog was closed). */
    _askTerminalPayment(offer, waiting) {
        const card = [offer.card_brand, offer.card_no && `•••• ${offer.card_no}`].filter(Boolean).join(" ");
        const minutes = Math.round((Date.now() - Date.parse(offer.created_at)) / 60000);
        const when = Number.isFinite(minutes) && minutes >= 1 ? _t("%s min ago", minutes) : _t("A moment ago");
        const body = [
            _t("%(when)s the terminal approved %(amount)s with %(card)s, and that payment is in no sale.", {
                when,
                amount: this.env.utils.formatCurrency(offer.amount),
                card: card || _t("a card"),
            }),
            _t("Is it the payment of this sale? If it is, the customer does not present the card again."),
        ].join("\n\n");
        return new Promise((resolve) =>
            this.env.services.dialog.add(
                ConfirmationDialog,
                {
                    title: _t("The terminal already charged this amount"),
                    body,
                    confirmLabel: _t("Yes, it is this sale's"),
                    cancelLabel: waiting ? _t("No, keep waiting for the card") : _t("No, charge the card"),
                    confirm: () => resolve(true),
                    cancel: () => resolve(false),
                    dismiss: () => resolve(null),
                },
                { onClose: () => resolve(null) }
            )
        );
    }

    async _answerOfferWhileWaiting(charge, order, uuid, active) {
        const yes = await this._askTerminalPayment(charge.offer, true);
        if (!active()) {
            return charge;
        }
        if (!yes) {
            try {
                return await this._call("xpago_decline_terminal_payment", [charge.id]);
            } catch {
                return charge; // offline: the charge keeps waiting for the card all the same
            }
        }
        const line = order.get_paymentline_by_uuid(uuid);
        try {
            const taken = await this._call("xpago_take_terminal_payment", [
                {
                    charge_id: charge.id,
                    payment_id: charge.offer.payment_id,
                    taken_payment_ids: takenPaymentIds(order, line),
                },
            ]);
            if (taken.double_payment) {
                this._showError(
                    _t(
                        "The terminal charged the card for this sale before your answer arrived, so this sale is paid with that charge. The earlier payment of %s is still in no sale: if it was the same customer, refund it on the terminal.",
                        this.env.utils.formatCurrency(taken.double_payment.amount)
                    )
                );
            }
            return taken;
        } catch (error) {
            this._showError(error.data?.message || error.message || String(error));
            return charge;
        }
    }

    close() {
        for (const pending of Object.values(this.charges)) {
            pending.stopped = true;
        }
        return super.close(...arguments);
    }

    async send_payment_cancel(order, uuid) {
        await super.send_payment_cancel(...arguments);
        const pending = this.charges[uuid];
        if (!pending) {
            // The register reloaded while waiting: it no longer follows the charge, so Odoo cancels what is still
            // waiting on the terminal for this sale. A card approved meanwhile stays paid: «Retry» takes it.
            const line = order?.get_paymentline_by_uuid?.(uuid);
            try {
                await this._call("xpago_cancel_order_charges", [
                    { order_uuid: order?.uuid, amount: line?.amount || 0, taken_payment_ids: takenPaymentIds(order, line) },
                ]);
            } catch {
                // nothing to cancel, or offline: «Retry» asks XPago again before charging
            }
            return true;
        }
        if (pending.refundWait) {
            pending.stopped = true; // only stop waiting: there is nothing to cancel on the processor
            return true;
        }
        try {
            const charge = await this._call("xpago_cancel_charge", [pending.id]);
            // A card approved before the cancel arrived stays paid: the waiting loop keeps it.
            return charge.state !== "confirmed";
        } catch (error) {
            this._showError(error.data?.message || error.message || String(error));
            return false;
        }
    }

    /** A refund order paid back with this method: XPago gives the whole card payment of the original sale back to
     *  the same card, the same day. */
    async _refund(order, line) {
        const refundedOrderIds = [
            ...new Set(order.lines.map((l) => l.refunded_orderline_id?.order_id?.id).filter(Boolean)),
        ];
        line.set_payment_status("waitingCard");
        try {
            const result = await this._call("xpago_refund_charge", [
                { amount: line.amount, refunded_order_ids: refundedOrderIds },
            ]);
            if (result.wait_on_terminal) {
                return this._waitForTerminalRefund(order, line, result);
            }
            Object.assign(line, result.payment || {});
            return true;
        } catch (error) {
            this._showError(error.data?.message || error.message || String(error));
            return false;
        }
    }

    /** The processor refused the refund for its fee: the cashier refunds on the terminal, and the register asks
     *  until that refund shows, then completes the line. A refund line shows no Cancel while it waits, so the notice
     *  carries the way out, and the wait has a limit. */
    async _waitForTerminalRefund(order, line, result) {
        const key = line.uuid;
        this.charges[key] = { id: result.charge_id, refundWait: true };
        const stop = () => {
            if (this.charges[key]) {
                this.charges[key].stopped = true;
            }
        };
        const closeNotice = this.env.services.notification.add(result.message, {
            type: "warning",
            sticky: true,
            buttons: [{ name: result.stop_label, onClick: stop }],
        });
        const deadline = Date.now() + 15 * 60 * 1000;
        const active = () =>
            Boolean(this.charges[key] && !this.charges[key].stopped && order.get_paymentline_by_uuid(key)) && Date.now() < deadline;
        let done = false;
        try {
            while (active()) {
                await new Promise((resolve) => setTimeout(resolve, 3000));
                if (!active()) {
                    break;
                }
                let status;
                try {
                    status = await this._call("xpago_refund_status", [{ charge_id: result.charge_id }]);
                } catch (error) {
                    if (error.data?.message) {
                        this._showError(error.data.message);
                        break;
                    }
                    continue; // offline: keep asking
                }
                if (status.state === "refunded") {
                    Object.assign(line, status.payment || {});
                    done = true;
                    break;
                }
            }
        } finally {
            delete this.charges[key];
            closeNotice();
        }
        return done;
    }

    _openTerminalApp(url) {
        // The charge app of the terminal takes the charge when the point of sale runs on the same device.
        const iframe = document.createElement("iframe");
        iframe.style.display = "none";
        iframe.src = url;
        document.body.appendChild(iframe);
        setTimeout(() => iframe.remove(), 1000);
    }

    _showError(message) {
        this.env.services.dialog.add(AlertDialog, { title: _t("XPago"), body: message });
    }
}

register_payment_method("xpago", PaymentXpago);
