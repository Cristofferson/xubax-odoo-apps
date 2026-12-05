# -*- coding: utf-8 -*-
from datetime import timedelta

from odoo import fields
from odoo.exceptions import ValidationError
from odoo.tests import HttpCase, TransactionCase, tagged

from odoo.addons.xb_calendar_domain.models.res_company import MODE_PARAM, URL_PARAM, normalize_base_url

FIXED = "https://meet.example.com"
BRAND_B = "https://citas.brand-b.example"


class CalendarDomainCommon(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.icp = cls.env["ir.config_parameter"].sudo()
        cls.native = cls.env["calendar.event"].get_base_url()
        cls.company_a = cls.env.company
        cls.company_b = cls.env["res.company"].create({
            "name": "XB Brand B",
            "xb_calendar_link_url": BRAND_B,
            "xb_calendar_link_title": "Brand B Meetings",
        })

    def _mode(self, mode, url=""):
        self.icp.set_param(MODE_PARAM, mode)
        self.icp.set_param(URL_PARAM, url)

    def _event(self, **vals):
        start = fields.Datetime.now() + timedelta(days=2)
        values = {"name": "XB Meeting", "start": start, "stop": start + timedelta(hours=1)}
        # Like the form: the "Odoo Discuss" button fills in a preview link,
        # which the saved meeting rebuilds with its own domain.
        values["videocall_location"] = self.env["calendar.event"].get_discuss_videocall_location()
        values.update(vals)
        event = self.env["calendar.event"].create(values)
        event.flush_recordset()
        return event


@tagged("post_install", "-at_install")
class TestCalendarDomain(CalendarDomainCommon):

    def test_normalize(self):
        self.assertEqual(normalize_base_url(" https://a.example/ "), "https://a.example")
        self.assertEqual(normalize_base_url("a.example"), "")
        self.assertEqual(normalize_base_url("ftp://a.example"), "")

    def test_default_mode_changes_nothing(self):
        self._mode("default", FIXED)
        event = self._event()
        self.assertTrue(event.videocall_location.startswith(self.native + "/calendar/join_videocall/"))

    def test_fixed_domain(self):
        self._mode("fixed", FIXED)
        event = self._event()
        self.assertTrue(event.videocall_location.startswith(FIXED + "/calendar/join_videocall/"))
        self.assertEqual(event.attendee_ids[:1].get_base_url(), FIXED)

    def test_per_company_brand(self):
        self._mode("company", FIXED)
        event = self._event(xb_calendar_company_id=self.company_b.id)
        self.assertTrue(event.videocall_location.startswith(BRAND_B + "/"))
        # A company without its own domain falls back to the general one.
        event_a = self._event(xb_calendar_company_id=self.company_a.id)
        self.assertTrue(event_a.videocall_location.startswith(FIXED + "/"))

    def test_new_meeting_starts_with_the_active_company(self):
        self._mode("company", FIXED)
        event = self._event()
        self.assertEqual(event.xb_calendar_company_id, self.env.company)
        self._mode("fixed", FIXED)
        self.assertFalse(self._event().xb_calendar_company_id)

    def test_changing_brand_keeps_the_token(self):
        self._mode("company", FIXED)
        event = self._event(xb_calendar_company_id=self.company_a.id)
        token = event.access_token
        event.xb_calendar_company_id = self.company_b
        self.assertEqual(event.videocall_location, "%s/calendar/join_videocall/%s" % (BRAND_B, token))

    def test_custom_link_is_left_alone(self):
        self._mode("company", FIXED)
        start = fields.Datetime.now() + timedelta(days=2)
        event = self.env["calendar.event"].create({
            "name": "XB Zoom", "start": start, "stop": start + timedelta(hours=1),
            "videocall_location": "https://zoom.example/j/1",
            "xb_calendar_company_id": self.company_a.id,
        })
        event.xb_calendar_company_id = self.company_b
        self.assertEqual(event.videocall_location, "https://zoom.example/j/1")

    def test_invalid_company_domain(self):
        with self.assertRaises(ValidationError):
            self.company_b.xb_calendar_link_url = "not a domain"

    def test_update_button_moves_upcoming_meetings(self):
        self._mode("default")
        event = self._event()
        token = event.access_token
        settings = self.env["res.config.settings"].create({
            "xb_calendar_link_mode": "fixed",
            "xb_calendar_link_url": FIXED,
        })
        action = settings.action_xb_calendar_update_links()
        self.assertEqual(action["tag"], "display_notification")
        self.assertEqual(event.videocall_location, "%s/calendar/join_videocall/%s" % (FIXED, token))

    def test_page_title(self):
        self._mode("company", FIXED)
        self.assertEqual(self.company_b._xb_calendar_public_title(), "Brand B Meetings")
        self.company_b.xb_calendar_link_title = False
        self.assertEqual(self.company_b._xb_calendar_public_title(), "XB Brand B")
        self._mode("default")
        self.assertEqual(self.company_b._xb_calendar_public_title(), "")


@tagged("post_install", "-at_install")
class TestCalendarDomainPage(HttpCase):

    def test_videocall_page_announces_the_brand(self):
        icp = self.env["ir.config_parameter"].sudo()
        icp.set_param(MODE_PARAM, "company")
        company = self.env["res.company"].create({
            "name": "XB Page Brand", "xb_calendar_link_title": "XB Page Title"})
        start = fields.Datetime.now() + timedelta(days=2)
        event = self.env["calendar.event"].create({
            "name": "XB Page Meeting", "start": start, "stop": start + timedelta(hours=1),
            "xb_calendar_company_id": company.id,
            "videocall_location": self.env["calendar.event"].get_discuss_videocall_location(),
        })
        event.flush_recordset()
        response = self.url_open("/calendar/join_videocall/%s" % event.access_token)
        self.assertEqual(response.status_code, 200)
        self.assertIn("<title>XB Page Title</title>", response.text)
