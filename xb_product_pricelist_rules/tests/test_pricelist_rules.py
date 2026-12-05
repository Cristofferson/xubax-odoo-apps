from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestPricelistRules(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.pricelist = cls.env['product.pricelist'].create({'name': 'XB rules'})
        cls.other = cls.env['product.pricelist'].create({'name': 'XB other'})
        cls.tmpl = cls.env['product.template'].create({'name': 'Anillo flor halo', 'list_price': 100})
        Item = cls.env['product.pricelist.item']
        kinds = dict(Item._fields['compute_price'].selection)
        second = 'percentage' if 'percentage' in kinds else 'discount'
        cls.formula = Item.create({'pricelist_id': cls.pricelist.id, 'applied_on': '1_product',
                                   'product_tmpl_id': cls.tmpl.id, 'compute_price': 'fixed', 'fixed_price': 80})
        cls.percent = Item.create({'pricelist_id': cls.other.id, 'applied_on': '1_product',
                                   'product_tmpl_id': cls.tmpl.id, 'compute_price': second,
                                   'percent_price' if second == 'percentage' else 'price_discount': 10})

    def test_views_load(self):
        for xid in ('product_pricelist_item_tree_view_all', 'product_pricelist_item_view_search_all',
                    'product_pricelist_view_search_button'):
            view = self.env.ref('xb_product_pricelist_rules.' + xid)
            self.env[view.model].get_view(view.id if view.mode == 'primary' else None,
                                          view.type)
        Users = self.env['res.users']
        fname = 'group_ids' if 'group_ids' in Users._fields else 'groups_id'
        user = Users.create({'name': 'XB pricelist', 'login': 'xb_pricelist_rules',
                             fname: [(6, 0, [self.env.ref('base.group_user').id,
                                             self.env.ref('product.group_product_pricelist').id])]})
        self.assertIn('Search products / rules', self.env.ref('xb_product_pricelist_rules.product_pricelist_view_search_button').arch)
        form = self.env['product.pricelist'].with_user(user).get_view(view_type='form')['arch']
        self.assertIn('fa-search', form)

    def test_search_rules_by_product_name(self):
        search = self.env.ref('xb_product_pricelist_rules.product_pricelist_item_view_search_all')
        arch = self.env['product.pricelist.item'].get_view(search.id, 'search')['arch']
        self.assertIn('product_tmpl_id', arch)
        dom = ['|', ('product_tmpl_id.name', 'ilike', 'flor halo'), ('product_id.name', 'ilike', 'flor halo')]
        found = self.env['product.pricelist.item'].search(dom)
        self.assertEqual(found, self.formula | self.percent)

    def test_action_from_pricelist_is_scoped(self):
        action = self.env.ref('xb_product_pricelist_rules.product_pricelist_item_action_from_pricelist')
        self.assertIn("active_id", action.domain)
        dom = [('pricelist_id', '=', self.pricelist.id)]
        self.assertEqual(self.env['product.pricelist.item'].search(dom), self.formula)

    def test_menu(self):
        menu = self.env.ref('xb_product_pricelist_rules.menu_product_pricelist_item_search')
        self.assertEqual(menu.action, self.env.ref('xb_product_pricelist_rules.product_pricelist_item_action_all'))

    def test_smart_button_counts_every_rule_type(self):
        """Odoo 18 only counts fixed-price rules; the module counts all of them."""
        self.tmpl.invalidate_recordset(['pricelist_item_count'])
        self.assertEqual(self.tmpl.pricelist_item_count, 2)
        action = self.tmpl.open_pricelist_rules()
        self.assertEqual(self.env['product.pricelist.item'].search(action['domain']), self.formula | self.percent)
