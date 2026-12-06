# -*- coding: utf-8 -*-
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestShowroomPos(TransactionCase):

    def test_register_gets_the_wall(self):
        screen = self.env['xb.showroom.screen'].create({'name': 'Register wall'})
        config = self.env['pos.config'].create({'name': 'Wall register'})
        config.xb_showroom_pos_screen_id = screen
        self.assertIn('xb_showroom_enabled', self.env['product.template']._load_pos_data_fields(config))
        read = config._load_pos_data_read(config, config)
        self.assertEqual(read[0]['_xb_showroom_screen_id'], screen.id)
        settings = self.env['res.config.settings'].create({'pos_config_id': config.id})
        self.assertEqual(settings.pos_xb_showroom_pos_screen_id, screen)
