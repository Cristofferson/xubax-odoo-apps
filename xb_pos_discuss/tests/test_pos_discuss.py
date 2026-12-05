from odoo.tests import HttpCase, tagged

from odoo.addons.point_of_sale.tests.test_frontend import TestPointOfSaleHttpCommon

WEB_CLIENT = "/web"

# Waits for the Discuss button in the POS navbar, opens the panel and checks the
# embedded Discuss page.
UI_CHECK = """
(async () => {
    const sleep = () => new Promise((resolve) => setTimeout(resolve, 200));
    let button;
    for (let i = 0; i < 150 && !button; i++) {
        button = document.querySelector('.xb-discuss-button');
        if (!button) { await sleep(); }
    }
    if (!button) { console.error('no Discuss button in the POS navbar'); return; }
    button.click();
    for (let i = 0; i < 50; i++) {
        const frame = document.querySelector('.xb-discuss-panel:not(.d-none) iframe.xb-discuss-frame');
        if (frame) {
            if ((frame.getAttribute('src') || '').includes('xb_pos_frame=1')) {
                console.log('test successful');
            } else {
                console.error('unexpected Discuss frame: ' + frame.getAttribute('src'));
            }
            return;
        }
        await sleep();
    }
    console.error('the Discuss panel did not open');
})();
"""


@tagged("post_install", "-at_install")
class TestPosDiscussRoutes(HttpCase):

    def _unread(self):
        response = self.url_open(
            "/xb_pos_discuss/unread",
            data='{"jsonrpc": "2.0", "method": "call", "params": {}}',
            headers={"Content-Type": "application/json"},
        )
        return response.json()["result"]["count"]

    def test_default_on(self):
        self.assertTrue(self.env["pos.config"].new({"name": "XB"}).xb_discuss_enabled)

    def test_unread_counts_an_inbox_message(self):
        self.authenticate("admin", "admin")
        before = self._unread()
        admin = self.env.ref("base.user_admin")
        admin.notification_type = "inbox"
        partner = self.env["res.partner"].create({"name": "XB Discuss"})
        partner.message_post(body="Hola", partner_ids=admin.partner_id.ids,
                             message_type="comment", subtype_xmlid="mail.mt_comment")
        self.assertEqual(self._unread(), before + 1)

    def test_frame_header_only_on_request(self):
        self.authenticate("admin", "admin")
        plain = self.url_open(WEB_CLIENT)
        framed = self.url_open(WEB_CLIENT + ("&" if "?" in WEB_CLIENT else "?") + "xb_pos_frame=1")
        self.assertEqual(framed.headers.get("X-Frame-Options"), "SAMEORIGIN")
        self.assertEqual(framed.headers.get("Content-Security-Policy"), "frame-ancestors 'self'")
        self.assertNotEqual(plain.headers.get("X-Frame-Options"), "SAMEORIGIN")


@tagged("post_install", "-at_install")
class TestPosDiscussUi(TestPointOfSaleHttpCommon):
    def test_discuss_button_opens_the_panel(self):
        self.main_pos_config.write({"xb_discuss_enabled": True})
        self.main_pos_config.with_user(self.pos_user).open_ui()
        self.browser_js("/pos/ui?config_id=%d" % self.main_pos_config.id, UI_CHECK, login="pos_user", timeout=120)
