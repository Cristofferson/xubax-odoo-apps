{
    "name": "Sin cambio en pagos con tarjeta – No Change on Card Payments (Point of Sale)",
    "summary": "Punto de venta: no deja cobrar con tarjeta o transferencia más del total, para que la caja no "
               "dé cambio en efectivo por un error de captura. Solo el efectivo da cambio. "
               "POS: block card / transfer overpayment, change only in cash.",
    "description": """
No Change on Card Payments
==========================

In the standard Point of Sale, if the cashier types a card or transfer amount higher than the order total
(or captures the same card payment twice), the difference becomes cash change: the closing report then
expects less cash in the drawer and more money in the bank than what really happened.

This module stops that at the payment screen:

* Card, transfer and any other non-cash payments cannot add up to more than the order total.
  The cashier sees a clear message with the amounts and corrects them before validating.
* Cash keeps working as always: the customer pays with a bigger bill and gets change.
* Mixed payments work: card for part of the total and cash for the rest, with change from the cash.
* Refunds follow the same rule.
* One switch per Point of Sale (Settings > Payment) and an optional "Can give change" option per payment method
  for special cases such as vouchers.
""",
    "author": "XUBAX",
    "maintainer": "XUBAX",
    "website": "https://www.xubax.com",
    "support": "soporte@xubax.com",
    "category": "Point of Sale",
    "version": "18.0.1.0.0",
    "license": "OPL-1",
    "price": 8.00,
    "currency": "USD",
    "depends": ["point_of_sale"],
    "data": [
        "views/res_config_settings_views.xml",
        "views/pos_payment_method_views.xml",
    ],
    "assets": {
        "point_of_sale._assets_pos": [
            "xb_pos_no_card_change/static/src/js/rule.js",
            "xb_pos_no_card_change/static/src/js/no_card_change.js",
        ],
        "web.assets_tests": [
            "xb_pos_no_card_change/static/tests/tours/no_card_change_tour.js",
        ],
    },
    "images": [
        "static/description/banner.png",
        "static/description/icon.png",
    ],
    "application": False,
    "installable": True,
    "auto_install": False,
}
