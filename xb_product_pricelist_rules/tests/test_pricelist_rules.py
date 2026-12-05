# -*- coding: utf-8 -*-
from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestPricelistRules(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.tmpl = cls.env["product.template"].create({"name": "XB Ring", "list_price": 100.0})
        cls.pricelist = cls.env["product.pricelist"].create({"name": "XB Pricelist"})
        cls.formula = cls.env["product.pricelist.item"].create({
            "pricelist_id": cls.pricelist.id,
            "applied_on": "1_product",
            "product_tmpl_id": cls.tmpl.id,
            "compute_price": "formula",
            "price_discount": 10,
        })
        cls.percent = cls.env["product.pricelist.item"].create({
            "pricelist_id": cls.pricelist.id,
            "applied_on": "1_product",
            "product_tmpl_id": cls.tmpl.id,
            "compute_price": "percentage",
            "percent_price": 5,
        })

    def test_smart_button_opens_the_informative_list(self):
        action = self.tmpl.open_pricelist_rules()
        view = self.env.ref("xb_product_pricelist_rules.product_pricelist_item_tree_view_all")
        self.assertEqual(action["views"][0], (view.id, "tree"))
        rules = self.env["product.pricelist.item"].search(action["domain"])
        self.assertEqual(rules, self.formula | self.percent)

    def test_rules_of_archived_pricelists_are_hidden(self):
        self.pricelist.action_archive()
        action = self.tmpl.open_pricelist_rules()
        self.assertFalse(self.env["product.pricelist.item"].search(action["domain"]))

    def test_views_load(self):
        Item = self.env["product.pricelist.item"]
        Item.get_view(self.env.ref("xb_product_pricelist_rules.product_pricelist_item_tree_view_all").id, "tree")
        Item.get_view(self.env.ref("xb_product_pricelist_rules.product_pricelist_item_view_search").id, "search")
        self.assertTrue(self.env.ref("xb_product_pricelist_rules.menu_product_pricelist_item_search").action)
