# -*- coding: utf-8 -*-
from datetime import date

from dateutil.relativedelta import relativedelta

from odoo import fields
from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestSpecialDates(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.today = fields.Date.context_today(cls.env["xb.wish.reminders"])
        cls.partner = cls.env["res.partner"].create({
            "name": "Cliente Cumple", "email": "cumple@example.com", "phone": "+52 443 000 0000",
        })
        cls.wtype = cls.env["xb.wish.type"].create({
            "name": "Cumpleaños prueba", "period_type": "year", "icon": "🎂",
            "show_in_pos": True,
        })

    def _reminder(self, **vals):
        base = {"wish_type": self.wtype.id, "partner_id": self.partner.id,
                "period_type": "year"}
        base.update(vals)
        return self.env["xb.wish.reminders"].create(base)

    # ---------------- date arithmetic ----------------
    def test_01_yearly_next_occurrence(self):
        rem = self._reminder(date=date(1990, 3, 15))
        self.assertEqual(rem._next_occurrence(today=date(2026, 3, 1)), date(2026, 3, 15))
        self.assertEqual(rem._next_occurrence(today=date(2026, 3, 15)), date(2026, 3, 15))
        self.assertEqual(rem._next_occurrence(today=date(2026, 3, 16)), date(2027, 3, 15))

    def test_02_first_anniversary_is_next_year(self):
        # an event captured before it happens never fires the same year
        rem = self._reminder(date=date(2026, 6, 20))
        self.assertEqual(rem._next_occurrence(today=date(2026, 6, 1)), date(2027, 6, 20))
        self.assertEqual(rem._next_occurrence(today=date(2026, 6, 20)), date(2027, 6, 20))

    def test_03_feb_29(self):
        rem = self._reminder(date=date(2000, 2, 29))
        self.assertEqual(rem._next_occurrence(today=date(2027, 2, 1)), date(2027, 2, 28))
        self.assertEqual(rem._next_occurrence(today=date(2028, 2, 1)), date(2028, 2, 29))

    def test_04_weekday_and_every_n_days(self):
        rem = self._reminder(period_type="day", day_type="4")  # Friday
        self.assertEqual(rem._next_occurrence(today=date(2026, 12, 2)), date(2026, 12, 4))
        rem2 = self._reminder(period_type="no_of_day", no_of_day=10)
        self.assertEqual(rem2._next_occurrence(today=date(2026, 12, 2)), date(2026, 12, 2))
        rem2.last_wished_date = date(2026, 12, 1)
        self.assertEqual(rem2._next_occurrence(today=date(2026, 12, 2)), date(2026, 12, 11))

    def test_05_due_today_search_and_next_date(self):
        born = self.today - relativedelta(years=30)
        rem = self._reminder(date=born)
        other = self._reminder(date=born + relativedelta(days=5))
        self.assertTrue(rem.is_due_today)
        self.assertFalse(other.is_due_today)
        found = self.env["xb.wish.reminders"].search([("is_due_today", "=", True)])
        self.assertIn(rem, found)
        self.assertNotIn(other, found)
        self.assertEqual(rem.next_occurrence_date, self.today + relativedelta(years=1))
        action = self.env["xb.wish.reminders"].action_open_today_reminders()
        self.assertIn(rem.id, action["domain"][0][2])

    # ---------------- schedule lines ----------------
    def test_06_schedule_target_dates(self):
        tmpl = self.env.ref("xb_special_dates.email_template_special_date_default")
        Sched = self.env["xb.wish.schedule"]
        rem = self._reminder(date=date(1990, 3, 15))
        before = Sched.create({"wish_type_id": self.wtype.id, "channel": "mail",
                               "mail_template_id": tmpl.id, "interval_nbr": 3,
                               "interval_unit": "days", "interval_type": "before_event"})
        month = Sched.create({"wish_type_id": self.wtype.id, "channel": "mail",
                              "mail_template_id": tmpl.id, "interval_type": "month_start"})
        day = date(2026, 3, 1)
        self.assertEqual(before._compute_target_date(rem, today=day), date(2026, 3, 12))
        self.assertEqual(month._compute_target_date(rem, today=day), date(2026, 3, 1))
        self.assertTrue(month._matches_today(rem, today=day))
        self.assertIn("Email", before.display_name)

    # ---------------- daily cron ----------------
    def test_07_cron_sends_email_activity_and_board(self):
        tmpl = self.env.ref("xb_special_dates.email_template_special_date_default")
        self.env["xb.wish.schedule"].create({
            "wish_type_id": self.wtype.id, "channel": "mail", "mail_template_id": tmpl.id,
            "interval_type": "on_event",
        })
        todo = self.env.ref("mail.mail_activity_data_todo")
        self.env["xb.wish.activity"].create({
            "wish_type_id": self.wtype.id, "activity_type_id": todo.id,
            "summary": "Llamar para felicitar", "user_field": "current",
        })
        rem = self._reminder(date=self.today - relativedelta(years=25))
        self.env["xb.wish.reminders"].cron_send_date_reminders()
        mails = self.env["mail.mail"].sudo().search([("email_to", "=", "cumple@example.com")])
        self.assertTrue(mails or self.env["mail.message"].search([
            ("model", "=", "xb.wish.reminders"), ("res_id", "=", rem.id)]))
        acts = self.env["mail.activity"].search([
            ("res_model", "=", "res.partner"), ("res_id", "=", self.partner.id),
            ("summary", "=", "Llamar para felicitar"),
        ])
        self.assertEqual(len(acts), 1)
        board = self.env["xb.wish.reminders.today"].search([("partner_id", "=", self.partner.id)])
        self.assertEqual(len(board), 1)
        self.assertEqual(rem.last_wished_date, self.today)
        self.assertEqual(rem.today_comm_total, 1)
        self.assertEqual(rem.today_comm_sent, 1)

    # ---------------- POS RPCs ----------------
    def test_08_pos_rpcs(self):
        rem = self._reminder(date=self.today - relativedelta(years=40))
        data = self.env["res.partner"].get_today_pos_reminders()
        ids = [it["partner_id"] for it in data["items"]]
        self.assertIn(self.partner.id, ids)
        self.assertEqual(data["interval_hours"], 3)
        self.assertEqual(self.partner.get_pos_reminder_data()[0]["id"], rem.id)
        self.wtype.show_in_pos = False
        self.assertFalse(self.partner.get_pos_reminder_data())

    def test_09_capture_from_pos(self):
        wedding = self.env["xb.wish.type"].create({
            "name": "Boda prueba", "icon": "💍", "xb_pos_auto_capture": True,
        })
        categ = self.env["pos.category"].create({
            "name": "Argollas prueba", "xb_triggers_wish_type_id": wedding.id,
        })
        cfg = self.env["xb.wish.reminders"].get_pos_capture_config()
        self.assertIn(categ.id, [c["pos_category_id"] for c in cfg])
        event = fields.Date.to_string(self.today + relativedelta(days=10))
        Rem = self.env["xb.wish.reminders"]
        self.assertFalse(Rem.check_existing_for_capture(self.partner.id, wedding.id))
        res = Rem.create_from_pos(self.partner.id, wedding.id, event, "Pedido 001")
        self.assertTrue(res.get("id"))
        created = Rem.browse(res["id"])
        self.assertEqual(created.partner_id, self.partner)
        self.assertIn("Pedido 001", created.message_ids[:1].body)
        # second capture within 90 days is skipped server-side
        self.assertTrue(Rem.check_existing_for_capture(self.partner.id, wedding.id))
        again = Rem.create_from_pos(self.partner.id, wedding.id, event)
        self.assertTrue(again.get("skipped"))
        self.assertIn("error", Rem.create_from_pos(False, wedding.id, event))

    def test_10_partner_tab_count(self):
        self._reminder(date=date(1990, 1, 1))
        self.assertEqual(self.partner.xb_wish_count, 1)
