# -*- coding: utf-8 -*-
import json
from datetime import timedelta

from psycopg2 import IntegrityError

from odoo import fields
from odoo.exceptions import ValidationError
from odoo.tests import HttpCase, TransactionCase, tagged
from odoo.tools import mute_logger


def _hour(dt):
    return dt.replace(minute=0, second=0, microsecond=0)


@tagged("post_install", "-at_install")
class TestFootfallModels(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.config = cls.env["pos.config"].create({"name": "XB Caja Aforo"})
        cls.store = cls.env["xb.footfall.store"].create({
            "name": "Tienda Prueba",
            "match_mode": "registers",
            "register_ids": [(6, 0, cls.config.ids)],
            "area_sqm": 50.0,
        })
        cls.door1 = cls.env["xb.footfall.device"].create({
            "name": "Puerta 1", "device_uid": "xb-test-door-1", "store_id": cls.store.id,
        })
        cls.door2 = cls.env["xb.footfall.device"].create({
            "name": "Puerta 2", "device_uid": "xb-test-door-2", "store_id": cls.store.id,
        })

    def _events(self, device, direction, n, when):
        self.env["xb.footfall.event"].create([
            {"device_id": device.id, "direction": direction, "count": 1, "event_time": when}
            for _i in range(n)
        ])

    def _paid_order(self, when, amount=100.0, qty=2):
        if not self.config.current_session_id:
            self.config.open_ui()
        session = self.config.current_session_id
        product = self.env["product.product"].create({
            "name": "Prod aforo", "list_price": amount, "available_in_pos": True,
            "taxes_id": [(6, 0, [])],
        })
        order = self.env["pos.order"].create({
            "session_id": session.id,
            "amount_tax": 0.0, "amount_total": amount,
            "amount_paid": amount, "amount_return": 0.0,
            "lines": [(0, 0, {
                "product_id": product.id, "qty": qty, "price_unit": amount / qty,
                "price_subtotal": amount, "price_subtotal_incl": amount,
            })],
        })
        order.write({"state": "paid", "date_order": when})
        return order

    def test_01_token_generated(self):
        self.assertTrue(self.door1.sudo().access_token)
        self.assertNotEqual(self.door1.sudo().access_token, self.door2.sudo().access_token)
        self.assertEqual(self.door1.company_id, self.company)
        old = self.door1.sudo().access_token
        action = self.door1.action_regenerate_token()
        self.assertEqual(action["tag"], "display_notification")
        self.assertNotEqual(self.door1.sudo().access_token, old)

    def test_02_device_uid_unique(self):
        with self.assertRaises(IntegrityError), mute_logger("odoo.sql_db"):
            with self.env.cr.savepoint():
                self.env["xb.footfall.device"].create({
                    "name": "Dup", "device_uid": "xb-test-door-1", "store_id": self.store.id,
                })

    def test_03_register_in_one_store_only(self):
        with self.assertRaises(ValidationError):
            self.env["xb.footfall.store"].create({
                "name": "Otra", "register_ids": [(6, 0, self.config.ids)],
            })

    def test_04_live_occupancy(self):
        now = fields.Datetime.now()
        self._events(self.door1, "in", 5, now)
        self._events(self.door2, "in", 3, now)
        self._events(self.door1, "out", 2, now)
        self.store.invalidate_recordset()
        self.assertEqual(self.store.visitors_in, 8)
        self.assertEqual(self.store.visitors_out, 2)
        self.assertEqual(self.store.live_occupancy, 6)
        self.assertTrue(self.store.last_event_time)
        # yesterday has nothing
        store = self.store.with_context(ff_period="yesterday")
        self.assertEqual(store.visitors_in, 0)

    def test_05_hourly_conversion(self):
        when = _hour(fields.Datetime.now() - timedelta(days=2)) + timedelta(minutes=10)
        self._events(self.door1, "in", 6, when)
        self._events(self.door2, "in", 4, when)
        self._paid_order(when, amount=100.0, qty=2)
        self._paid_order(when, amount=50.0, qty=1)
        self.env.flush_all()
        rows = self.env["xb.footfall.hourly"].search([
            ("store_id", "=", self.store.id), ("hour", "=", _hour(when)),
        ])
        self.assertEqual(len(rows), 1)
        row = rows
        self.assertEqual(row.visitors_in, 10)
        self.assertEqual(row.tickets, 2)
        self.assertEqual(row.units, 3)
        self.assertAlmostEqual(row.revenue, 150.0)
        self.assertAlmostEqual(row.conversion_rate, 20.0)
        self.assertAlmostEqual(row.atv, 75.0)
        self.assertAlmostEqual(row.upt, 1.5)
        self.assertAlmostEqual(row.revenue_per_visitor, 15.0)
        self.assertAlmostEqual(row.revenue_per_sqm, 3.0)

    def test_05b_peak_hours_company_timezone(self):
        # Odoo 17: weekday / hour of day come from the SQL view, company tz
        self.company.partner_id.tz = "America/Mexico_City"
        when = fields.Datetime.to_datetime("2026-06-03 20:15:00")  # Wed 14:15 in Mexico
        self._events(self.door1, "in", 2, when)
        self.env.flush_all()
        row = self.env["xb.footfall.hourly"].search([
            ("store_id", "=", self.store.id), ("hour", "=", _hour(when)),
        ])
        self.assertEqual(row.hour_of_day, 14)
        self.assertEqual(row.weekday, "3")

    def test_06_company_mode(self):
        self.store.write({"match_mode": "company", "register_ids": [(5, 0, 0)]})
        when = _hour(fields.Datetime.now() - timedelta(days=3)) + timedelta(minutes=5)
        self._events(self.door1, "in", 4, when)
        self._paid_order(when, amount=40.0, qty=1)
        self.env.flush_all()
        row = self.env["xb.footfall.hourly"].search([
            ("store_id", "=", self.store.id), ("hour", "=", _hour(when)),
        ])
        self.assertEqual(row.tickets, 1)
        self.assertAlmostEqual(row.conversion_rate, 25.0)


@tagged("post_install", "-at_install")
class TestFootfallIngest(HttpCase):

    def setUp(self):
        super().setUp()
        store = self.env["xb.footfall.store"].create({"name": "Tienda HTTP", "match_mode": "company"})
        self.device = self.env["xb.footfall.device"].create({
            "name": "Puerta HTTP", "device_uid": "xb-http-door", "store_id": store.id,
        })
        self.token = self.device.sudo().access_token

    def _post(self, body, token=None):
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = "Bearer %s" % token
        return self.url_open("/xb_footfall/ingest", data=json.dumps(body), headers=headers)

    def test_ingest(self):
        self.assertEqual(self._post({"events": []}).status_code, 401)
        self.assertEqual(self._post({"events": []}, token="wrong").status_code, 403)
        res = self._post({
            "device_uid": "xb-http-door",
            "events": [
                {"ts": "2026-06-28T14:32:05-06:00", "direction": "in", "count": 1, "seq": 1},
                {"ts": "2026-06-28T14:32:09Z", "direction": "out", "count": 1, "seq": 2},
                {"ts": "not a date", "direction": "in", "count": 2},
                {"direction": "sideways"},
            ],
        }, token=self.token)
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(data["stored"], 3)
        self.assertEqual(data["skipped"], 1)
        events = self.env["xb.footfall.event"].search(
            [("device_id", "=", self.device.id)], order="seq")
        self.assertEqual(len(events), 3)
        first = events.filtered(lambda e: e.seq == 1)
        # -06:00 converted to naive UTC
        self.assertEqual(fields.Datetime.to_string(first.event_time), "2026-06-28 20:32:05")
        self.assertTrue(self.device.last_seen)


WAIT_FOR = """
(async () => {
    const sleep = () => new Promise((resolve) => setTimeout(resolve, 200));
    for (let i = 0; i < 150; i++) {
        if (document.querySelector('%s')) { console.log('test successful'); return; }
        await sleep();
    }
    console.error('view did not render: %s');
})();
"""


@tagged("post_install", "-at_install")
class TestFootfallUi(HttpCase):

    def test_views_render(self):
        store = self.env["xb.footfall.store"].create({"name": "Tienda UI", "match_mode": "company"})
        device = self.env["xb.footfall.device"].create({
            "name": "Puerta UI", "device_uid": "xb-ui-door", "store_id": store.id,
        })
        self.env["xb.footfall.event"].create({"device_id": device.id, "direction": "in"})
        sel = ".o_kanban_record:not(.o_kanban_ghost)"
        self.browser_js("/web#action=xb_footfall.action_footfall_live", WAIT_FOR % (sel, sel), login="admin", timeout=120)
        self.browser_js("/web#action=xb_footfall.action_footfall_peak", WAIT_FOR % (".o_pivot table", "pivot"), login="admin", timeout=120)
