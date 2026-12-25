import hashlib
import re
import hmac
import logging
import pprint
import threading
import time

import requests
from markupsafe import Markup

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError
from odoo.modules import module as odoo_module
from odoo.tools import SQL

from odoo.addons.xpago import const, failover

INSTALLMENT_PRICING = [
    ('interest_free', "Interest-free: my business pays"),
    ('with_interest', "With interest: the customer pays"),
    ('interest_free_up_to_limit', "Interest-free up to my limit"),
]

_logger = logging.getLogger(__name__)

# The charges that can name the account their money is deposited in.
ROUTABLE = re.compile(r'^/v1/(checkouts|terminal-charges|saved-cards/[^/]+/payments)$')

# When each provider's connection status was last written by this worker, and whether that call worked.
_status_written = {}
_status_lock = threading.Lock()


class PaymentProvider(models.Model):
    _inherit = 'payment.provider'

    code = fields.Selection(selection_add=[('xpago', "XPago")], ondelete={'xpago': 'set default'})
    xpago_api_key = fields.Char(
        string="XPago key", required_if_provider='xpago', copy=False, groups='base.group_system',
        help="The key XPago gave you when your account was opened: xpk_test_… charges nothing (test mode), "
             "xpk_live_… charges for real (enabled).",
    )
    xpago_installment_rule_ids = fields.One2many(
        'payment.xpago.installment.rule', 'provider_id', string="Months without interest", copy=True,
    )
    xpago_single_payment = fields.Boolean(
        string="Always offer a single payment", default=True,
        help="Offer paying in one go besides the months without interest of the amount.",
    )
    xpago_installment_pricing = fields.Selection(
        INSTALLMENT_PRICING, string="Who pays the months", default='interest_free', required=True,
        help="Interest-free: your business pays what each plan costs, and the customer pays the cash price in every "
             "plan. With interest: the customer pays it, so each plan costs more and you receive what a single payment "
             "leaves you. Interest-free up to your limit: your business pays up to the limit set in your XPago account "
             "and the customer pays what goes past it. What the customer pays on top is added to the sale as a line "
             "(«Charge for paying in months»), so the sale, the invoice and the payment match. Payments in pesos only.")
    xpago_installment_product_id = fields.Many2one(
        'product.product', string="Product for the months' charge", ondelete='restrict',
        default=lambda self: self.env.ref('xpago.product_installment_surcharge', raise_if_not_found=False),
        help="The line added to the sale when the customer pays more for paying in months. Its taxes are those of "
             "the invoice line (IVA included in the price).")
    xpago_business_name = fields.Char(
        string="Name your customers see",
        help="The business name shown on the transfer screen, its printed slip and the WhatsApp message, instead of "
             "the company's legal name. Empty: the name of your XPago account.")
    xpago_usd_rate = fields.Selection(
        [('odoo', "Odoo's"), ('xpago', "XPago's")], string="Exchange rate for sales in dollars", default='odoo',
        required=True,
        help="A sale in US dollars is charged to the card in pesos. Odoo's: at Odoo's rate of the day, so the customer "
             "pays exactly the pesos Odoo shows (while Odoo has no dollar rate, XPago's is used). XPago's: Banxico's "
             "FIX plus the markup set in your XPago account. Paid by card only: no transfer, no hold, no split "
             "between accounts.")
    xpago_offer_bank_transfer = fields.Boolean(
        string="Offer bank transfer (one-time CLABE)",
        help="The XPago payment page of the online store, payment links and invoices also offers paying by SPEI "
             "transfer to a CLABE made for that payment alone. The payment is confirmed by itself when the money "
             "arrives. Your XPago account must have transfers turned on; small amounts may only be paid by card.",
    )
    xpago_embedded_checkout = fields.Boolean(
        string="Pay inside the page",
        help="The XPago payment form opens inside your own page (online store, invoices, payment links) instead of "
             "taking the customer to XPago's payment page. It takes the colors set in your XPago account "
             "(Configuración › Organización › Diseño).",
    )
    @api.model
    def _xpago_dollar_sale(self, currency, company):
        """A sale priced in US dollars by a business that keeps its books in pesos: charged to the card in pesos at an
        exchange rate, by card only, without saving the card, holding the amount or splitting it between accounts."""
        return currency.name == 'USD' and company.currency_id.name == 'MXN'

    def _xpago_currency_fields(self, currency, company=None):
        """The currency of a charge, and for a sale in dollars the exchange rate it is charged at (none: XPago's)."""
        if currency.name != 'USD':
            return {'currency': currency.name}
        rate = self._xpago_odoo_dollar_rate(company or self.company_id)
        return {'currency': 'USD', 'exchange_rate': rate} if rate else {'currency': 'USD'}

    def _xpago_odoo_dollar_rate(self, company):
        """Pesos per dollar in Odoo today, four decimals; None when the provider uses XPago's rate or Odoo has no
        dollar rate (without one Odoo counts a dollar as a peso)."""
        self.ensure_one()
        usd, local = self.env.ref('base.USD'), company.currency_id
        if self.xpago_usd_rate != 'odoo' or local.name != 'MXN':
            return None
        today = fields.Date.context_today(self)
        companies = company | company.parent_ids
        if not self.env['res.currency.rate'].sudo().search_count([
                ('currency_id', '=', usd.id), ('name', '<=', today),
                '|', ('company_id', '=', False), ('company_id', 'in', companies.ids)], limit=1):
            return None
        rate = round(usd._get_conversion_rate(usd, local, company, today), 4)
        return rate if 1 < rate < 1000 else None

    xpago_bank_account_ids = fields.One2many(
        'payment.xpago.bank.account', 'provider_id', string="Deposit accounts", context={'active_test': False},
    )
    xpago_saved_card_deposit_account = fields.Boolean(
        string="Saved-card charges name the account", groups='base.group_system',
        help="Turn it on once XPago confirms that a charge on a saved card (subscriptions, card on file charges) can "
             "name its deposit account. Until then those charges go to the XPago default account, whatever the "
             "payment rules say.",
    )
    xpago_allocate = fields.Boolean(
        string="One charge split between accounts",
        help="When the XPago payment rules send the products of one sale to different accounts, the customer pays "
             "once and XPago deposits each part in its account (up to 5 accounts). Off: the register splits the sale "
             "into one charge per account, and the online store, payment links and saved-card charges deposit the "
             "whole sale in one account. Sales whose products allow different months are still charged apart.",
    )
    xpago_deposit_warning = fields.Char(
        string="Deposit account warning", compute='_compute_xpago_deposit_warning',
        help="Set when a payment rule names a deposit account that no longer exists in XPago.",
    )
    xpago_deposit_warning_sent = fields.Boolean(readonly=True, copy=False)
    xpago_notify_user_ids = fields.Many2many(
        'res.users', 'payment_xpago_notify_user_rel', 'provider_id', 'user_id', string="Notify payments to",
        domain=[('share', '=', False)],
        help="These users get an Odoo notification (inbox and pop-up) for each payment received with XPago.",
    )

    xpago_notify_url = fields.Char(
        string="Instant notices", readonly=True, copy=False,
        help="The address of this Odoo where XPago sends a notice the moment a payment changes, so it is confirmed "
             "right away. Empty: not turned on yet; payments are still confirmed by the scheduled check.",
    )
    xpago_notify_secret = fields.Char(string="Instant notices secret", readonly=True, copy=False,
                                      groups='base.group_system')

    xpago_neutralized = fields.Boolean(
        string="Neutralized copy", readonly=True, copy=False,
        help="This database is a neutralized copy: XPago was switched off and its key removed, so the copy never "
             "charges with the real account. Write a test key to try XPago here.",
    )
    xpago_connection_state = fields.Selection(
        [('unknown', "Not checked yet"), ('ok', "Connected"), ('error', "Error")], string="Connection",
        compute='_compute_xpago_connection',
    )
    xpago_environment = fields.Selection(
        [('test', "Test (charges nothing)"), ('live', "Real")], string="Environment",
        compute='_compute_xpago_connection', help="Read from the XPago key: xpk_test_ or xpk_live_.",
    )
    xpago_account_name = fields.Char(string="XPago account", compute='_compute_xpago_connection')
    xpago_last_ok_at = fields.Datetime(string="Last call that worked", compute='_compute_xpago_connection')
    xpago_last_error_at = fields.Datetime(string="Last error at", compute='_compute_xpago_connection')
    xpago_last_error = fields.Char(string="Last error", compute='_compute_xpago_connection')

    xpago_needs_connect = fields.Boolean(
        compute='_compute_xpago_needs_connect',
        help="The key is not an XPago key (xpk_…): payments do not go through until the XPago account is connected.",
    )
    xpago_has_key = fields.Boolean(
        compute='_compute_xpago_needs_connect',
        help="An XPago key is saved. Lets the form show its buttons to people who may not see the key itself.",
    )

    # === COMPUTE METHODS === #

    @api.depends('code', 'xpago_api_key')
    def _compute_xpago_needs_connect(self):
        for provider in self:
            key = provider.sudo().xpago_api_key or ''
            provider.xpago_needs_connect = provider.code == 'xpago' and not key.startswith(const.KEY_PREFIX)
            provider.xpago_has_key = bool(key)

    @api.depends('xpago_api_key')
    def _compute_xpago_connection(self):
        statuses = {
            status.provider_id.id: status
            for status in self.env['payment.xpago.connection'].sudo().search([('provider_id', 'in', self.ids)])
        }
        for provider in self:
            status = statuses.get(provider.id)
            key = provider.sudo().xpago_api_key or ''
            provider.xpago_environment = (
                'test' if key.startswith('xpk_test_') else 'live' if key.startswith('xpk_live_') else False
            )
            provider.xpago_account_name = status.account_name if status else False
            provider.xpago_last_ok_at = status.last_ok_at if status else False
            provider.xpago_last_error_at = status.last_error_at if status else False
            provider.xpago_last_error = status.last_error if status else False
            # A call that works clears the error: the error shows only while it is the latest news.
            if not status or not (status.last_ok_at or status.last_error_at):
                provider.xpago_connection_state = 'unknown'
            else:
                provider.xpago_connection_state = 'error' if status.last_error else 'ok'

    def _compute_feature_support_fields(self):
        """Override of `payment`: XPago saves cards, holds and captures once (in full or in part) and refunds a
        payment in full: a saved card's any day, a checkout's the same day."""
        super()._compute_feature_support_fields()
        self.filtered(lambda p: p.code == 'xpago').update({
            'support_tokenization': True,
            'support_manual_capture': 'partial',
            'support_refund': 'full_only',
        })

    # === CONSTRAINT METHODS === #

    @api.constrains('state', 'xpago_api_key')
    def _check_xpago_api_key_before_enabling(self):
        for provider in self.filtered(lambda p: p.code == 'xpago' and p.state != 'disabled'):
            key = provider.sudo().xpago_api_key
            if not key:
                raise ValidationError(_("Write the key XPago gave you before enabling it."))
            prefix = const.KEY_PREFIXES.get(provider.state)
            if prefix and not key.startswith(prefix):
                raise ValidationError(_(
                    "This XPago key does not match the state: test mode takes a key that starts with xpk_test_, "
                    "enabled takes one that starts with xpk_live_."))

    # === BUSINESS METHODS === #

    @api.model
    def _get_compatible_providers(self, company_id, *args, **kwargs):
        """Override of `payment`: a company that has its own XPago pays with it alone. Odoo also offers the providers of
        the parent companies (a branch may pay through the XPago of its main company), which showed XPago twice."""
        providers = super()._get_compatible_providers(company_id, *args, **kwargs)
        xpago = providers.filtered(lambda provider: provider.code == 'xpago')
        if len(xpago) < 2:
            return providers
        company = self.env['res.company'].sudo().browse(company_id)
        lineage = [int(part) for part in (company.parent_path or '').split('/') if part] or [company.id]

        def nearness(provider):
            # The company of the payment itself is the nearest; a provider for every company, the farthest.
            return lineage.index(provider.company_id.id) if provider.company_id.id in lineage else -1

        nearest = max(nearness(provider) for provider in xpago)
        return providers - xpago.filtered(lambda provider: nearness(provider) < nearest)

    def _get_default_payment_method_codes(self):
        """Override of `payment` to return the default payment method codes."""
        self.ensure_one()
        if self.code != 'xpago':
            return super()._get_default_payment_method_codes()
        return const.DEFAULT_PAYMENT_METHOD_CODES

    def _xpago_allowed_terms(self, amount):
        """The months without interest the checkout offers for `amount`, with 1 for the single payment. None lets
        the checkout offer every plan of the XPago account."""
        self.ensure_one()
        rules = self.xpago_installment_rule_ids.sorted('min_amount')
        if not rules:
            return None
        rule = rules.filtered(lambda r: r.min_amount <= amount)[-1:]
        terms = rule._parse_terms() if rule else []
        return sorted({1, *terms} if self.xpago_single_payment or not terms else set(terms))

    def _xpago_terms_within(self, amount, terms=None):
        """``terms`` (the months the payment rules allow, None for no limit) narrowed to what the provider allows for
        ``amount``; single payment when nothing is left. None: no limit at all."""
        self.ensure_one()
        allowed = self._xpago_allowed_terms(amount)
        if allowed is None:
            return sorted(set(terms)) if terms else None
        if not terms:
            return allowed
        return [t for t in allowed if t in terms] or [1]

    # === WHO PAYS THE MONTHS === #

    @api.model
    def _xpago_priced_months(self, pricing):
        """Whether the customer may pay more for the months (a plan priced with interest)."""
        return pricing in ('with_interest', 'interest_free_up_to_limit')

    def _xpago_pricing_fields(self, pricing, currency, company=None):
        """What a charge carries to price its months: nothing when the business pays them (as always), and never on
        a sale in dollars (the months are priced in pesos only)."""
        self.ensure_one()
        if not self._xpago_priced_months(pricing) or currency.name != 'MXN' \
                or self._xpago_dollar_sale(currency, company or self.company_id):
            return {}
        return {'installment_pricing': pricing}

    def _xpago_installment_quote(self, amount, channel, pricing, terms=None):
        """What `amount` costs in each plan (months -> {'amount', 'monthly_amount', 'surcharge_amount'}), priced as
        the charge will be. Empty when XPago does not answer: the terminal or the checkout still shows the prices."""
        self.ensure_one()
        params = {'amount': round(amount, 2), 'channel': channel, 'installment_pricing': pricing}
        if terms:
            params['installments'] = sorted(set(terms))
        try:
            answer = self._xpago_make_request('GET', '/v1/installment-quote', params=params)
        except ValidationError as error:
            _logger.warning("XPago: could not quote the months of %s: %s", amount, error)
            return {}
        return {row['installments']: row for row in answer.get('data') or []
                if isinstance(row, dict) and isinstance(row.get('installments'), int)}

    def _xpago_installment_product(self):
        """The product of the line that holds what the customer paid for the months."""
        self.ensure_one()
        return self.sudo().xpago_installment_product_id \
            or self.env.ref('xpago.product_installment_surcharge', raise_if_not_found=False)

    @api.model
    def _xpago_setup_installment_taxes(self, companies):
        """The months' charge carries, for each company that has none on it yet, its sales tax with the price
        including it (IVA 16% incluido), so the line costs exactly what the customer paid. An existing sales tax of
        the same rate that includes the price is used; otherwise the company's default one is copied as such."""
        product = self.env.ref('xpago.product_installment_surcharge', raise_if_not_found=False)
        if not product:
            return
        product = product.sudo()
        Tax = self.env['account.tax'].sudo()
        for company in companies.sudo():
            if product.taxes_id.filtered(lambda t: t.company_id == company):
                continue
            default = company.account_sale_tax_id
            if not default or not default.active or default.amount_type != 'percent':
                continue
            included = Tax.search([
                ('company_id', '=', company.id), ('type_tax_use', '=', 'sale'), ('amount_type', '=', 'percent'),
                ('amount', '=', default.amount), ('tax_group_id', '=', default.tax_group_id.id),
            ]).filtered(lambda t: t.price_include)[:1]
            if not included and default.price_include:
                included = default
            if not included:
                included = default.copy({
                    'name': _("%s (price included)", default.name),
                    'price_include': True,
                })
            product.with_company(company).taxes_id = [fields.Command.link(included.id)]

    @api.model
    def _xpago_connect_url(self):
        return self.env['ir.config_parameter'].sudo().get_param(const.CONNECT_URL_PARAM) or const.CONNECT_URL

    def action_xpago_exchange_rate(self):
        """Today's dollar in XPago (Banxico's FIX plus the business's markup), beside Odoo's."""
        self.ensure_one()
        quote = self._xpago_make_request('GET', '/v1/exchange-rate', params={'currency': 'USD'})
        markup = quote.get('markup') or {}
        lines = [_("XPago: %(rate)s pesos per dollar (Banxico's FIX of %(date)s: %(fix)s, plus your markup %(markup)s).",
                   rate=f"{quote.get('rate', 0):,.4f}", date=quote.get('base_rate_date') or '',
                   fix=f"{quote.get('base_rate', 0):,.4f}", markup=f"{markup.get('amount') or 0:,.4f}")]
        odoo = self._xpago_odoo_dollar_rate(self.company_id) if self.company_id.currency_id.name == 'MXN' else None
        if self.xpago_usd_rate == 'odoo':
            lines.append(_("Odoo today: %s pesos per dollar. Sales in dollars are charged at this one.", f"{odoo:,.4f}")
                         if odoo else _("Odoo has no dollar rate: sales in dollars are charged at XPago's."))
        else:
            lines.append(_("Sales in dollars are charged at XPago's rate."))
        return {'type': 'ir.actions.client', 'tag': 'display_notification', 'params': {
            'type': 'info', 'sticky': True, 'title': _("Dollar exchange rate"), 'message': '\n'.join(lines)}}

    def action_xpago_connect(self):
        return {'type': 'ir.actions.act_url', 'url': self._xpago_connect_url(), 'target': 'new'}

    @api.model
    def _xpago_providers_to_connect(self, company=None):
        """The XPago providers of the company in use (enabled, in test, or holding a key) whose key is not an XPago
        key, for the warnings of the settings."""
        company = company or self.env.company
        providers = self.sudo().search([('code', '=', 'xpago'), ('company_id', 'in', company.parent_ids.ids)])
        return providers.filtered(lambda p: p.xpago_needs_connect and (p.state != 'disabled' or p.xpago_api_key))

    def _xpago_sync_bank_accounts(self):
        """Read the deposit accounts from XPago: new ones are added, renamed ones updated, removed ones archived."""
        Account = self.env['payment.xpago.bank.account'].sudo().with_context(active_test=False)
        for provider in self.filtered(lambda p: p.code == 'xpago' and p.state != 'disabled' and not p.xpago_needs_connect):
            answer = provider._xpago_make_request('GET', '/v1/deposit-accounts')
            existing = {account.xpago_id: account for account in Account.search([('provider_id', '=', provider.id)])}
            seen = set()
            for sequence, remote in enumerate(answer.get('data') or []):
                values = {'name': remote.get('name') or remote['id'], 'is_default': bool(remote.get('is_default')),
                          'sequence': sequence, 'active': True}
                seen.add(remote['id'])
                if remote['id'] in existing:
                    existing[remote['id']].write(values)
                else:
                    Account.create({**values, 'provider_id': provider.id, 'xpago_id': remote['id']})
            for xpago_id, account in existing.items():
                if xpago_id not in seen and account.active:
                    account.active = False
            provider.invalidate_recordset(['xpago_deposit_warning'])
            provider._xpago_notify_deposit_warning()

    def write(self, vals):
        if vals.get('xpago_api_key'):
            vals = {**vals, 'xpago_neutralized': False}
        if 'xpago_api_key' in vals:
            # Another key may be another XPago account: its notices are turned on again for it.
            vals = {**vals, 'xpago_notify_url': False, 'xpago_notify_secret': False}
        res = super().write(vals)
        if self._xpago_priced_months(vals.get('xpago_installment_pricing')):
            self._xpago_setup_installment_taxes(self.company_id)
        if {'xpago_api_key', 'state'} & set(vals) and any(p.code == 'xpago' for p in self):
            # Read the accounts a moment later, outside this request: a network call here could hold the record.
            self.env.ref('xpago.ir_cron_sync_bank_accounts')._trigger()
        return res

    @api.model
    def _xpago_cron_sync_bank_accounts(self):
        for provider in self.search([('code', '=', 'xpago')]):
            try:
                with self.env.cr.savepoint():
                    provider._xpago_sync_bank_accounts()
            except Exception as error:  # noqa: BLE001 - one account failing must not stop the others
                _logger.warning("XPago: could not read the deposit accounts of %s: %s", provider.name, error)
            if provider._xpago_notify_needs_registration():
                try:
                    with self.env.cr.savepoint():
                        provider._xpago_register_notify()
                except Exception as error:  # noqa: BLE001 - the scheduled check still confirms the payments
                    _logger.warning("XPago: could not turn on the instant notices of %s: %s", provider.name, error)

    # === INSTANT NOTICES === #

    def _xpago_notify_endpoint(self):
        self.ensure_one()
        return self.get_base_url().rstrip('/') + const.NOTIFY_ROUTE

    def _xpago_notify_needs_registration(self):
        """Enabled with an XPago key, and its notices not registered at this Odoo's current address."""
        self.ensure_one()
        provider = self.sudo()
        return (provider.code == 'xpago' and provider.state != 'disabled' and not provider.xpago_needs_connect
                and (not provider.xpago_notify_secret or provider.xpago_notify_url != provider._xpago_notify_endpoint()))

    def _xpago_register_notify(self):
        """Tell XPago where to send the notices of this key's account, and keep the secret they come signed with."""
        self.ensure_one()
        url = self._xpago_notify_endpoint()
        answer = self._xpago_make_request('PUT', '/v1/notify', json={'url': url})
        if not answer.get('secret'):
            raise ValidationError(_("XPago did not turn on the instant notices."))
        self.sudo().write({'xpago_notify_url': url, 'xpago_notify_secret': answer['secret']})

    def action_xpago_register_notify(self):
        self.ensure_one()
        try:
            self._xpago_register_notify()
        except ValidationError as error:
            return self._xpago_notification(_("Instant notices not turned on"), str(error), 'danger')
        return self._xpago_notification(
            _("Instant notices turned on"),
            _("Payments are confirmed the moment XPago receives them."), 'success')

    @api.model
    def _xpago_verify_notice(self, body, timestamp, signature, now=None):
        """The XPago provider whose secret signed this notice, or an empty recordset. A notice signed more than
        five minutes away from now is refused, so a captured one cannot be sent again later."""
        try:
            sent_at = int(timestamp or '')
        except ValueError:
            return self.browse()
        now = time.time() if now is None else now
        if abs(now - sent_at) > const.NOTIFY_TOLERANCE_SECONDS or not (signature or '').startswith('v1='):
            return self.browse()
        signed = f'{sent_at}.'.encode() + body
        for provider in self.sudo().search([('code', '=', 'xpago'), ('xpago_notify_secret', '!=', False)]):
            expected = hmac.new(provider.xpago_notify_secret.encode(), signed, hashlib.sha256).hexdigest()
            if hmac.compare_digest(signature[3:].encode(), expected.encode()):
                return provider
        return self.browse()

    def _xpago_handle_notice(self, notice):
        """Read again what the notice names and apply what XPago answers, the same way the scheduled actions do. The
        notice's content decides nothing: it only says what to read. Returns the records read again."""
        self.ensure_one()
        obj = notice.get('object') if isinstance(notice, dict) else None
        if not isinstance(obj, dict) or not obj.get('id'):
            return []
        kind, object_id = obj.get('kind'), str(obj['id'])
        payment_id, reference = str(obj.get('payment_id') or ''), str(obj.get('reference') or '')
        env = self.sudo().env
        Tx, Charge, Transfer = env['payment.transaction'], env['pos.xpago.charge'], env['pos.xpago.transfer']
        open_tx = [('provider_id', '=', self.id), ('state', 'in', ('draft', 'pending'))]
        txs, charges, transfers = Tx, Charge, Transfer
        if kind == 'checkout':
            txs = Tx.search(open_tx + [('xpago_card_id', '=', False), ('provider_reference', '=', object_id)])
            transfers = Transfer.search([('provider_id', '=', self.id), ('xpago_id', '=', object_id)])
        elif kind == 'saved_card':
            txs = Tx.search(open_tx + [('xpago_card_id', '=', object_id)])
            if payment_id:
                txs = txs.filtered(lambda tx: tx.provider_reference in (False, payment_id))
        elif kind == 'terminal_charge':
            domain = [('provider_id', '=', self.id), ('xpago_id', '=', object_id)]
            if reference:
                domain = ['|', ('external_id', '=', reference)] + domain
            charges = Charge.search(domain)
        elif kind == 'payment':
            txs = Tx.search(open_tx + [('provider_reference', '=', object_id)])
            charges = Charge.search([('provider_id', '=', self.id), ('payment_id', '=', object_id)])
            transfers = Transfer.search([('provider_id', '=', self.id), ('payment_id', '=', object_id)])
        done = []
        for tx in txs:
            if self._xpago_notice_step(tx, lambda tx=tx: tx._handle_notification_data('xpago', tx._xpago_fetch_payment_data())):
                done.append(tx)
        for charge in charges:
            if charge.state == 'pending':
                step = charge._xpago_refresh
            elif charge.state == 'confirmed':
                step = charge._xpago_read_refunded  # a refund made outside Odoo
            else:
                continue
            if self._xpago_notice_step(charge, step):
                done.append(charge)
        for transfer in transfers:
            if self._xpago_notice_step(transfer, transfer._xpago_refresh):
                done.append(transfer)
        if kind == 'payment' and not (txs or charges or transfers):
            # A card payment the processor did not tie to its charge (a foreign card): the terminal it names says
            # which charge it paid. One typed on the terminal before any charge is offered to the cashier of the
            # charge sent right after it, still waiting for the card.
            found = []

            def take_or_offer():
                payment = self._xpago_make_request('GET', f'/v1/payments/{object_id}')
                taken = Charge._xpago_take_loose_payment(self, payment)
                found.extend(taken or Charge._xpago_offer_to_waiting_charge(self, payment))

            self._xpago_notice_step(self, take_or_offer)
            done.extend(found)
        return done

    def _xpago_notice_step(self, record, step):
        try:
            with self.env.cr.savepoint():
                step()
            return True
        except Exception as error:  # noqa: BLE001 - one record failing must not stop the others; polling retries
            _logger.warning("XPago: could not read back %s after a notice: %s", record.display_name, error)
            return False

    def _xpago_allocations(self, by_account, amount):
        """How one charge of ``amount`` is split between deposit accounts, as XPago takes it (``allocations``), or
        None when it goes whole to one account.

        ``by_account``: (payment.xpago.bank.account, amount) pairs of a part of the plan; an empty account is what
        the default account receives. Every share keeps its proportion of ``amount`` (discounts and rounding are
        spread), the default account takes what the named accounts leave."""
        self.ensure_one()
        if not self.xpago_allocate or not by_account:
            return None
        currency = self.main_currency_id or self.company_id.currency_id
        named, unnamed = {}, 0.0
        for account, share in by_account:
            if share <= 0:
                continue
            xpago_id = self._xpago_bank_account_id(account)
            if xpago_id:
                named.setdefault(xpago_id, [account, 0.0])[1] += share
            else:
                unnamed += share
        grand = sum(share for _account, share in named.values()) + unnamed
        if not named or grand <= 0 or (len(named) == 1 and currency.is_zero(unnamed)):
            return None  # one account takes it all: the charge names it as before
        factor = amount / grand
        parts = [{'deposit_account_id': xpago_id, 'amount': currency.round(share * factor),
                  'absorbs_fee': not account.xpago_no_fee, 'account': account}
                 for xpago_id, (account, share) in named.items()]
        if currency.is_zero(unnamed):
            # No default-account share: the parts take the whole amount, to the centavo.
            largest = max(parts, key=lambda p: p['amount'])
            largest['amount'] = currency.round(largest['amount'] + amount - sum(p['amount'] for p in parts))
            if not any(p['absorbs_fee'] for p in parts):
                largest['absorbs_fee'] = True  # XPago needs someone to pay the fee
        parts = [p for p in parts if currency.compare_amounts(p['amount'], 0) > 0]
        leftover = currency.compare_amounts(amount, sum(p['amount'] for p in parts)) > 0
        if not parts or len(parts) + (1 if leftover else 0) > 5:
            return None  # more accounts than XPago splits a charge in: the old way
        return parts

    @api.model
    def _xpago_allocations_payload(self, parts):
        """The split of a charge as the XPago API takes it."""
        return [{'deposit_account_id': p['deposit_account_id'], 'amount': p['amount'], 'absorbs_fee': p['absorbs_fee']}
                for p in parts]

    def _xpago_bank_account_id(self, account):
        """The XPago id of a deposit account, when it is still active and belongs to this provider."""
        self.ensure_one()
        return account.xpago_id if account and account.active and account.provider_id == self else None

    # === CONNECTION STATUS === #

    def action_xpago_test_connection(self):
        """Ask XPago for the account of this key: proves the key, the environment and the way to XPago."""
        self.ensure_one()
        try:
            account = self._xpago_make_request('GET', '/v1/account')
        except ValidationError as error:
            self._xpago_save_status(ok=False, error=str(error))
            return self._xpago_notification(_("XPago did not answer"), str(error), 'danger')
        name = account.get('name') or account.get('legal_name') or ''
        self._xpago_save_status(ok=True, account_name=name)
        return self._xpago_notification(_("Connected to XPago"), name or _("The key works."), 'success')

    def _xpago_notification(self, title, message, kind):
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {'title': title, 'message': message, 'type': kind, 'sticky': kind == 'danger',
                       'next': {'type': 'ir.actions.client', 'tag': 'soft_reload'}},
        }

    def _xpago_save_status(self, ok, error=None, account_name=None):
        """The «Test connection» button: written at once, whatever the request does after."""
        self._xpago_store_status(ok, error=error, account_name=account_name, throttle=False)

    def _xpago_note_call(self, ok, error=None):
        """Remember how a call to XPago went, for the connection panel: a call that worked at most once a minute per
        worker, a failed one always. Never stops a payment."""
        self._xpago_store_status(ok, error=error, throttle=True)

    def _xpago_store_status(self, ok, error=None, account_name=None, throttle=True):
        """Write the connection status in its own short transaction, apart from the request's: it survives when the
        request fails, and it never holds or collides with anything a cashier needs. Tests use their own cursor."""
        self.ensure_one()
        if not self.id:
            return
        error = None if ok else ((error or '')[:500] or 'Error')
        if odoo_module.current_test:
            Status = self.env['payment.xpago.connection'].sudo()
            status = Status.search([('provider_id', '=', self.id)], limit=1) or Status.create({'provider_id': self.id})
            values = {'last_ok_at': fields.Datetime.now(), 'last_error': False} if ok else {
                'last_error_at': fields.Datetime.now(), 'last_error': error}
            if account_name is not None:
                values['account_name'] = account_name
            status.write(values)
            return
        key = (self.env.cr.dbname, self.id)
        now = time.monotonic()
        with _status_lock:
            last = _status_written.get(key)
            if throttle and ok and last and last[1] and now - last[0] < const.STATUS_WRITE_SECONDS:
                return
            _status_written[key] = (now, ok)
        column = SQL.identifier('last_ok_at' if ok else 'last_error_at')
        try:
            with self.env.registry.cursor() as cr:
                cr.execute(SQL(
                    """INSERT INTO payment_xpago_connection
                              (provider_id, %(column)s, last_error, account_name, create_date, write_date)
                       VALUES (%(provider)s, now() at time zone 'utc', %(error)s, %(account)s,
                               now() at time zone 'utc', now() at time zone 'utc')
                  ON CONFLICT (provider_id) DO UPDATE
                          SET %(column)s = EXCLUDED.%(column)s,
                              last_error = EXCLUDED.last_error,
                              account_name = COALESCE(EXCLUDED.account_name, payment_xpago_connection.account_name),
                              write_date = EXCLUDED.write_date""",
                    column=column, provider=self.id, error=error, account=account_name,
                ))
        except Exception as write_error:  # noqa: BLE001 - the panel never stops a payment
            _logger.info("XPago: could not write the connection status of %s: %s", self.id, write_error)

    # === REQUEST HELPERS === #

    def _xpago_api_urls(self):
        """The addresses of the XPago API, in the order they are tried. The key says the environment, so both use
        the same addresses."""
        params = self.env['ir.config_parameter'].sudo()
        single = (params.get_param(const.API_URL_PARAM) or '').strip()
        if single:
            return [single.rstrip('/')]
        listed = params.get_param(const.API_URLS_PARAM) or ''
        urls = [url.strip().rstrip('/') for url in listed.split(',') if url.strip()]
        return urls or list(const.API_URLS)

    def _xpago_api_url(self, endpoint):
        """The URL of an endpoint on the main address of the XPago API."""
        self.ensure_one()
        return self._xpago_api_urls()[0] + endpoint

    def _xpago_request_headers(self, idempotency_key=None):
        self.ensure_one()
        headers = {
            'Authorization': f'Bearer {self.sudo().xpago_api_key or ""}',
            'Accept': 'application/json',
            'User-Agent': 'odoo-xpago',
        }
        # A POST sent again with the same key (a lost connection, a double click) never charges twice.
        if idempotency_key:
            headers['Idempotency-Key'] = idempotency_key
        return headers

    @api.depends('xpago_bank_account_ids.active')
    def _compute_xpago_deposit_warning(self):
        Rule = self.env['payment.xpago.rule'].sudo().with_context(active_test=False)
        for provider in self:
            gone = Rule.search([('active', '=', True), ('bank_account_id.provider_id', '=', provider.id),
                                ('bank_account_id.active', '=', False)]).bank_account_id if provider.id else []
            provider.xpago_deposit_warning = _(
                "The account %s was removed in XPago: the sales of its payment rules go to the XPago default account "
                "until you choose another one in the rule.", ", ".join(gone.mapped('name'))) if gone else False

    def _xpago_notify_deposit_warning(self):
        """Tell, once, the users notified of payments (or the administrator) that an account of a rule is gone."""
        self.ensure_one()
        provider = self.sudo()
        if not provider.xpago_deposit_warning:
            provider.xpago_deposit_warning_sent = False
            return
        if provider.xpago_deposit_warning_sent:
            return
        partners = provider.xpago_notify_user_ids.filtered('active').partner_id or self.env.ref('base.user_admin').partner_id
        self.env['mail.thread'].sudo().message_notify(
            partner_ids=partners.ids,
            subject=_("XPago: a deposit account was removed"),
            body=Markup('<p>%s</p><p>%s</p>') % (
                provider.xpago_deposit_warning, _("Choose another account in the XPago payment rules.")),
        )
        provider.xpago_deposit_warning_sent = True

    def _xpago_make_request(self, method, endpoint, json=None, params=None, idempotency_key=None):
        """A charge whose deposit account XPago refuses (removed, or being verified again) is taken in the XPago
        default account rather than leaving the customer unable to pay."""
        try:
            return self._xpago_call_api(method, endpoint, json=json, params=params, idempotency_key=idempotency_key)
        except ValidationError as error:
            from odoo.addons.xpago.models.payment_transaction import _xpago_error_body
            code = _xpago_error_body(error).get('code')
            named = isinstance(json, dict) and (json.get('deposit_account_id') or json.get('allocations'))
            if not (method == 'POST' and named and ROUTABLE.match(endpoint)
                    and code in ('deposit_account_unavailable', 'allocations_invalid')):
                raise
            _logger.warning("XPago: account %s refused for %s (%s); charging in the default account",
                            json.get('deposit_account_id') or [a.get('deposit_account_id') for a in json['allocations']],
                            endpoint, code)
            json = {key: value for key, value in json.items() if key not in ('deposit_account_id', 'allocations')}
            if idempotency_key:
                idempotency_key += '-default-account'
            return self._xpago_call_api(method, endpoint, json=json, params=params, idempotency_key=idempotency_key)

    def _xpago_call_api(self, method, endpoint, json=None, params=None, idempotency_key=None):
        """Call the XPago API and return the JSON answer.

        :raise ValidationError: When XPago cannot be reached or refuses the request."""
        self.ensure_one()
        # Over the list of XPago addresses (failover.py): the next one only when this one surely did not serve it.
        try:
            response, url = failover.send(
                method, self._xpago_api_urls(), endpoint, memo_key=self.env.cr.dbname, json=json, params=params,
                headers=self._xpago_request_headers(idempotency_key),
            )
        except failover.OutcomeUnknown as error:
            self._xpago_note_call(False, _("XPago did not answer in time."))
            _logger.warning("XPago: no answer in time for %s %s: %s", method, endpoint, error)
            raise ValidationError("XPago: " + _(
                "XPago did not answer in time and this operation may have gone through. Check the terminal or the "
                "list of charges before trying again."
            )) from error
        except failover.Unreachable as error:
            self._xpago_note_call(False, _("No connection with XPago."))
            _logger.warning("XPago: unable to reach %s: %s", endpoint, error)
            raise ValidationError(
                "XPago: " + _("No connection with XPago. Check the internet or try again in a moment.")
            ) from error
        if not response.ok:
            _logger.warning("XPago: %s %s answered %s:\n%s", method, url, response.status_code,
                            pprint.pformat(response.text[:2000]))
            # A refused key or XPago failing is a connection problem; a refused request (a bad amount) is not.
            broken = response.status_code in (401, 403) or response.status_code >= 500
            self._xpago_note_call(not broken, self._xpago_parse_response_error(response) if broken else None)
            known = self._xpago_known_refusal(response)
            if known:
                error = ValidationError(known)
                error.xpago_code = self._xpago_error_code(response)
                raise error
            try:
                response.raise_for_status()
            except requests.exceptions.HTTPError as http_error:
                # The HTTP error stays behind the ValidationError: its answer tells what XPago refused.
                raise ValidationError("XPago: " + _(
                    "The communication with the API failed. Details: %s", self._xpago_parse_response_error(response),
                )) from http_error
        self._xpago_note_call(True)
        if not response.content:
            return {}
        try:
            return response.json()
        except ValueError as error:
            raise ValidationError("XPago: " + _("The API answered something that is not JSON.")) from error

    def _xpago_error_code(self, response):
        try:
            error = (response.json() or {}).get('error') or {}
        except (ValueError, AttributeError):
            return None
        return error.get('code') if isinstance(error, dict) else None

    def _xpago_known_refusal(self, response):
        """The words for a refusal the cashier can act on, or None. Refunds: the processor keeps its fee and takes it
        from what the business has pending to settle; its terminal follows the same rule."""
        try:
            error = (response.json() or {}).get('error') or {}
        except (ValueError, AttributeError):
            return None
        if not isinstance(error, dict):
            return None
        code, details = error.get('code'), error.get('details') or {}
        currency = self.company_id.currency_id or self.env.company.currency_id
        if code == 'refund_fee_not_covered':
            required, missing = details.get('required'), details.get('missing')
            if isinstance(required, (int, float)) and isinstance(missing, (int, float)):
                return _(
                    "The processor does not accept this refund: it keeps its fee of %(required)s and the card sales "
                    "pending to settle do not cover it (%(missing)s missing). Nothing was charged back. It will go "
                    "through once there are more card sales today, or ask the processor for a refund allowance.",
                    required=currency.format(required), missing=currency.format(missing))
            return _(
                "The processor does not accept this refund: the card sales pending to settle do not cover its fee. "
                "Nothing was charged back. It will go through once there are more card sales today, or ask the "
                "processor for a refund allowance.")
        if code == 'refund_window_expired':
            return _("This charge can no longer be refunded: card refunds are accepted the same day only, before "
                     "10:30 PM (10:00 PM with American Express).")
        if code == 'already_refunded':
            return _("This charge was already refunded.")
        if code == 'tips_disabled':
            return _("The terminal cannot ask for a tip: the processor has not turned tips on for this business. Ask "
                     "XPago to turn them on, or set this point of sale's tip to «The cashier enters it».")
        if code == 'tip_too_high':
            return _("The tip is too high: it can be at most 30% of the sale.")
        if code == 'refund_declined':
            return _("The customer's bank did not accept the refund. Nothing was charged back.")
        return None

    def _xpago_parse_response_error(self, response):
        try:
            body = response.json()
        except ValueError:
            return response.text or response.reason
        error = body.get('error') if isinstance(body, dict) and isinstance(body.get('error'), dict) else {}
        message = error.get('message') or error.get('code') or response.text
        fields = (error.get('details') or {}).get('fields') or []
        if fields:
            message += ' ' + '; '.join(f"{f.get('field')}: {f.get('message')}" for f in fields if isinstance(f, dict))
        return message

    # === NOTIFICATIONS === #

    def _xpago_notify(self, title, lines, record=None):
        """Tell the chosen users a payment came in: an inbox message (on the order or invoice when there is one, so
        it opens it) and a pop-up. A notification never stops a payment, so failures are only logged."""
        self.ensure_one()
        users = self.sudo().xpago_notify_user_ids.filtered('active')
        if not users:
            return
        lines = [line for line in lines if line]
        body = Markup('<p><b>%s</b></p><ul>%s</ul>') % (title, Markup('').join(Markup('<li>%s</li>') % line for line in lines))
        try:
            with self.env.cr.savepoint():
                thread = record.sudo() if record and 'message_notify' in record else self.env['mail.thread'].sudo()
                thread.message_notify(partner_ids=users.partner_id.ids, subject=title, body=body)
                self.env['bus.bus']._sendmany([
                    (user.partner_id, 'simple_notification', {
                        'type': 'success', 'title': title, 'message': ' · '.join(lines), 'sticky': False,
                    }) for user in users
                ])
        except Exception:
            _logger.exception("XPago: could not notify the payment %s", title)

    def _xpago_business_name(self):
        """The name customers see for this business: never the owner's legal name unless nothing else exists."""
        self.ensure_one()
        return (self.xpago_business_name or '').strip() or self.sudo().xpago_account_name or self.company_id.name
