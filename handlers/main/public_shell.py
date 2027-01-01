"""Readable public HTML shell before Vue starts; settings are public projection only."""
from html import escape

from components.site_settings import DEFAULTS, resolved_menu


def _text(value):
    return escape(str(value), quote=True)


def _nav(rows, css_class, label, active_path=None):
    links = ''.join(
        f'<a href="{_text(row["path"])}"' + (' class="is-current" aria-current="page"' if row['path'] == active_path else '') + f'>{_text(row["label"])}</a>'
        for row in rows
    )
    return f'<nav class="{css_class}" aria-label="{label}">{links}</nav>'


def public_shell(body, settings, active_path):
    values = {**DEFAULTS, **settings}
    wordmark = _text(values['wordmark'] or DEFAULTS['wordmark'])
    logo = values.get('logo_image')
    mark = (f'<img class="site-header__brand-mark site-header__brand-image" src="{_text(logo["url"])}" alt="{_text(logo["alt"])}" width="42" height="42">'
            if logo else '<span class="site-header__brand-mark" aria-hidden="true">λ</span>')
    header = ('<header class="site-header"><div class="site-header__topline" aria-hidden="true"></div>'
              '<div class="container site-header__inner"><a class="site-header__brand" href="/" aria-label="'+_text(values['site_name'] or DEFAULTS['site_name'])+' — на главную">'
              + mark + '<span class="site-header__brand-name">'+wordmark+'<small>'+_text(values['tagline'])+'</small></span></a>'
              + _nav(resolved_menu(values['menu']), 'site-header__nav', 'Основная навигация', active_path)
              + '<a class="site-header__action" href="/catalog">Исследовать <span aria-hidden="true">↗</span></a></div></header>')
    contact = ('<a href="mailto:'+_text(values['contact_email'])+'">'+_text(values['contact_email'])+'</a>') if values['contact_email'] else ''
    footer = ('<footer class="footer"><div class="container footer__inner"><div class="footer__identity">'
              '<a href="/" class="footer__logo">'+wordmark+'</a><p>'+_text(values['footer_description'])+'</p>'+contact+'</div>'
              + _nav(resolved_menu(values['footer_menu']), 'footer__links', 'Навигация внизу страницы')
              + '</div><div class="container footer__bottom"><span>'+_text(values['footer_title'])+'</span><span>'+_text(values['footer_credit'])+'</span></div></footer>')
    return '<div class="site-shell public-prerender">'+header+body+footer+'</div>'
