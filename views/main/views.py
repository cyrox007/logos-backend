from flask import render_template
from flask.views import MethodView

class MainPage(MethodView):
    def get(self):
        return render_template('main_page/index.html')