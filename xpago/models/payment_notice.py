"""Payment notices: who gets told a payment came in, and what the message says.

XPago always told the chosen users about its own payments (online, terminal, transfer). With "Notify every payment"
on, the payments that do not go through XPago are told too: point of sale sales (cash, other terminals...), payments
registered by hand and bank deposits matched to customer invoices. Every message carries how it was paid, where, who
paid, the deposit account and a summary of the sale it pays, in the language of each user who gets it.

The sale, payment or deposit to tell about is queued while the operation runs and told just before the transaction
commits, once everything it touches (the invoice it pays, the sale it closes) is in place.
"""
import logging
from collections import defaultdict
from datetime import timedelta

from markupsafe import Markup

from odoo import api, fields, models
from odoo.tools import format_amount

_logger = logging.getLogger(__name__)

QUEUE = 'xpago.payment_notices'
MAX_SALE_LINES = 8
# A terminal charge or transfer whose sale is told instead waits this long for its sale; without one by then, it is
# told alone (a charge approved and the sale never finished on the register).
CHARGE_WAITS_FOR_ITS_SALE = timedelta(minutes=10)


# === Message === #

def _money(env, amount, currency):
    return format_amount(env, amount, currency)


def _join(*parts):
    return ' · '.join(str(part) for part in parts if part)


def _phone(partner):
    return partner and (partner.phone or getattr(partner, 'mobile', False)) or ''


def _customer(env, partner, name=None):
    name = (partner and partner.display_name) or name
    if not name:
        return env._("No customer")
    return _join(name, _phone(partner))


def _card(brand, last4):
    return ' '.join(part for part in (brand, last4 and f'•••• {last4}') if part)


def _sale_summary(env, record):
    """The heading, the lines (quantity, name, amount) and the totals of the sale `record` (a point of sale order, a
    sales order or a customer invoice), in `env`'s language. None for anything else."""
    record = record.with_env(env) if record else record
    if not record:
        return None
    currency = record.currency_id
    if record._name == 'pos.order':
        heading = _join(env._("Sale %s", record.pos_reference or record.name),
                        record.account_move and env._("Invoice %s", record.account_move.name))
        lines = [(line.qty, line.full_product_name or line.product_id.display_name, line.price_subtotal_incl)
                 for line in record.lines]
        totals = [(env._("Total"), record.amount_total), (env._("Paid"), record.amount_paid)]
        if record.amount_return > 0:
            totals.append((env._("Change"), record.amount_return))
    elif record._name == 'sale.order':
        invoices = record.invoice_ids.filtered(lambda m: m.state == 'posted' and m.move_type == 'out_invoice')
        heading = _join(env._("Sale %s", record.name), invoices and env._("Invoice %s", ', '.join(invoices.mapped('name'))))
        lines = [(line.product_uom_qty, (line.name or '').split('\n')[0], line.price_total)
                 for line in record.order_line if not line.display_type]
        if invoices:
            paid = sum(invoices.mapped('amount_total')) - sum(invoices.mapped('amount_residual'))
        else:
            paid = sum(tx.amount for tx in record.transaction_ids if tx.state in ('done', 'authorized'))
        totals = [(env._("Total"), record.amount_total), (env._("Paid"), paid),
                  (env._("Due"), max(record.amount_total - paid, 0.0))]
    elif record._name == 'account.move' and record.is_sale_document(include_receipts=True):
        heading = _join(env._("Invoice %s", record.name), record.invoice_origin)
        lines = [(line.quantity, line.product_id.display_name or (line.name or '').split('\n')[0], line.price_total)
                 for line in record.invoice_line_ids if line.display_type == 'product']
        totals = [(env._("Total"), record.amount_total), (env._("Paid"), record.amount_total - record.amount_residual),
                  (env._("Due"), record.amount_residual)]
    else:
        return None
    return {'heading': heading, 'lines': lines, 'totals': totals, 'currency': currency}


def _render(env, title, rows, sales=(), note=None):
    """The message: the title, the rows (label, value; a value may be a list, one per line) and the sales paid."""
    cell = Markup('<td style="padding:2px 12px 2px 0;color:#666;vertical-align:top;white-space:nowrap">%s</td>'
                  '<td style="padding:2px 0;vertical-align:top">%s</td>')
    body = Markup('<p style="margin:0 0 8px 0"><b>%s</b></p>') % title
    table = Markup('').join(
        Markup('<tr>%s</tr>') % (cell % (label, Markup('<br/>').join(value if isinstance(value, (list, tuple)) else [value])))
        for label, value in rows if value)
    body += Markup('<table style="border-collapse:collapse">%s</table>') % table
    if note:
        body += Markup('<p style="margin:8px 0 0 0;color:#666">%s</p>') % note
    for sale in sales:
        if not sale:
            continue
        currency = sale['currency']
        shown = sale['lines'][:MAX_SALE_LINES]
        rows_html = Markup('').join(
            Markup('<tr><td style="padding:1px 12px 1px 0">%s × %s</td><td style="padding:1px 0;text-align:right">%s</td></tr>')
            % (('%g' % qty), name, _money(env, amount, currency)) for qty, name, amount in shown)
        if len(sale['lines']) > MAX_SALE_LINES:
            rows_html += Markup('<tr><td colspan="2" style="color:#666">%s</td></tr>') % env._(
                "... and %s more", len(sale['lines']) - MAX_SALE_LINES)
        body += Markup('<p style="margin:12px 0 4px 0"><b>%s</b></p>') % sale['heading']
        body += Markup('<table style="border-collapse:collapse">%s</table>') % rows_html
        body += Markup('<p style="margin:4px 0 0 0">%s</p>') % ' · '.join(
            f'{label} {_money(env, amount, currency)}' for label, amount in sale['totals'])
    return body


# === Queue === #

def _queue(env, kind, ids):
    """Tell about these records just before the transaction commits (see module docstring)."""
    if not ids:
        return
    data = env.cr.precommit.data
    queue = data.get(QUEUE)
    if queue is None:
        queue = data[QUEUE] = defaultdict(set)
        env.cr.precommit.add(lambda: _flush_queue(env))
    queue[kind].update(ids)


def _flush_queue(env):
    queue = env.cr.precommit.data.pop(QUEUE, None)
    if not queue:
        return
    env = env(su=True)
    for kind, method in (('pos.order', '_xpago_send_sale_notices'),
                         ('account.payment', '_xpago_send_payment_notices'),
                         ('account.partial.reconcile', '_xpago_send_deposit_notices')):
        ids = queue.get(kind)
        if not ids:
            continue
        try:
            with env.cr.savepoint():
                getattr(env[kind].browse(sorted(ids)).exists(), method)()
        except Exception:  # A notice never stops the payment it tells about.
            _logger.exception("XPago: could not send the payment notices of %s %s", kind, sorted(ids))


# === Models === #

class PaymentProvider(models.Model):
    _inherit = 'payment.provider'

    xpago_notify_all = fields.Boolean(
        string="Notify every payment",
        help="Also tell these users about the payments that do not go through XPago: point of sale sales (cash, other "
             "terminals, any method), payments registered by hand and bank deposits matched to customer invoices. "
             "XPago's own payments are told either way.",
    )
    xpago_notify_pos_method_ids = fields.Many2many(
        'pos.payment.method', 'payment_xpago_notify_pos_method_rel', 'provider_id', 'method_id',
        string="Only these register methods",
        help="Point of sale sales are told only when paid with one of these methods. Empty: every method.",
    )
    xpago_notify_journal_ids = fields.Many2many(
        'account.journal', 'payment_xpago_notify_journal_rel', 'provider_id', 'journal_id',
        string="Only these journals", domain=[('type', 'in', ('bank', 'cash', 'credit'))],
        help="Payments registered by hand and bank deposits are told only in these journals. Empty: every journal.",
    )

    @api.model
    def _xpago_notice_provider(self, company):
        """The XPago whose notification settings cover `company`: its own, else the nearest parent company's."""
        if not company:
            return self.browse()
        providers = self.sudo().search([('code', '=', 'xpago'), ('state', '!=', 'disabled'),
                                        ('company_id', 'parent_of', company.id)])
        if not providers:
            return providers
        lineage = [int(part) for part in (company.sudo().parent_path or '').split('/') if part] or [company.id]
        return max(providers, key=lambda p: lineage.index(p.company_id.id) if p.company_id.id in lineage else -1)

    def _xpago_notifies_everything(self):
        self.ensure_one()
        return bool(self.xpago_notify_all and self.xpago_notify_user_ids.filtered('active'))

    def _xpago_send_notice(self, build, record=None, popup=None):
        """Tell the chosen users a payment came in: an inbox message (on the sale, order or invoice when there is
        one, so it opens it), sent by email to those who get their notifications by email, and a pop-up.
        `build(env)` returns (title, rows, sales, note) in `env`'s language; it is called once per language of the
        users. A notice never stops a payment, so failures are only logged."""
        self.ensure_one()
        users = self.sudo().xpago_notify_user_ids.filtered('active')
        if not users:
            return
        by_lang = defaultdict(lambda: self.env['res.users'])
        for user in users:
            by_lang[user.lang or self.company_id.partner_id.lang or 'en_US'] |= user
        for lang, group in by_lang.items():
            try:
                with self.env.cr.savepoint():
                    env = self.with_context(lang=lang).sudo().env
                    title, rows, sales, note = build(env)
                    body = _render(env, title, rows, sales, note)
                    thread = record.with_env(env) if record and 'message_ids' in record._fields else env['mail.thread']
                    thread.message_notify(partner_ids=group.partner_id.ids, subject=title, body=body,
                                          author_id=self.company_id.partner_id.id)
                    summary = ' · '.join(str(v if not isinstance(v, (list, tuple)) else ', '.join(map(str, v)))
                                         for _label, v in rows[:2] if v)
                    for user in group:
                        user._bus_send('simple_notification', {
                            'type': 'success', 'title': title, 'message': popup or summary, 'sticky': False,
                        })
            except Exception:
                _logger.exception("XPago: could not send a payment notice to %s", group.mapped('login'))


class PosOrder(models.Model):
    _inherit = 'pos.order'

    xpago_notified = fields.Boolean(readonly=True, copy=False)

    def action_pos_order_paid(self):
        result = super().action_pos_order_paid()
        _queue(self.env, 'pos.order', self.ids)
        return result

    def _xpago_received_payments(self):
        """The payments of the sale that are money received (not "customer account", not change given back)."""
        self.ensure_one()
        return self.payment_ids.filtered(lambda p: p.amount > 0 and p.payment_method_id.type != 'pay_later')

    def _xpago_send_sale_notices(self):
        for order in self.filtered(lambda o: not o.xpago_notified and o.state in ('paid', 'done', 'invoiced')):
            payments = order._xpago_received_payments()
            provider = self.env['payment.provider']._xpago_notice_provider(order.company_id)
            if not payments or not provider or not provider._xpago_notifies_everything():
                continue
            methods = provider.xpago_notify_pos_method_ids
            if methods and not payments.payment_method_id & methods:
                continue
            order.xpago_notified = True
            charges, transfers = order._xpago_charges_and_transfers(payments)
            charges.write({'notified': True})
            transfers.write({'notified': True})
            provider._xpago_send_notice(lambda env, o=order, p=payments: o.with_env(env)._xpago_sale_notice(p),
                                        record=order)

    def _xpago_charges_and_transfers(self, payments):
        ids = [p.transaction_id for p in payments if p.transaction_id]
        Charge, Transfer = self.env['pos.xpago.charge'].sudo(), self.env['pos.xpago.transfer'].sudo()
        if not ids:
            return Charge, Transfer
        return Charge.search([('payment_id', 'in', ids)]), Transfer.search([('payment_id', 'in', ids)])

    def _xpago_sale_notice(self, payments):
        env = self.env
        payments = payments.with_env(env)
        charges, transfers = self._xpago_charges_and_transfers(payments)
        charges, transfers = charges.with_env(env), transfers.with_env(env)
        currency = self.currency_id
        # Cash change given back is a negative payment of the sale: the money received is what was handed over minus it.
        change = -sum(p.amount for p in self.payment_ids if p.amount < 0 and p.payment_method_id.type != 'pay_later')
        change_payment = change and payments.filtered(lambda p: p.payment_method_id.is_cash_count)[:1]
        how = []
        for payment in payments:
            given_back = change if payment == change_payment else 0.0
            charge = charges.filtered(lambda c: c.payment_id == payment.transaction_id)[:1]
            transfer = transfers.filtered(lambda t: t.payment_id == payment.transaction_id)[:1]
            account = (charge or transfer).bank_account_id
            how.append(_join(
                payment.payment_method_id.name,
                _card(payment.card_brand, payment.card_no),
                (payment.xpago_terms or 0) > 1 and (
                    env._("%s months with interest", payment.xpago_terms) if payment.xpago_with_interest
                    else env._("%s months without interest", payment.xpago_terms)),
                payment.payment_method_authcode and env._("Auth. %s", payment.payment_method_authcode),
                transfer.clabe_last4 and env._("CLABE ending in %s", transfer.clabe_last4),
                account and env._("deposited in %s", account.name),
                given_back and env._("handed over %(given)s, change %(change)s",
                                     given=_money(env, payment.amount, currency), change=_money(env, given_back, currency)),
                len(payments) > 1 and _money(env, payment.amount - given_back, currency),
            ))
        cashier = getattr(self, 'cashier', False) or self.user_id.name
        rows = [
            (env._("How it was paid"), how),
            (env._("Where"), _join(self.config_id.name, cashier and env._("served by %s", cashier))),
            (env._("Customer"), _customer(env, self.partner_id)),
        ]
        title = env._("Payment received: %s", _money(env, sum(payments.mapped('amount')) - change, currency))
        return title, rows, [_sale_summary(env, self)], None


class AccountPayment(models.Model):
    _inherit = 'account.payment'

    xpago_notified = fields.Boolean(readonly=True, copy=False)

    def action_post(self):
        result = super().action_post()
        _queue(self.env, 'account.payment', self.ids)
        return result

    def _xpago_is_told_elsewhere(self):
        """The payments some other notice already tells about: XPago's own online payments, and the payments a
        point of sale session books when it closes (its sales were told one by one)."""
        self.ensure_one()
        tx = self.payment_transaction_id
        return bool(self.pos_session_id or self.pos_payment_method_id or (tx and tx.provider_code == 'xpago'))

    def _xpago_send_payment_notices(self):
        for payment in self.filtered(lambda p: not p.xpago_notified and p.state not in ('draft', 'canceled', 'rejected')
                                     and p.payment_type == 'inbound' and p.partner_type == 'customer'
                                     and p.amount > 0):
            if payment._xpago_is_told_elsewhere():
                continue
            provider = self.env['payment.provider']._xpago_notice_provider(payment.company_id)
            if not provider or not provider._xpago_notifies_everything():
                continue
            if provider.xpago_notify_journal_ids and payment.journal_id not in provider.xpago_notify_journal_ids:
                continue
            payment.xpago_notified = True
            invoices = payment.reconciled_invoice_ids
            provider._xpago_send_notice(lambda env, p=payment: p.with_env(env)._xpago_payment_notice(),
                                        record=invoices[:1] if len(invoices) == 1 else payment)

    def _xpago_payment_notice(self):
        env = self.env
        tx = self.payment_transaction_id
        invoices = self.reconciled_invoice_ids
        rows = [
            (env._("How it was paid"), _join(
                tx and env._("Online (%s)", tx.provider_id.name),
                self.payment_method_line_id.name, self.memo)),
            (env._("Deposited in"), self.journal_id.name),
            (env._("Customer"), _customer(env, self.partner_id)),
            (env._("Registered by"), self.create_uid.name),
        ]
        note = None if invoices else env._("Not matched to an invoice yet (advance payment or credit in favor).")
        title = env._("Payment received: %s", _money(env, self.amount, self.currency_id))
        return title, rows, [_sale_summary(env, invoice) for invoice in invoices[:3]], note


class AccountPartialReconcile(models.Model):
    _inherit = 'account.partial.reconcile'

    @api.model_create_multi
    def create(self, vals_list):
        partials = super().create(vals_list)
        _queue(self.env, 'account.partial.reconcile', partials.ids)
        return partials

    def _xpago_send_deposit_notices(self):
        """A bank deposit matched straight to customer invoices (no payment registered): one notice per deposit."""
        invoices_by_line = defaultdict(lambda: self.env['account.move'])
        for partial in self:
            for line, other in ((partial.debit_move_id, partial.credit_move_id),
                                (partial.credit_move_id, partial.debit_move_id)):
                invoice, deposit = line.move_id, other.move_id.statement_line_id
                if (invoice.move_type in ('out_invoice', 'out_receipt') and deposit
                        and not other.move_id.origin_payment_id and not deposit.xpago_notified):
                    invoices_by_line[deposit] |= invoice
        for deposit, invoices in invoices_by_line.items():
            if deposit.amount <= 0:
                continue
            provider = self.env['payment.provider']._xpago_notice_provider(deposit.company_id)
            if not provider or not provider._xpago_notifies_everything():
                continue
            if provider.xpago_notify_journal_ids and deposit.journal_id not in provider.xpago_notify_journal_ids:
                continue
            deposit.xpago_notified = True
            provider._xpago_send_notice(
                lambda env, d=deposit, i=invoices: d.with_env(env)._xpago_deposit_notice(i.with_env(env)),
                record=invoices[:1] if len(invoices) == 1 else None)


class AccountBankStatementLine(models.Model):
    _inherit = 'account.bank.statement.line'

    xpago_notified = fields.Boolean(readonly=True, copy=False)

    def _xpago_deposit_notice(self, invoices):
        env = self.env
        rows = [
            (env._("How it was paid"), _join(env._("Bank deposit or transfer"), self.payment_ref)),
            (env._("Deposited in"), self.journal_id.name),
            (env._("Customer"), _customer(env, self.partner_id or invoices.partner_id[:1], self.partner_name)),
        ]
        title = env._("Deposit received: %s", _money(env, self.amount, self.currency_id or self.journal_id.currency_id
                                                        or self.company_id.currency_id))
        return title, rows, [_sale_summary(env, invoice) for invoice in invoices[:3]], None
