import json
import threading
import urllib.error
import urllib.request

import pytest

from buzzplan.check import Catalog
from buzzplan.server import App, make_handler, parse_request


def test_parse_request_validation():
    args = parse_request({"plan": ["A 1000"], "blocked": ["F", {"days": [0], "start": 0, "end": 540}]})
    assert len(args["blocked"]) == 2 and args["credit_limit"] == 18
    for bad in ({}, {"plan": []}, {"plan": ["x"] * 9}, {"plan": ["A"], "credit_limit": 0},
                {"plan": ["A"], "blocked": [{"days": [9]}]}, {"plan": ["A"], "completed": "CS 1332"}):
        with pytest.raises(ValueError):
            parse_request(bad)


def test_app_uses_llm_and_falls_back(feed, fake_client):
    cat = Catalog(feed)
    r = App(cat, fake_client(text="LLM says hi")).check({"plan": ["A 1000"]})
    assert r["summary"] == "LLM says hi" and r["summary_source"] == "fake-model"
    r = App(cat, None).check({"plan": ["A 1000"]})
    assert r["summary_source"] == "rules" and "passes every check" in r["summary"]

    class Broken(fake_client):
        def chat_text(self, messages):
            raise RuntimeError("no quota")

    r = App(cat, Broken()).check({"plan": ["A 1000"]})
    assert r["summary_source"] == "rules" and "no quota" in r["summary_error"]


def test_http_roundtrip(feed, tmp_path, monkeypatch):
    from http.server import ThreadingHTTPServer
    monkeypatch.setenv("BUZZPLAN_QUIET", "1")
    (tmp_path / "index.html").write_text("<p>hi</p>")
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(App(Catalog(feed), None, dist=tmp_path)))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        assert json.load(urllib.request.urlopen(base + "/api/health"))["ok"] is True
        assert urllib.request.urlopen(base + "/").read() == b"<p>hi</p>"
        req = urllib.request.Request(base + "/api/check", data=json.dumps({"plan": ["B 2000"]}).encode(),
                                     headers={"Content-Type": "application/json"})
        assert json.load(urllib.request.urlopen(req))["verdict"] == "invalid"
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(urllib.request.Request(base + "/api/check", data=b"not json"))
        assert e.value.code == 400
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_env_file_loader(tmp_path, monkeypatch):
    from buzzplan.__main__ import load_env_file
    env = tmp_path / ".env"
    env.write_text("# comment\nOPENAI_BASE_URL='https://x.example/openai/v1'\nexport BUZZPLAN_TEST_A=1\nBUZZPLAN_TEST_B=keep\n")
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    monkeypatch.delenv("BUZZPLAN_TEST_A", raising=False)
    monkeypatch.setenv("BUZZPLAN_TEST_B", "real")
    load_env_file(env)
    import os
    assert os.environ["OPENAI_BASE_URL"] == "https://x.example/openai/v1" and os.environ["BUZZPLAN_TEST_A"] == "1"
    assert os.environ["BUZZPLAN_TEST_B"] == "real"  # the real environment wins
