"""
Unit tests: one function or class at a time, with no database and no signed-in retailer.

Code that needs Flask (a request, current_app or the JSON provider) gets a bare app, not create_app(),
so nothing here touches the fixtures in tests/conftest.py that build a database.
"""

import pytest
from flask import Flask

from retailer_service.common.json import ApiJSONProvider


@pytest.fixture
def bare_app():
    app = Flask(__name__)
    app.json = ApiJSONProvider(app)
    app.config["SUPPLIER_MEDIA_BASE_URL"] = "https://supplier.example/"
    return app
