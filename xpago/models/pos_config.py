from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

from odoo.addons.xpago.models.payment_xpago_rule import parse_terms


class PosConfig(models.Model):
    _inherit = 'pos.config'

    xpago_show_account = fields.Boolean(
        string="Show the deposit account to the cashier", default=True,
        help="Before charging on an XPago terminal, the cashier sees which account the money goes to (and in how "
             "many parts, when the sale is split).",
    )
    xpago_split = fields.Boolean(
        string="Split the charge by account and months",
        help="When the products of a sale go to different accounts or allow different months without interest "
             "(XPago payment rules), the charge is split: one charge per account, each with its months.",
    )

    # The cashier picks the months on the register: the terminal gets one plan and asks the customer nothing.
    xpago_cashier_terms = fields.Boolean(
        string="The cashier chooses the months",
        help="On every card charge the register asks the cashier: single payment or months without interest, only "
             "among those the XPago payment rules allow for the sale. The terminal gets that one plan and shows the "
             "customer no months to choose.",
    )
    xpago_terms_offered = fields.Char(
        string="Months of your XPago account", default="3, 6, 9, 12",
        help="The months the cashier may offer when no XPago payment rule decides the months of the sale. They must "
             "be months your XPago account has.",
    )

    # The customer display (second screen, or the customer's side of the register) shows the months without
    # interest the sale may be paid in, while the cashier builds it.
    xpago_display_terms = fields.Boolean(
        string="Show months without interest on the customer display",
        help="While the cashier builds the sale, the customer display shows the months without interest it can be "
             "paid in and how much each month would be: the same months the XPago payment rules allow at the "
             "terminal.",
    )

    def xpago_display_terms_for(self, data):
        """The months without interest (> 1) this sale may be paid in, for the customer display: those of the XPago
        payment rules, or the months of the account when no rule decides, always within what the account allows for
        the amount. With several parts (accounts or months), only the months every part allows. ``data``:
        ``lines`` (``product_id``, ``qty``, ``amount``) and ``total``."""
        self.ensure_one()
        if not self.xpago_display_terms:
            return []
        method = self.payment_method_ids.filtered(lambda m: m.use_payment_terminal == 'xpago')[:1]
        session = self.current_session_id
        total = data.get('total') or 0.0
        if not method or not session or total <= 0:
            return []
        plan = method.xpago_plan({'session_id': session.id, 'lines': data.get('lines') or [], 'total': total,
                                  'amount': total})
        try:
            offered = parse_terms(self.xpago_terms_offered or '')
        except ValueError:
            offered = []
        provider = method.sudo().xpago_provider_id
        common = None
        for part in plan.get('parts') or []:
            terms = part.get('terms') or provider._xpago_terms_within(part.get('amount') or total, offered) or offered
            months = {t for t in terms if t > 1}
            common = months if common is None else common & months
        return sorted(common or [])

    @api.constrains('xpago_terms_offered')
    def _check_xpago_terms_offered(self):
        for config in self:
            try:
                parse_terms(config.xpago_terms_offered or '')
            except ValueError:
                raise ValidationError(_(
                    "Write the months as whole numbers separated by commas, for example \"3, 6, 12\"."
                )) from None

    # Odoo open on the terminal itself, printing on the terminal's printer (the processor's POS app answers as an Epson
    # ePOS printer on 127.0.0.1:8008). The terminal then prints its certified card voucher right under Odoo's receipt.
    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('xpago_tip_mode') in ('terminal', 'cashier'):
                vals['iface_tipproduct'] = True
        return super().create(vals_list)

    def write(self, vals):
        # A tip needs Odoo's tip product: turned on with the tip mode, so the tip lands on its own line.
        if vals.get('xpago_tip_mode') in ('terminal', 'cashier'):
            vals = {**vals, 'iface_tipproduct': True}
        return super().write(vals)

    xpago_print_on_terminal = fields.Boolean(
        string="Odoo prints on the XPago terminal",
        help="This point of sale runs on the XPago terminal and prints Odoo's receipt on the terminal's printer "
             "(Epson printer at 127.0.0.1:8008). The terminal prints the card voucher right under the receipt, on "
             "the same paper, instead of on its own; Odoo then leaves the voucher out of its receipt.",
    )

    xpago_receipt_to_terminal = fields.Boolean(
        string="Print Odoo's receipt on the XPago terminal",
        help="For a register on a computer or a tablet: Odoo sends its receipt to the XPago terminal that charged "
             "the card, and the terminal prints it with the card voucher right under it, on one paper. Turn on "
             "«Automatic Receipt Printing» so the receipt is sent right after the payment: the terminal waits 60 "
             "seconds for it, then prints the voucher alone.",
    )

    xpago_return_to_odoo = fields.Boolean(
        string="Return to Odoo after the card charge",
        help="This point of sale runs in the Odoo app of the XPago terminal: when the card charge ends, the terminal "
             "goes back to Odoo by itself (or shows a «Back» button, depending on the terminal's own setting). Leave "
             "it off on registers that run on a computer or in a browser. Needs version 1.0.71 or later of the "
             "terminal's payment app.",
    )

    xpago_tip_mode = fields.Selection(
        [('none', "No tip"), ('terminal', "The terminal asks the customer"), ('cashier', "The cashier enters it")],
        string="XPago tip", default='none', required=True,
        help="No tip: nothing changes. The terminal asks: on every card charge the terminal shows the customer its "
             "tip screen (10, 15, 20%, another amount or none), unless the cashier already added a tip in Odoo; the "
             "processor must have tips turned on for the business. The cashier enters it: with Odoo's «Tip» button "
             "on the payment screen; the terminal charges sale and tip together without asking. In both cases the "
             "tip is a line of the order, so the closing matches what the terminal charged.",
    )

    # The card voucher printed in the sale's own receipt (terminals that print with the point of sale, as the
    # N950 or the N750P, so the customer gets one ticket instead of two).
    xpago_voucher_on_receipt = fields.Boolean(
        string="Print the card voucher in the receipt", default=True,
        help="When the sale is paid with a card on an XPago terminal, the receipt (printed, emailed or sent by "
             "WhatsApp) carries the card details and the voucher legend.",
    )
    xpago_voucher_merchant = fields.Char(
        string="Merchant number",
        help="The affiliation number of the business, printed in the voucher. Optional.",
    )
    # The legends are Mexican law (the card network rules of a Mexican acquirer), so their default is Spanish.
    xpago_voucher_credit_text = fields.Text(
        string="Credit card legend",
        default=(
            'Por este pagaré me obligo incondicionalmente a pagar a la orden del banco emisor el importe de este '
            'título. Este pagaré procede del contrato de apertura de crédito que el banco emisor y el '
            'tarjetahabiente tienen celebrado. Pagaré negociable únicamente con instituciones de crédito.'),
    )
    xpago_voucher_debit_text = fields.Text(
        string="Debit card legend",
        default='Autorizo que se cargue a mi cuenta el importe de esta operación.',
    )
    xpago_voucher_signature = fields.Boolean(
        string="Signature line", default=True,
        help="Prints a line for the customer's signature under the legend.",
    )
