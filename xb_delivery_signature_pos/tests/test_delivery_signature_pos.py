# -*- coding: utf-8 -*-
import base64

from odoo.tests import tagged

from odoo.addons.point_of_sale.tests.test_frontend import TestPointOfSaleHttpCommon

SIG = base64.b64encode(base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
)).decode()

# Opens the POS, checks that our store patch is loaded, asks for the signature
# on the current order and checks that the signature popup shows; then skips it.
UI_CHECK = """
(async () => {
    const sleep = () => new Promise((resolve) => setTimeout(resolve, 200));
    let pos;
    for (let i = 0; i < 200 && !(pos = window.posmodel); i++) { await sleep(); }
    if (!pos) { console.error('POS did not load'); return; }
    if (typeof pos.xbCaptureDeliverySignature !== 'function') {
        console.error('xbCaptureDeliverySignature missing on the POS store'); return;
    }
    let order;
    for (let i = 0; i < 100 && !order; i++) {
        order = pos.getOrder ? pos.getOrder() : (pos.get_order ? pos.get_order() : null);
        if (!order && i > 20) {
            order = pos.addNewOrder ? pos.addNewOrder() : (pos.add_new_order ? pos.add_new_order() : null);
        }
        if (!order) { await sleep(); }
    }
    if (!order) { console.error('no current order'); return; }
    const done = pos.xbCaptureDeliverySignature(order);
    let popup;
    for (let i = 0; i < 50 && !(popup = document.querySelector('.xb-delivery-signature-popup')); i++) { await sleep(); }
    if (!popup) { console.error('signature popup did not open'); return; }
    if (!document.querySelector('.xb-delivery-signature-popup canvas, .o_web_sign_name_and_signature')) {
        console.error('no signature pad in the popup'); return;
    }
    const skip = [...document.querySelectorAll('.modal button, .popup button')].find((b) => b.textContent.trim() === 'Skip');
    if (!skip) { console.error('no Skip button'); return; }
    skip.click();
    await done;
    // Odoo 20: the receipt is rendered from the order data; a signature kept on
    // the local order must show on the rendered receipt.
    order.xb_delivery_signature = { content: 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==' };
    order.xb_delivery_signed_by = 'Firma Local';
    const data = pos.ticketPrinter.getOrderReceiptData(order);
    const { renderToElement } = odoo.loader.modules.get('@web/core/utils/render');
    const el = renderToElement('point_of_sale.pos_order_receipt', data);
    if (!el.querySelector('.xb-delivery-signature img') || !el.textContent.includes('Firma Local')) {
        console.error('signature not on the rendered receipt'); return;
    }
    console.log('test successful');
})();
"""


@tagged("post_install", "-at_install")
class TestDeliverySignaturePos(TestPointOfSaleHttpCommon):

    def _make_order(self, sale_order=False):
        self.main_pos_config.open_ui()
        session = self.main_pos_config.current_session_id
        product = self.env["product.product"].create({
            "name": "Producto POS firma", "type": "consu", "list_price": 10.0,
            "available_in_pos": True, "taxes_id": [(6, 0, [])],
        })
        line = {
            "product_id": product.id, "qty": 1, "price_unit": 10.0,
            "price_subtotal": 10.0, "price_subtotal_incl": 10.0,
        }
        if sale_order:
            line["sale_order_origin_id"] = sale_order.id
        return self.env["pos.order"].create({
            "session_id": session.id,
            "partner_id": self.partner_a.id,
            "amount_tax": 0.0, "amount_total": 10.0,
            "amount_paid": 0.0, "amount_return": 0.0,
            "lines": [(0, 0, line)],
        })

    def test_01_store_signature_and_mirror_to_sale_order(self):
        self.env.company.xb_delivery_signature_mirror_so = True
        so = self.env["sale.order"].sudo().create({
            "partner_id": self.partner_a.id,
            "order_line": [(0, 0, {"product_id": self.product_a.id, "product_uom_qty": 1})],
        })
        order = self._make_order(so)
        order.xb_set_delivery_signature(SIG, "Quien Recibe")
        self.assertTrue(order.xb_delivery_signature)
        self.assertEqual(order.xb_delivery_signed_by, "Quien Recibe")
        self.assertTrue(order.xb_delivery_signed_on)
        self.assertTrue(so.signature)
        self.assertEqual(so.signed_by, "Quien Recibe")

    def test_02_default_name_is_customer(self):
        self.env.company.xb_delivery_signature_mirror_so = False
        order = self._make_order()
        order.xb_set_delivery_signature(SIG)
        self.assertEqual(order.xb_delivery_signed_by, self.partner_a.name)

    def test_03_popup_in_pos(self):
        self.main_pos_config.write({"xb_capture_delivery_signature": True})
        self.main_pos_config.with_user(self.pos_user).open_ui()
        self.browser_js(self._get_url(), UI_CHECK, login="pos_user", timeout=180)

    def test_04_signature_on_server_receipt(self):
        self.env.company.xb_delivery_signature_mirror_so = False
        self.main_pos_config.xb_delivery_signature_on_receipt = True
        order = self._make_order()
        order.xb_set_delivery_signature(SIG, "Recibe Ticket")
        html = str(order.order_receipt_generate_html())
        self.assertIn("xb-delivery-signature", html)
        self.assertIn("Recibe Ticket", html)
        self.main_pos_config.xb_delivery_signature_on_receipt = False
        html = str(order.order_receipt_generate_html())
        self.assertNotIn("xb-delivery-signature", html)
