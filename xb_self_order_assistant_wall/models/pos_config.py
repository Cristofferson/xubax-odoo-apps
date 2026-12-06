# -*- coding: utf-8 -*-
from odoo import fields, models


class PosConfig(models.Model):
    _inherit = "pos.config"

    xb_va_auto_wall = fields.Boolean(
        "Puts the piece on the wall by itself", default=True,
        help="When the seller opens a piece the customer wants to see, it also goes to the wall "
             "(if the piece can be shown there), without waiting for the customer to ask.")
    xb_va_follow_wall = fields.Boolean(
        "The seller goes to the wall", default=True,
        help="When the seller sends a piece to the wall, it also appears small on the wall, with its "
             "subtitles, and its voice comes from the wall speakers (the kiosk stays quiet).")
    xb_va_wall_side = fields.Selection([
        ("left", "To the left of the kiosk"),
        ("right", "To the right of the kiosk"),
        ("front", "In front of the kiosk (behind the customer)"),
        ("behind", "Behind the kiosk"),
    ], string="Where the wall is", default="right", required=True,
        help="As the customer standing in front of the kiosk sees it: the seller walks off the kiosk "
             "screen that way, comes into the wall from that side and tells the customer where to look.")

    def _xb_va_settings(self):
        settings = super()._xb_va_settings()
        if settings:
            settings["wall_side"] = self.xb_va_wall_side or "right"
        return settings
