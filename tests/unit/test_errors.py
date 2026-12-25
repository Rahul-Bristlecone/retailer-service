import logging

import pytest
from flask import Flask

from retailer_service.common.errors import ApiError, register_error_handlers


@pytest.fixture
def client():
    app = Flask(__name__)
    register_error_handlers(app)

    @app.get("/conflict")
    def conflict():
        raise ApiError(409, "Order cancellation failed", "Only orders with status Placed can be cancelled.")

    @app.get("/crash")
    def crash():
        raise RuntimeError("connection to db-user:hunter2@10.0.0.5 failed")

    @app.get("/unverified")
    def unverified():
        raise ApiError(403, "Sign-in failed", "Verify your email address to finish registering.", code="email_not_verified")

    return app.test_client()


def test_api_errors_become_problem_details(client):
    response = client.get("/conflict")

    assert response.status_code == 409
    assert response.mimetype == "application/problem+json"
    assert response.json == {
        "type": "about:blank",
        "title": "Order cancellation failed",
        "status": 409,
        "detail": "Only orders with status Placed can be cancelled.",
    }


@pytest.mark.parametrize(
    ("method", "path", "status", "title"),
    [("get", "/nowhere", 404, "Not Found"), ("post", "/conflict", 405, "Method Not Allowed")],
)
def test_http_errors_become_problem_details(client, method, path, status, title):
    response = getattr(client, method)(path)

    assert response.status_code == status
    assert response.mimetype == "application/problem+json"
    assert (response.json["title"], response.json["status"]) == (title, status)
    assert response.json["detail"]


def test_unexpected_errors_are_logged_but_not_shown(client, caplog):
    with caplog.at_level(logging.ERROR, logger="retailer_service.common.errors"):
        response = client.get("/crash")

    assert response.status_code == 500
    assert response.json == {
        "type": "about:blank",
        "title": "Server error",
        "status": 500,
        "detail": "Something went wrong on our side. Please try again.",
    }
    assert "hunter2" not in response.get_data(as_text=True)
    assert "hunter2" in caplog.text


def test_api_error_message_is_its_detail():
    error = ApiError(404, "Order not found", "The order could not be found.")

    assert (str(error), error.status, error.title) == ("The order could not be found.", 404, "Order not found")


def test_a_code_is_added_to_the_problem_only_when_set(client):
    response = client.get("/unverified")

    assert response.status_code == 403
    assert response.mimetype == "application/problem+json"
    assert response.json == {
        "type": "about:blank",
        "title": "Sign-in failed",
        "status": 403,
        "detail": "Verify your email address to finish registering.",
        "code": "email_not_verified",
    }
    assert "code" not in client.get("/nowhere").json
    assert ApiError(400, "Invalid request", "The request body is missing.").code is None
