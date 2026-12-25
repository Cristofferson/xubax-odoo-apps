/** @odoo-module **/

import { _t } from '@web/core/l10n/translation';
import PaymentForm from '@payment/js/payment_form';

// The checkout form needs 760 px to show everything (and the bank's 3-D Secure window); shorter, it keeps its pay
// button at the bottom and scrolls its middle. Below this it gets too cramped to use.
const FULL_HEIGHT = 760;
const MIN_HEIGHT = 480;

/**
 * «Pay inside the page»: the XPago payment form opens in a frame of this page instead of taking the customer to
 * XPago's own page. When the frame says the payment went through, the page goes to the same return as from XPago's
 * page, which reads the payment back from XPago before confirming anything.
 */
PaymentForm.include({
    async start() {
        const result = await this._super(...arguments);
        // XPago is offered: the browser opens its connection to the payment page now, so the form loads sooner.
        if (this.el.querySelector('input[name="o_payment_radio"][data-provider-code="xpago"]')
            && !document.head.querySelector('link[data-xpago-preconnect]')) {
            const link = document.createElement('link');
            link.rel = 'preconnect';
            link.href = 'https://app.xpago.mx';
            link.dataset.xpagoPreconnect = '1';
            document.head.append(link);
        }
        return result;
    },

    _processRedirectFlow(providerCode, paymentOptionId, paymentMethodCode, processingValues) {
        const holder = document.createElement('div');
        holder.innerHTML = providerCode === 'xpago' ? processingValues['redirect_form_html'] : '';
        const form = holder.querySelector('form');
        if (!form?.dataset.xpagoEmbed) {
            return this._super(...arguments);
        }
        this._xpagoShowEmbedded(form.dataset.xpagoEmbed, form.dataset.xpagoReturn);
    },

    _xpagoShowEmbedded(embedUrl, returnUrl) {
        const origin = new URL(embedUrl).origin;
        const panel = document.createElement('div');
        panel.className = 'o_xpago_embedded mt-2';
        const back = document.createElement('button');
        back.type = 'button';
        back.className = 'btn btn-link px-0 mb-1';
        back.textContent = _t("← Choose another payment method");
        back.addEventListener('click', () => window.location.reload());

        // Until the form has loaded, the customer sees that it is on its way rather than an empty space.
        const box = document.createElement('div');
        box.className = 'o_xpago_embedded_box';
        const loading = document.createElement('div');
        loading.className = 'o_xpago_embedded_loading';
        const spinner = document.createElement('span');
        spinner.className = 'spinner-border text-secondary';
        spinner.setAttribute('role', 'status');
        const label = document.createElement('span');
        label.textContent = _t("Loading the secure payment…");
        loading.append(spinner, label);
        const frame = document.createElement('iframe');
        frame.src = embedUrl;
        frame.title = _t("Secure payment");
        frame.setAttribute('allow', 'payment');
        box.append(loading, frame);
        panel.append(back, box);

        // The methods and the pay button give way to the form; on a phone the order summary stops floating over it.
        document.body.classList.add('o_xpago_embedding');
        this.el.classList.add('d-none');
        for (const button of document.querySelectorAll('button[name="o_payment_submit_button"]')) {
            button.classList.add('d-none');
        }
        this.el.after(panel);
        this.call('ui', 'unblock');  // Odoo covers the page while it «redirects»: here the customer stays.

        // The form fits the screen, so its pay button is always in sight; a phone's keyboard does not resize it.
        let width = window.innerWidth;
        const fit = () => {
            const room = window.innerHeight - back.offsetHeight - 12;
            box.style.height = `${Math.max(MIN_HEIGHT, Math.min(FULL_HEIGHT, room))}px`;
        };
        fit();
        window.addEventListener('resize', () => {
            if (window.innerWidth !== width) {
                width = window.innerWidth;
                fit();
            }
        });
        panel.scrollIntoView({ behavior: 'smooth', block: 'start' });

        const ready = () => box.classList.add('o_xpago_embedded_ready');
        frame.addEventListener('load', ready);
        setTimeout(ready, 20000);  // Never leave the form hidden behind the notice.

        const onMessage = (event) => {
            // Only the frame of this form, from the address it was loaded from.
            if (event.source !== frame.contentWindow || event.origin !== origin) {
                return;
            }
            const type = event.data?.type;
            if (typeof type !== 'string') {
                return;
            }
            ready();
            if (type.endsWith('_SUCCESS')) {
                window.removeEventListener('message', onMessage);
                window.location.assign(returnUrl);
            }
        };
        window.addEventListener('message', onMessage);
    },
});
