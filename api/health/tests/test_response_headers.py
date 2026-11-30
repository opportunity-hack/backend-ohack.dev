"""The global after_request hook must not relabel binary responses as JSON.

With X-Content-Type-Options: nosniff, a letter PDF labelled application/json
rendered as raw text in the /profile preview iframe (Nov 2026).
"""
from flask import Flask, Response, jsonify

from api import add_headers


def make_app():
    app = Flask(__name__)
    app.after_request(add_headers)

    @app.route("/pdf")
    def pdf():
        return Response(b"%PDF-1.4", mimetype="application/pdf")

    @app.route("/json")
    def json_route():
        return jsonify({"ok": True})

    @app.route("/text")
    def text_route():
        return "hello"

    return app


def test_pdf_keeps_its_content_type(monkeypatch):
    monkeypatch.setenv("CLIENT_ORIGIN_URL", "http://localhost:3000")
    resp = make_app().test_client().get("/pdf")
    assert resp.mimetype == "application/pdf"
    assert resp.headers["Cache-Control"] == "no-store, max-age=0, must-revalidate"


def test_other_responses_still_json(monkeypatch):
    monkeypatch.setenv("CLIENT_ORIGIN_URL", "http://localhost:3000")
    client = make_app().test_client()
    for path in ("/json", "/text"):
        assert client.get(path).headers["Content-Type"] == "application/json; charset=utf-8"
