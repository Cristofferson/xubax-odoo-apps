import os

from odoo.tests import TransactionCase, tagged
from odoo.tools.misc import file_open


@tagged("post_install", "-at_install")
class TestLoyaltyBridgeAssets(TransactionCase):
    def test_receipt_patch_is_in_the_pos_bundle(self):
        files = [
            f[0] if isinstance(f, (list, tuple)) else f
            for f in self.env["ir.asset"]._get_asset_paths("point_of_sale._assets_pos", {})
        ]
        mine = [f for f in files if "xb_sale_order_from_pos_loyalty" in str(f)]
        self.assertTrue(any(str(f).endswith("order_receipt.xml") for f in mine))

    def test_pos_loyalty_still_has_the_won_line(self):
        # The extension targets pos_loyalty's "Won" line; if Odoo renames it the
        # ticket would silently go back to printing points as already won.
        for f in self.env["ir.asset"]._get_asset_paths("point_of_sale._assets_pos", {}):
            path = str(f[0] if isinstance(f, (list, tuple)) else f)
            if "pos_loyalty" in path and "order_receipt" in path and path.endswith(".xml"):
                with file_open(path if os.path.exists(path) else path.lstrip("/")) as fh:
                    if "_loyaltyStat.points.won" in fh.read():
                        return
        self.fail("pos_loyalty receipt no longer exposes _loyaltyStat.points.won")
