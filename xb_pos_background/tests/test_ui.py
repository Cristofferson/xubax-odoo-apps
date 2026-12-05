from odoo.tests import tagged

from odoo.addons.point_of_sale.tests.test_frontend import TestPointOfSaleHttpCommon

# Waits for the POS root, then checks the variables the module writes on it.
CHECK = """
(async () => {
    for (let i = 0; i < 150; i++) {
        const pos = document.querySelector('.pos');
        const color = pos && pos.style.getPropertyValue('--homeMenu-bg-color').trim();
        if (color) {
            const text = pos.style.getPropertyValue('--xb-pos-bg-text').trim();
            if (color.toLowerCase() === '#102030' && text === '#FFFFFF') {
                console.log('test successful');
            } else {
                console.error('unexpected POS background: ' + color + ' / ' + text);
            }
            return;
        }
        await new Promise((resolve) => setTimeout(resolve, 200));
    }
    console.error('the POS background variables were never set');
})();
"""


@tagged("post_install", "-at_install")
class TestPosBackgroundUi(TestPointOfSaleHttpCommon):
    def test_background_reaches_the_pos(self):
        """Opening the real POS paints the configured color and the white clock."""
        self.main_pos_config.write({"xb_bg_color": "#102030"})
        self.main_pos_config.with_user(self.pos_user).open_ui()
        self.browser_js(self._get_url(), CHECK, login="pos_user", timeout=120)


LOGO_CHECK = """
(async () => {
    for (let i = 0; i < 150; i++) {
        const logo = document.querySelector('.pos-topheader img.pos-logo');
        if (logo) {
            const src = logo.getAttribute('src') || '';
            if (src.includes('/pos.config/') && src.includes('xb_logo')) {
                console.log('test successful');
            } else {
                console.error('the top bar still shows the default logo: ' + src);
            }
            return;
        }
        await new Promise((resolve) => setTimeout(resolve, 200));
    }
    console.error('no POS logo in the top bar');
})();
"""

RED_PIXEL = (
    b"iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGP4z8DwHwAFAAH/"
    b"iZk9HQAAAABJRU5ErkJggg=="
)


@tagged("post_install", "-at_install")
class TestPosBackgroundLogoUi(TestPointOfSaleHttpCommon):
    def test_custom_logo_in_the_top_bar(self):
        """Odoo 18 hardcodes the logo <img>; the module's template points it at the custom logo."""
        self.main_pos_config.write({"xb_logo_source": "custom", "xb_logo": RED_PIXEL})
        self.main_pos_config.with_user(self.pos_user).open_ui()
        self.browser_js(self._get_url(), LOGO_CHECK, login="pos_user", timeout=120)
