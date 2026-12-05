from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestReceiptCss(TransactionCase):
    def test_full_name_rule_in_pos_bundle(self):
        """The receipt stylesheet is compiled into the POS assets and un-truncates the name."""
        bundle = self.env['ir.qweb']._get_asset_bundle('point_of_sale._assets_pos', css=True, js=False)
        css = ''.join(a.content for a in bundle.stylesheets if 'xb_pos_ticket_full_name' in (a.url or ''))
        self.assertIn('pos-receipt', css)
        self.assertIn('white-space', css)
        self.assertIn('anywhere', css)
