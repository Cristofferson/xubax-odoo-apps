# -*- coding: utf-8 -*-
from dateutil.relativedelta import relativedelta

from odoo import fields
from odoo.tests import tagged

from odoo.addons.point_of_sale.tests.test_frontend import TestPointOfSaleHttpCommon

UI_CHECK = """
(async () => {
    const sleep = (ms = 200) => new Promise((resolve) => setTimeout(resolve, ms));
    const waitFor = async (sel, n = 100) => {
        for (let i = 0; i < n; i++) {
            const el = document.querySelector(sel);
            if (el) { return el; }
            await sleep();
        }
        return null;
    };
    const waitGone = async (sel, n = 50) => {
        for (let i = 0; i < n && document.querySelector(sel); i++) { await sleep(); }
        return !document.querySelector(sel);
    };
    const clickText = (text) => {
        const b = [...document.querySelectorAll('.modal button, .popup button')].find((x) => x.textContent.trim() === text);
        if (b) { b.click(); }
        return !!b;
    };
    let pos;
    for (let i = 0; i < 200 && !(pos = window.posmodel); i++) { await sleep(); }
    if (!pos) { console.error('POS did not load'); return; }
    // 1. Welcome popup with today's celebrations
    const today = await waitFor('.xb-today-popup');
    if (!today || !today.textContent.includes('%(partner)s')) { console.error('today popup missing'); return; }
    if (!clickText('Close')) { console.error('no Close button'); return; }
    if (!(await waitGone('.xb-today-popup'))) { console.error('today popup did not close'); return; }
    // 2. Customer popup
    pos._xbCheckPartnerReminders({ id: %(partner_id)d, name: '%(partner)s' });
    const mine = await waitFor('.xb-reminder-popup');
    if (!mine) { console.error('customer popup missing'); return; }
    mine.querySelector('.xb-reminder-ok').click();
    if (!(await waitGone('.xb-reminder-popup'))) { console.error('customer popup did not close'); return; }
    // 3. Capture popup
    for (let i = 0; i < 50 && !pos._xbCaptureConfig.has(%(categ_id)d); i++) { await sleep(); }
    if (!pos._xbCaptureConfig.has(%(categ_id)d)) { console.error('capture config not loaded'); return; }
    let order = pos._xbGetOrder();
    for (let i = 0; i < 50 && !order; i++) {
        await sleep();
        order = pos._xbGetOrder() || (pos.addNewOrder ? pos.addNewOrder() : pos.add_new_order?.());
    }
    const cfg = pos._xbCaptureConfig.get(%(categ_id)d);
    // A product of the trigger category is detected
    const product = pos.models ? (pos.models['product.product'].get(%(product_id)d)
        || pos.models['product.template']?.get(%(tmpl_id)d)) : pos.db.get_product_by_id(%(product_id)d);
    if (!product) { console.error('product not loaded in the POS'); return; }
    if (pos._xbCaptureForProduct(product).length !== 1) { console.error('trigger category not detected'); return; }
    pos._xbShowCaptureTask(order, { id: %(partner_id)d, name: '%(partner)s' }, {
        key: 's:' + cfg.wish_type_id, kind: 'single', wishTypeIds: [cfg.wish_type_id], cfgs: [cfg],
    });
    const cap = await waitFor('.xb-capture-popup');
    if (!cap) { console.error('capture popup missing'); return; }
    if (!clickText('Yes, register')) { console.error('no register button'); return; }
    if (!(await waitGone('.xb-capture-popup'))) { console.error('capture popup did not close'); return; }
    // 4. addLineToOrder hook: a product of a trigger category added to an
    //    order with a customer opens the capture popup.
    const customer = pos.models['res.partner'].get(%(partner_id)d);
    if (!customer) { console.error('customer not loaded in the POS'); return; }
    order.set_partner(customer);
    // test-only: no product screen keypad is mounted for this direct call
    if (pos.numberBuffer) { pos.numberBuffer.reset = () => {}; }
    await pos.addLineToOrder({ product_id: pos.models['product.product'].get(%(product2_id)d) }, order);
    const cap2 = await waitFor('.xb-capture-popup');
    if (!cap2 || !cap2.textContent.includes('Bautizo POS')) { console.error('addLineToOrder did not open the capture popup'); return; }
    if (!clickText('Later')) { console.error('no Later button'); return; }
    if (!(await waitGone('.xb-capture-popup'))) { console.error('capture popup did not close (later)'); return; }
    console.log('test successful');
})();
"""


@tagged("post_install", "-at_install")
class TestSpecialDatesPos(TestPointOfSaleHttpCommon):

    def test_pos_popups_and_capture(self):
        self.env = self.env(su=True)
        today = fields.Date.context_today(self.env["xb.wish.reminders"])
        partner = self.env["res.partner"].create({"name": "Cliente Festejo"})
        birthday = self.env["xb.wish.type"].create({"name": "Cumple POS", "icon": "🎂"})
        self.env["xb.wish.reminders"].create({
            "wish_type": birthday.id, "partner_id": partner.id,
            "period_type": "year", "date": today - relativedelta(years=20),
        })
        wedding = self.env["xb.wish.type"].create({
            "name": "Boda POS", "icon": "💍", "xb_pos_auto_capture": True,
        })
        categ = self.env["pos.category"].create({
            "name": "Argollas POS", "xb_triggers_wish_type_id": wedding.id,
        })
        product = self.env["product.product"].create({
            "name": "Argolla prueba", "available_in_pos": True, "list_price": 100,
            "pos_categ_ids": [(6, 0, categ.ids)],
        })
        baptism = self.env["xb.wish.type"].create({
            "name": "Bautizo POS", "icon": "👶", "xb_pos_auto_capture": True,
        })
        categ2 = self.env["pos.category"].create({
            "name": "Ropones POS", "xb_triggers_wish_type_id": baptism.id,
        })
        product2 = self.env["product.product"].create({
            "name": "Ropon prueba", "available_in_pos": True, "list_price": 50,
            "pos_categ_ids": [(6, 0, categ2.ids)],
        })
        self.main_pos_config.write({"limit_categories": False})
        self.main_pos_config.with_user(self.pos_user).open_ui()
        self.browser_js(self._get_url(), UI_CHECK % {
            "partner": partner.name, "partner_id": partner.id, "categ_id": categ.id,
            "product_id": product.id, "tmpl_id": product.product_tmpl_id.id,
            "product2_id": product2.id, "tmpl2_id": product2.product_tmpl_id.id,
        }, login="pos_user", timeout=240)
        created = self.env["xb.wish.reminders"].search([
            ("partner_id", "=", partner.id), ("wish_type", "=", wedding.id),
        ])
        self.assertEqual(len(created), 1)
