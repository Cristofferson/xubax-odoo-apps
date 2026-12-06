# -*- coding: utf-8 -*-
from odoo.tests import HttpCase, tagged


@tagged("post_install", "-at_install")
class TestKioskRawBT(HttpCase):
    def setUp(self):
        super().setUp()
        self.config = self.env["pos.config"].create({"name": "Kiosk RawBT"})
        # A kiosk takes no cash: without payment methods it can be one.
        self.config.write({"payment_method_ids": [(5, 0)], "self_ordering_mode": "kiosk"})

    def _kiosk_config(self):
        """The kiosk's own copy of the settings, whatever the Odoo version."""
        config = self.config
        if hasattr(config, "load_self_data"):
            data = config.load_self_data()["pos.config"]
            if isinstance(data, dict):
                data = data.get("records") or data.get("data")
            return data[0]
        return config._get_self_ordering_data()["config"]

    def test_off_by_default(self):
        self.assertFalse(self.config.xb_rawbt)
        self.assertFalse(self.config._xb_rawbt_data())
        self.assertFalse(self._kiosk_config().get("_xb_rawbt"))

    def test_kiosk_gets_the_printer(self):
        self.config.write({"xb_rawbt": True, "xb_rawbt_paper": "384", "xb_rawbt_method": "scheme",
                           "xb_rawbt_format": "esc24"})
        expected = {"width": 384, "method": "scheme", "format": "esc24"}
        self.assertEqual(self.config._xb_rawbt_data(), expected)
        self.assertEqual(self._kiosk_config()["_xb_rawbt"], expected)

    def test_printer_test_page(self):
        self.config.xb_rawbt = True
        self.assertIn(self.config.access_token, self.config.xb_rawbt_test_url)
        page = self.url_open("/xb_rawbt/test/%s?access_token=%s" % (self.config.id, self.config.access_token))
        self.assertEqual(page.status_code, 200)
        self.assertIn("RawBT", page.text)
        self.assertEqual(self.url_open("/xb_rawbt/test/%s?access_token=wrong" % self.config.id).status_code, 404)
        self.assertEqual(self.url_open("/xb_rawbt/test/%s" % self.config.id).status_code, 404)
