# -*- coding: utf-8 -*-
from odoo.tests import HttpCase, tagged


@tagged('post_install', '-at_install')
class TestTagGroupsShopPage(HttpCase):
    """The real /shop page: one filter block per group, and AND between groups."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        for xmlid in ('website_sale.products_attributes', 'website_sale.filter_products_tags'):
            view = cls.env.ref(xmlid, raise_if_not_found=False)
            if view:
                view.active = True
        Group = cls.env['product.tag.group']
        Tag = cls.env['product.tag']
        cls.style = Group.create({'name': 'XBQ Estilo', 'sequence': 1})
        cls.stones = Group.create({'name': 'XBQ Piedras', 'sequence': 2})
        cls.eternity = Tag.create({'name': 'XBQ Eternity', 'filter_group_id': cls.style.id})
        cls.solitaire = Tag.create({'name': 'XBQ Solitaire', 'filter_group_id': cls.stones.id})
        Product = cls.env['product.template']
        Product.create({'name': 'XBQ Ring Both', 'is_published': True, 'sale_ok': True,
                        'product_tag_ids': [(6, 0, (cls.eternity | cls.solitaire).ids)]})
        Product.create({'name': 'XBQ Ring Eternity', 'is_published': True, 'sale_ok': True,
                        'product_tag_ids': [(6, 0, cls.eternity.ids)]})

    def test_group_titles_on_the_shop(self):
        html = self.url_open('/shop').text
        self.assertIn('XBQ Estilo', html)
        self.assertIn('XBQ Piedras', html)
        self.assertIn('XBQ Eternity', html)

    def test_two_groups_narrow_the_shop(self):
        # Odoo 18 sends each ticked tag as its own "tags" parameter.
        html = self.url_open('/shop?tags=%s&tags=%s' % (self.eternity.id, self.solitaire.id)).text
        self.assertIn('XBQ Ring Both', html)
        self.assertNotIn('XBQ Ring Eternity', html)
