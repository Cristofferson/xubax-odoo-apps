# -*- coding: utf-8 -*-
from odoo.tests import tagged

from odoo.addons.pos_self_order.tests.self_order_common_test import SelfOrderCommonTest


@tagged('post_install', '-at_install')
class TestShowroomKiosk(SelfOrderCommonTest):

    def setUp(self):
        super().setUp()
        self.screen = self.env['xb.showroom.screen'].create({'name': 'Kiosk wall'})
        self.pos_config.write({'self_ordering_mode': 'kiosk', 'xb_showroom_screen_id': self.screen.id})
        self.pos_config.with_user(self.pos_user).action_open_wizard()  # Odoo 20: the kiosk opens its own session
        self.tmpl_a = self.env['product.template'].create({
            'name': 'Kiosk wall ring A', 'list_price': 150.0, 'available_in_pos': True,
            'self_order_available': True, 'xb_showroom_enabled': True, 'is_published': True})
        self.tmpl_b = self.tmpl_a.copy({'name': 'Kiosk wall ring B', 'xb_showroom_enabled': True,
                                        'is_published': True})

    def _push(self, tmpl, mode='single', token=None):
        return self.make_jsonrpc_request('/xb_showroom/kiosk/push', {
            'access_token': token or self.pos_config.access_token,
            'template_id': tmpl.id, 'mode': mode})

    def test_kiosk_push_and_compare(self):
        self.assertTrue(self.pos_config.has_active_session, 'no open session')
        self.assertTrue(self.pos_config._xb_showroom_kiosk_screen())
        res = self._push(self.tmpl_a)
        self.assertTrue(res.get('ok'), res)
        self.assertEqual(self.screen.slot_ids.product_id.product_tmpl_id, self.tmpl_a)
        res = self._push(self.tmpl_b, mode='compare')
        self.assertTrue(res.get('ok'), res)
        self.assertEqual(self.screen.mode, 'compare')
        self.assertEqual(len(self.screen.slot_ids), 1)  # the sales-side single piece gave way
        res = self._push(self.tmpl_a, mode='compare')
        self.assertEqual(len(self.screen.slot_ids), 2)

    def test_kiosk_refuses_strangers_and_hidden_pieces(self):
        self.assertIn('error', self._push(self.tmpl_a, token='nope'))
        self.tmpl_b.xb_showroom_enabled = False
        self.assertIn('error', self._push(self.tmpl_b))
        self.pos_config.self_ordering_mode = 'mobile'
        self.assertFalse(self.pos_config._xb_showroom_kiosk_screen())
