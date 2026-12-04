# The XPago API. One address for both environments: the XPago key says which one (xpk_test_ charges nothing,
# xpk_live_ charges for real). The system parameter `xpago.api_url` points to another server (a local sandbox);
# never set in production.
API_URL = 'https://api.xpago.mx'
API_URL_PARAM = 'xpago.api_url'
# The addresses of the API in the order they are tried: the main one (through Cloudflare) and the XPago nodes straight,
# for when Cloudflare is down (see failover.py). The system parameter `xpago.api_urls` (comma separated) replaces the
# list; `xpago.api_url`, when set, is the only address used.
API_URLS = ('https://api.xpago.mx', 'https://n1.xpago.com.mx', 'https://n2.xpago.com.mx', 'https://n3.xpago.com.mx',
            'https://n4.xpago.com.mx')
API_URLS_PARAM = 'xpago.api_urls'
# Out of live mode the key must be a test key, in live mode a live key.
KEY_PREFIXES = {False: 'xpk_test_', True: 'xpk_live_'}
KEY_PREFIX = 'xpk_'

# Where a merchant connects its XPago account and gets its XPago key (a key that does not start with xpk_, as the one
# of a former XPago app, no longer charges). The system parameter `xpago.connect_url` points elsewhere.
CONNECT_URL = 'https://xpago.mx/conectar'
CONNECT_URL_PARAM = 'xpago.connect_url'

# The connection panel of the provider: a call that worked is written at most this often (every charge asks XPago
# several times; writing each one would only load the database), a failed one always.
STATUS_WRITE_SECONDS = 60

PAYMENT_RETURN_ROUTE = '/payment/xpago/return'
CARD_RETURN_ROUTE = '/payment/xpago/card/return'

# The Android app of the terminal that runs Odoo. A terminal charge that names it as the app to return to brings the
# cashier back to Odoo when the card is paid (the processor's «redirectAppId»).
TERMINAL_APP_ID = 'mx.xpago.terminal'

# Instant notices: XPago pings this route the moment a payment changes, signed with the secret it gave when Odoo
# registered the route (X-XPago-Signature: v1=<hex HMAC-SHA256 of "timestamp." + body>). The ping only says what to
# read again; the scheduled actions keep reading back what is pending, so a lost ping costs only time.
NOTIFY_ROUTE = '/payment/xpago/notify'
NOTIFY_SIGNATURE_HEADER = 'X-XPago-Signature'
NOTIFY_TIMESTAMP_HEADER = 'X-XPago-Timestamp'
NOTIFY_TOLERANCE_SECONDS = 5 * 60

# How long the customer has to save a card or pay in the card-saving checkout.
CARD_CHECKOUT_TTL_MINUTES = 60

# Visa, Mastercard and American Express, credit and debit.
DEFAULT_PAYMENT_METHOD_CODES = {'card', 'visa', 'mastercard', 'amex'}

# Status of a checkout (online store, links, invoices).
STATUS_MAPPING = {
    'pending': ('pending',),
    'done': ('paid', 'refunded'),
    'canceled': ('canceled', 'expired'),
}

# Months without interest XPago accepts on a checkout. 1 is the single payment.
MAX_TERMS = 24

# How long a pending payment is read back by the scheduled action: a checkout lives up to 48 hours.
SYNC_WINDOW_HOURS = 72

# Status of a payment on a saved card.
CARD_PAYMENT_STATUS = {
    'done': ('paid', 'refunded'),
    'authorized': ('held',),
    'canceled': ('released',),
    'error': ('failed',),
    'pending': ('pending',),
}
