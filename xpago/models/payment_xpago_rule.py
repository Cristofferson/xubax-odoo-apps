from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

from odoo.addons.xpago import const


def parse_terms(text):
    """Months written as "3, 6, 12" -> [3, 6, 12]. Raises ValueError on anything else."""
    terms = set()
    for part in (text or '').replace(';', ',').split(','):
        part = part.strip()
        if not part:
            continue
        if not part.isdigit() or not 2 <= int(part) <= const.MAX_TERMS:
            raise ValueError(part)
        terms.add(int(part))
    return sorted(terms)


class PaymentXpagoRule(models.Model):
    """Which months without interest a sale may be paid in, and which account its money is deposited in, by what is
    sold: the amount of the sale, the price of each product (after its pricelist), the product or variant, its
    category and its tags. Like the promotions of Odoo: the rules are tried in order and the first that fits a
    product decides for it.

    The point of sale app adds where the rule applies at the register and the kiosk."""

    _name = 'payment.xpago.rule'
    _description = "XPago payment rule"
    _order = 'sequence, id'

    name = fields.Char(required=True, translate=True)
    sequence = fields.Integer(default=10, help="Order of the rules: the first one that fits a product decides.")
    active = fields.Boolean(default=True)
    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company, index=True)
    currency_id = fields.Many2one(related='company_id.currency_id')

    # Where and when
    use_online = fields.Boolean(string="Online", default=True,
                                help="Online store, payment links of orders and invoices.")
    paid_with = fields.Selection([
        ('any', "Card or transfer"),
        ('card', "Card"),
        ('transfer', "Transfer"),
    ], string="Paid with", default='any', required=True,
        help="Card: the card payments of the register, the kiosk and online. Transfer: the transfers (CLABE) of the "
             "register and the kiosk. Online the XPago page takes card and transfer into one account: it counts as "
             "card.")
    date_from = fields.Date(string="From")
    date_to = fields.Date(string="Until")

    # The sale
    amount_min = fields.Monetary(string="Sale from", help="Total of the sale, taxes included. Empty: any.")
    amount_max = fields.Monetary(string="Sale up to")

    # The products
    product_tmpl_ids = fields.Many2many('product.template', string="Products")
    product_ids = fields.Many2many('product.product', string="Variants",
                                   help="Only these variants (for example, the ring in white gold).")
    categ_ids = fields.Many2many('product.category', string="Categories", help="Their subcategories too.")
    tag_ids = fields.Many2many('product.tag', string="Tags", help="Products with any of these tags.")
    price_min = fields.Monetary(string="Product price from",
                                help="Unit price in the sale, after its pricelist and discount, taxes included.")
    price_max = fields.Monetary(string="Product price up to")
    product_count = fields.Integer(compute='_compute_product_count', string="Products that fit")

    invoice_mode = fields.Selection([
        ('any', "Any sale"),
        ('invoiced', "With stamped invoice"),
        ('public', "Without invoice (general public)"),
    ], string="Invoice", default='any', required=True,
        help="With stamped invoice: online, an invoice already stamped is being paid or the customer asked for one in "
             "the order; at the register and kiosk, the sale is marked «Invoice». Without invoice: everything else.")

    # What it decides
    msi_mode = fields.Selection([
        ('keep', "Does not change the months"),
        ('none', "Single payment only"),
        ('terms', "These months"),
    ], string="Months without interest", default='keep', required=True)
    terms = fields.Char(string="Months offered", help="For example \"3, 6, 12\".")
    bank_account_id = fields.Many2one(
        'payment.xpago.bank.account', string="Deposit account",
        domain="[('provider_id.company_id', 'parent_of', company_id)]",
        help="Where the money of the sales this rule fits is deposited. Empty: does not change the account. A sale no "
             "rule gives an account to goes to your XPago default account.")
    deposit_mode = fields.Selection([
        ('full', "The whole price"),
        ('percent', "A percentage of the price"),
        ('fixed', "A fixed amount per piece"),
        ('cost', "The cost of the product"),
    ], string="Amount deposited", default='full', required=True,
        help="How much of each product this rule fits goes to its account. The rest of the product goes on to the "
             "next rule with an account that fits it, and in the end to your XPago default account. Anything but "
             "the whole price needs the charge split between accounts (XPago › Deposit accounts) or a register that "
             "splits the charge.")
    deposit_percent = fields.Float(string="Percentage", digits=(5, 2), help="Of the price of the product in the sale, "
                                   "after its pricelist and discount, taxes included.")
    deposit_fixed = fields.Monetary(string="Amount per piece", help="Taxes included. Never more than the price.")
    deposit_cost_taxes = fields.Boolean(string="Plus taxes", help="Add the taxes of the product to its cost.")

    @api.constrains('terms', 'msi_mode')
    def _check_terms(self):
        for rule in self.filtered(lambda r: r.msi_mode == 'terms'):
            try:
                if not parse_terms(rule.terms):
                    raise ValueError
            except ValueError:
                raise ValidationError(_(
                    "Write the months as whole numbers from 2 to %(max)s separated by commas, for example \"3, 6, 12\".",
                    max=const.MAX_TERMS)) from None

    @api.constrains('msi_mode', 'paid_with')
    def _check_transfer_months(self):
        for rule in self:
            if rule.paid_with == 'transfer' and rule.msi_mode != 'keep':
                raise ValidationError(_(
                    "A transfer has no months without interest: the rule \"%s\" can only choose its deposit account.",
                    rule.name))

    @api.onchange('paid_with')
    def _onchange_paid_with(self):
        if self.paid_with == 'transfer':
            self.msi_mode = 'keep'

    @api.constrains('msi_mode', 'bank_account_id')
    def _check_effect(self):
        for rule in self:
            if rule.msi_mode == 'keep' and not rule.bank_account_id:
                raise ValidationError(_("The rule \"%s\" changes nothing: choose its months or its deposit account.", rule.name))

    @api.constrains('deposit_mode', 'deposit_percent', 'deposit_fixed', 'bank_account_id')
    def _check_deposit(self):
        for rule in self.filtered(lambda r: r.deposit_mode != 'full'):
            if not rule.bank_account_id:
                raise ValidationError(_("The rule \"%s\" deposits part of the price: choose its deposit account.", rule.name))
            if rule.deposit_mode == 'percent' and not 0 < rule.deposit_percent <= 100:
                raise ValidationError(_("The percentage of the rule \"%s\" must be more than 0 and up to 100.", rule.name))
            if rule.deposit_mode == 'fixed' and rule.currency_id.compare_amounts(rule.deposit_fixed, 0) <= 0:
                raise ValidationError(_("The amount per piece of the rule \"%s\" must be more than 0.", rule.name))

    def _xpago_deposit_share(self, line):
        """What this rule deposits in its account of a plan line, before what earlier rules took: None is the
        whole price (the line stops here)."""
        self.ensure_one()
        amount = line.get('amount') or 0.0
        if self.deposit_mode == 'full' or amount <= 0:
            return None
        if self.deposit_mode == 'percent':
            return amount * self.deposit_percent / 100.0
        qty = line.get('qty') or (amount / line['unit_price'] if line.get('unit_price') else 1.0)
        if self.deposit_mode == 'fixed':
            return self.deposit_fixed * qty
        product = (line.get('product') or self.env['product.product']).with_company(self.company_id)
        cost = product.standard_price
        if self.deposit_cost_taxes and cost:
            taxes = product.taxes_id.filtered(lambda t: t.company_id in self.company_id.parent_ids)
            if taxes:
                cost = taxes.compute_all(cost, self.currency_id, 1.0, product=product)['total_included']
        return cost * qty

    @api.depends('product_tmpl_ids', 'product_ids', 'categ_ids', 'tag_ids')
    def _compute_product_count(self):
        Product = self.env['product.product']
        for rule in self:
            rule.product_count = Product.search_count(rule._product_domain()) if rule._has_product_filter() else 0

    def _has_product_filter(self):
        return bool(self.product_tmpl_ids or self.product_ids or self.categ_ids or self.tag_ids)

    def _product_domain(self):
        """The products this rule names, as a domain (the price is checked on each sale)."""
        domain = []
        if self.product_tmpl_ids:
            domain.append(('product_tmpl_id', 'in', self.product_tmpl_ids.ids))
        if self.product_ids:
            domain.append(('id', 'in', self.product_ids.ids))
        if self.categ_ids:
            domain.append(('categ_id', 'child_of', self.categ_ids.ids))
        if self.tag_ids:
            domain += ['|', ('product_tag_ids', 'in', self.tag_ids.ids), ('additional_product_tag_ids', 'in', self.tag_ids.ids)]
        return domain

    def _terms(self):
        """None: does not change the months; [1]: single payment only; else the months offered."""
        if self.msi_mode == 'none':
            return [1]
        if self.msi_mode == 'terms':
            return [1, *parse_terms(self.terms)]  # paying at once is always possible
        return None

    # === THE PLAN OF A SALE === #

    @api.model
    def _xpago_plan(self, company, channel, lines, total, config=None, date=None, split=False, invoiced=False,
                    allocate=False, paid_with='card'):
        """How a sale is charged: one part, or one per account and months when ``split`` (one per months only
        when ``allocate``: the accounts share one charge).

        ``channel``: 'online', or 'pos' / 'kiosk' with the point of sale app. ``lines``: dicts with ``product``
        (product.product), ``qty`` (optional), ``unit_price`` and ``amount`` (taxes included). ``invoiced``: the sale carries a stamped
        invoice (for the rules that look at it). ``paid_with``: 'card' or 'transfer' (the rules of the other one
        are left out; online is always 'card': the XPago page takes both into one account). Returns a list of dicts: ``amount``,
        ``account`` (payment.xpago.bank.account, may be empty), ``terms`` (None = the rules do not limit the months,
        [1] = single payment), ``rules`` (the rules applied) and ``by_account`` ((account, amount) pairs: what each
        account gets of the part, by its products; an empty account is the default one).
        """
        date = date or fields.Date.context_today(self)
        Account = self.env['payment.xpago.bank.account']
        # Only what is sold decides: a free line (shipping at $0, a gift) would otherwise fit every "price up to" rule
        # and take the months of the whole sale away. Its amount still counts in the total.
        lines = [line for line in lines if not self._xpago_skip_line(line, config)]
        rules = self.sudo().search([('company_id', 'parent_of', company.id)]).filtered(
            lambda r: r._xpago_fits_sale(channel, config, total, date, invoiced, paid_with))
        candidates = {}
        if rules and lines:
            ids = [line['product'].id for line in lines if line.get('product')]
            for rule in rules.filtered(lambda r: r._has_product_filter()):
                candidates[rule.id] = set(self.env['product.product'].sudo().with_context(active_test=False).search(
                    [('id', 'in', ids)] + rule._product_domain()).ids)
        currency = company.currency_id
        decided = []
        for line in lines:
            fitting = rules.filtered(lambda r: r._xpago_fits_line(line, candidates))
            terms_rule = fitting.filtered(lambda r: r.msi_mode != 'keep')[:1]
            terms = terms_rule._terms() if terms_rule else None
            # The account rules that fit take their part of the product in order; a rule of the whole price takes
            # what is left and ends it, and what no rule took goes to the default account.
            remaining = line['amount']
            for account_rule in fitting.filtered('bank_account_id'):
                share = account_rule._xpago_deposit_share(line)
                share = remaining if share is None else min(currency.round(share), remaining)
                if share > 0 or line['amount'] <= 0:
                    decided.append({'line': line, 'amount': share, 'account': account_rule.bank_account_id,
                                    'account_rule': account_rule, 'terms': terms, 'terms_rule': terms_rule})
                    remaining -= share
                if account_rule.deposit_mode == 'full' or line['amount'] <= 0 or currency.compare_amounts(remaining, 0) <= 0:
                    remaining = 0.0
                    break
            if currency.compare_amounts(remaining, 0) > 0 or not any(item['line'] is line for item in decided):
                decided.append({'line': line, 'amount': remaining, 'account': Account, 'account_rule': self.browse(),
                                'terms': terms, 'terms_rule': terms_rule})
        if not decided:
            # Nothing sold to look at (a payment link, an amount typed at the register): the rules that do not ask
            # for products still decide, by the amount, the invoice and where it is paid.
            fitting = rules.filtered(lambda r: not r._has_product_filter() and not r.price_min and not r.price_max)
            # Part of a price needs products to measure: only a rule of the whole price chooses the account here.
            account_rule = fitting.filtered(lambda r: r.bank_account_id and r.deposit_mode == 'full')[:1]
            terms_rule = fitting.filtered(lambda r: r.msi_mode != 'keep')[:1]
            return [{'amount': total, 'account': account_rule.bank_account_id,
                     'terms': terms_rule._terms() if terms_rule else None, 'rules': account_rule | terms_rule,
                     'by_account': [(account_rule.bank_account_id, total)]}]

        def merge(items, amount):
            terms = None
            for item in items:
                if item['terms'] is not None:
                    terms = item['terms'] if terms is None else [t for t in terms if t in item['terms']]
            if terms is not None and not terms:
                terms = [1]
            # A rule that takes only part of a price never takes a whole charge: it needs the charge split.
            with_account = [item for item in items if item['account'] and item['account_rule'].deposit_mode == 'full']
            account = min(with_account, key=lambda i: (i['account_rule'].sequence, i['account_rule'].id))['account'] \
                if with_account else Account
            accounts = {item['account'] for item in items}
            if not account and len(accounts) == 1:
                account = accounts.pop()  # all of it is that account's, as a charge of its own when split
            used = self.browse()
            shares = {}
            for item in items:
                used |= item['account_rule'] | item['terms_rule']
                shares.setdefault(item['account'], 0.0)
                shares[item['account']] += item['amount']
            return {'amount': amount, 'account': account, 'terms': terms, 'rules': used,
                    'by_account': list(shares.items())}

        if not split:
            return [merge(decided, total)]
        groups = {}
        for item in decided:
            terms_key = tuple(item['terms']) if item['terms'] is not None else None
            key = terms_key if allocate else (item['account'].id, terms_key)
            groups.setdefault(key, []).append(item)
        if len(groups) == 1:
            return [merge(decided, total)]
        parts = [merge(items, sum(i['amount'] for i in items)) for items in groups.values()]
        # Discounts on the whole order, tips or rounding go with the largest part.
        rest = currency.round(total - sum(p['amount'] for p in parts))
        max(parts, key=lambda p: p['amount'])['amount'] += rest
        parts = [p for p in parts if currency.compare_amounts(p['amount'], 0) > 0]
        for part in parts:
            part['amount'] = currency.round(part['amount'])
        return parts

    @api.model
    def _xpago_skip_line(self, line, config):
        """Lines that are not products sold and must not decide the months or the account. The point of sale app
        adds its tips. The charge for paying in months is what a plan added, not something sold."""
        surcharge = self.env.ref('xpago.product_installment_surcharge', raise_if_not_found=False)
        return not line.get('product') or self.env.company.currency_id.is_zero(line.get('amount') or 0.0) \
            or bool(surcharge and line.get('product') == surcharge)

    def _xpago_fits_channel(self, channel, config):
        """Whether the rule applies where the sale is made. The point of sale app adds the register and kiosk."""
        self.ensure_one()
        return channel == 'online' and self.use_online

    def _xpago_fits_sale(self, channel, config, total, date, invoiced=False, paid_with='card'):
        self.ensure_one()
        if not self._xpago_fits_channel(channel, config):
            return False
        if self.paid_with != 'any' and self.paid_with != paid_with:
            return False
        if (self.invoice_mode == 'invoiced' and not invoiced) or (self.invoice_mode == 'public' and invoiced):
            return False
        if (self.date_from and date < self.date_from) or (self.date_to and date > self.date_to):
            return False
        currency = self.currency_id
        if self.amount_min and currency.compare_amounts(total, self.amount_min) < 0:
            return False
        if self.amount_max and currency.compare_amounts(total, self.amount_max) > 0:
            return False
        return True

    def _xpago_fits_line(self, line, candidates):
        self.ensure_one()
        product = line.get('product')
        if self._has_product_filter() and (not product or product.id not in candidates.get(self.id, ())):
            return False
        currency = self.currency_id
        price = line.get('unit_price') or 0.0
        if self.price_min and currency.compare_amounts(price, self.price_min) < 0:
            return False
        if self.price_max and currency.compare_amounts(price, self.price_max) > 0:
            return False
        return True

    @api.model
    def _xpago_lines_from_records(self, records):
        """Plan lines from sale order lines, invoice lines or point of sale order lines."""
        lines = []
        for record in records:
            if record._name == 'sale.order.line':
                # Shipping is not a product sold: it is charged with the rest of the sale.
                if record.display_type or ('is_delivery' in record._fields and record.is_delivery):
                    continue
                qty, amount = record.product_uom_qty, record.price_total
            elif record._name == 'account.move.line':
                if record.display_type != 'product':
                    continue
                qty, amount = record.quantity, record.price_total
            elif record._name == 'pos.order.line':
                qty, amount = record.qty, record.price_subtotal_incl
            else:
                continue
            if not qty:
                continue
            lines.append({'product': record.product_id, 'qty': qty, 'unit_price': amount / qty, 'amount': amount})
        return lines

    def action_open_products(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _("Products of %s", self.name),
            'res_model': 'product.product',
            'view_mode': 'tree,form',
            'domain': self._product_domain(),
        }
