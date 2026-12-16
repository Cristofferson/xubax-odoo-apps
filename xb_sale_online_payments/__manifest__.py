# -*- coding: utf-8 -*-
{
    "name": "Sales – Online Payments Button & Payment Receipt",
    "summary": "A «Payments» smart button on the sales order with what the customer paid "
               "online, and Odoo's payment receipt e-mailed to the customer. No invoice, no e-invoicing.",
    "description": """
Sales – Online Payments Button & Payment Receipt
================================================

When a customer pays a sales order online (in full or a down payment), Odoo
records the payment, but the sales order has no button that shows it: it only
appears as a message in the chatter. And the customer gets no proof of payment
unless automatic invoicing is enabled, which also creates (and, with
e-invoicing such as the Mexican CFDI, stamps) an invoice by itself.

Key points
----------
* **Payments smart button** on the sales order, like Delivery or Invoices, with
  the amount paid online. Shown only when the order has online payments.
* One click opens the payment, or the list when there are several.
* When an online payment is confirmed, the customer receives Odoo's standard
  **payment receipt** by e-mail, with its PDF. Only once: the payment is marked
  as sent and a note is logged on the order.
* If the customer has no e-mail, a note on the order says so.
* **Never creates invoices** nor enables automatic invoicing.

Compatibility
-------------
* Odoo 18.0 Community and Enterprise.
* Sales (``sale``) and online payments (``account_payment``).
""",
    "author": "XUBAX",
    "maintainer": "XUBAX",
    "website": "https://www.xubax.com",
    "support": "soporte@xubax.com",
    "category": "Sales",
    "version": "18.0.1.0.0",
    "license": "LGPL-3",
    "depends": ["sale", "account_payment"],
    "data": [
        "views/sale_order_views.xml",
    ],
    "images": [
        "static/description/banner.png",
        "static/description/icon.png",
    ],
    "application": False,
    "installable": True,
    "auto_install": False,
}
