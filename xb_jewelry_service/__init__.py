from . import models
from . import controllers


def post_init_hook(env):
    env["res.company"].search([])._xb_fill_default_terms_translations()
