from flask import Flask

from views.security import views

def install(app: Flask):
    
    app.add_url_rule(
        '/security/csrf',
        view_func=views.CSRFLogging.as_view("sec-csrf")
    )
    app.add_url_rule(
        '/security/bot-detected',
        view_func=views.BOTLogging.as_view("bot-detected")
    )