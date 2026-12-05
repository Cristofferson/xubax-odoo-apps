# -*- coding: utf-8 -*-
{
    "name": "Product Pricelist Rules – All Types & Search",
    "summary": "Searchable Price Rules menu with a Product field, a search "
               "button on every pricelist and an informative rules list.",
    "description": """
Product Pricelist Rules – All Types & Search
============================================
Pricelists with thousands of rules are hard to work with: the embedded
*Rules* tab of a pricelist is a plain list with no search box, and the
pricelist rules search view only lets you group by product, never type a
product name.

Key features
------------
* A new menu **Sales ▸ Products ▸ Price Rules (search)** opens the full list
  of pricelist rules with a search view that includes a **Product** field, so
  you can search (not just group) thousands of rules by product, pricelist, etc.
* Each pricelist form gets a **Search products / rules** button that opens
  that pricelist's rules in a real searchable list.
* An **informative list** shows the pricelist, how the price is computed, the
  base, the margin and the resulting price, for rules of every type (Fixed,
  Percentage and Formula).
* No data migration, no configuration.

Compatibility
-------------
* Odoo 19.0 Community and Enterprise.
""",
    "author": "XUBAX",
    "maintainer": "XUBAX",
    "website": "https://www.xubax.com",
    "support": "soporte@xubax.com",
    "category": "Sales/Sales",
    "version": "19.0.1.2.0",
    "license": "LGPL-3",
    "depends": [
        "product",
        "sale",
    ],
    "data": [
        "views/pricelist_item_views.xml",
    ],
    "images": [
        "static/description/banner.png",
        "static/description/icon.png",
    ],
    "application": False,
    "installable": True,
    "auto_install": False,
}
