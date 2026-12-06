# -*- coding: utf-8 -*-
import json

from odoo.tests import HttpCase, tagged


@tagged('post_install', '-at_install')
class TestShowroomWall(HttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.screen = cls.env['xb.showroom.screen'].create({'name': 'Test wall'})
        cls.p1 = cls.env['product.product'].create({'name': 'Wall test ring A', 'list_price': 100.0, 'xb_showroom_enabled': True,
                                                     'is_published': True})
        cls.p2 = cls.env['product.product'].create({'name': 'Wall test ring B', 'list_price': 200.0, 'xb_showroom_enabled': True,
                                                     'is_published': True})

    def _state(self):
        res = self.url_open('/showroom/wall/%s/state' % self.screen.access_token)
        self.assertEqual(res.status_code, 200)
        return json.loads(res.text)

    def test_wall_page_and_unknown_token(self):
        self.assertTrue(self.screen.access_token)
        self.assertEqual(self.url_open('/showroom/wall/%s' % self.screen.access_token).status_code, 200)
        self.assertEqual(self.url_open('/showroom/wall/not-a-token/state').status_code, 404)

    def test_push_single_then_compare(self):
        self.screen._push(self.p1)
        self.assertTrue(self.screen._is_live())
        self.assertEqual(self.screen.slot_ids.product_id, self.p1)
        self.assertIn('Wall test ring A', json.dumps(self._state(), ensure_ascii=False))
        self.screen._push(self.p1 + self.p2, mode='compare')
        self.assertEqual(self.screen.mode, 'compare')
        self.assertEqual(set(self.screen.slot_ids.product_id.ids), {self.p1.id, self.p2.id})
        self.screen.action_clear()
        self.assertFalse(self.screen.slot_ids)
        self.assertFalse(self.screen._is_live())

    def test_reset_token(self):
        old = self.screen.access_token
        self.screen.action_reset_token()
        self.assertNotEqual(old, self.screen.access_token)
        self.assertEqual(self.url_open('/showroom/wall/%s/state' % old).status_code, 404)

    def test_sales_person_pushes_from_the_shop(self):
        self.authenticate('admin', 'admin')
        screens = self.make_jsonrpc_request('/showroom/screens', {})
        self.assertIn(self.screen.id, [s['id'] for s in screens.get('screens', [])], screens)
        res = self.make_jsonrpc_request('/showroom/push', {
            'template_id': self.p1.product_tmpl_id.id, 'screen_id': self.screen.id, 'mode': 'single'})
        self.assertFalse(res.get('error'), res)
        self.assertEqual(self.screen.slot_ids.product_id, self.p1)
        res = self.make_jsonrpc_request('/showroom/push', {
            'template_id': self.p2.product_tmpl_id.id, 'screen_id': self.screen.id, 'mode': 'compare'})
        self.assertFalse(res.get('error'), res)
        self.assertEqual(len(self.screen.slot_ids), 2)
        self.make_jsonrpc_request('/showroom/clear', {'screen_id': self.screen.id})
        self.assertFalse(self.screen.slot_ids)
