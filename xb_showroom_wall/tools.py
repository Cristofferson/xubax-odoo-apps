# -*- coding: utf-8 -*-
"""Odoo 17 has no ``env._``: the same lookup, by the environment's language."""
from odoo.tools.translate import code_translations


def env_t(env, source, *args, **kwargs):
    text = source
    lang = env.lang or 'en_US'
    if lang != 'en_US':
        text = code_translations.get_python_translations('xb_showroom_wall', lang).get(source, source)
    if args or kwargs:
        try:
            return text % (args or kwargs)
        except (TypeError, ValueError, KeyError):
            return source % (args or kwargs)
    return text
