# -*- coding: utf-8 -*-
"""1.6.0: online payments of orders not made at the POS (website, WhatsApp agent,
backend) also get the automatic «confirmed» / «payment received» messages. They count
from now on: no message about payments made before the update."""
from odoo import SUPERUSER_ID, api, fields

KEY = "xb_sale_order_from_pos_whatsapp.online_orders_since"


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    params = env["ir.config_parameter"]
    if not params.get_param(KEY):
        params.set_param(KEY, fields.Datetime.to_string(fields.Datetime.now()))
