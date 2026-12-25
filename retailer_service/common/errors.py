import logging

from flask import jsonify
from werkzeug.exceptions import HTTPException

log = logging.getLogger(__name__)


class ApiError(Exception):
    """An error whose detail is safe to show the retailer. Returned as RFC 7807 problem details.

    code, when set, is a machine-readable reason the app acts on (such as "email_not_verified"). It goes out as the
    problem's "code" extension member.
    """

    def __init__(self, status: int, title: str, detail: str, code: str | None = None):
        super().__init__(detail)
        self.status = status
        self.title = title
        self.detail = detail
        self.code = code


def problem(status: int, title: str, detail: str, code: str | None = None):
    body = {"type": "about:blank", "title": title, "status": status, "detail": detail}
    if code is not None:
        body["code"] = code
    response = jsonify(body)
    response.status_code = status
    response.mimetype = "application/problem+json"
    return response


def register_error_handlers(app):
    @app.errorhandler(ApiError)
    def _api_error(error: ApiError):
        return problem(error.status, error.title, error.detail, error.code)

    @app.errorhandler(HTTPException)
    def _http_error(error: HTTPException):
        return problem(error.code or 500, error.name, error.description or error.name)

    @app.errorhandler(Exception)
    def _unexpected_error(error: Exception):
        log.exception("Unhandled error")
        return problem(500, "Server error", "Something went wrong on our side. Please try again.")
