import json
import time
from email.utils import formatdate

import pytest
import requests
import responses

from docbot.confluence import (
    STATE_PROPERTY,
    Confluence,
    ConfluenceError,
    _retry_after_seconds,
)

BASE = "https://example.atlassian.net"
API = BASE + "/wiki/api/v2"


@pytest.fixture
def conf():
    return Confluence(BASE, "me@example.com", "token", backoff=0)


@responses.activate
def test_space_lookup(conf):
    responses.get(f"{API}/spaces", json={"results": [{"id": 42, "homepageId": 7}]})
    assert conf.space("ENG") == ("42", "7")
    assert "keys=ENG" in responses.calls[0].request.url


@responses.activate
def test_space_missing(conf):
    responses.get(f"{API}/spaces", json={"results": []})
    with pytest.raises(ConfluenceError, match="not found"):
        conf.space("NOPE")


@responses.activate
def test_upsert_creates_then_updates(conf):
    responses.get(f"{API}/pages", json={"results": []})
    responses.post(
        f"{API}/pages",
        json={"id": "100", "title": "T", "version": {"number": 1}, "_links": {"webui": "/x"}},
    )
    page, created = conf.upsert_page("42", "7", "T", "<p>a</p>", "msg")
    assert created and page.id == "100" and page.url == BASE + "/wiki/x"
    sent = json.loads(responses.calls[1].request.body)
    assert sent["parentId"] == "7"
    assert sent["body"]["representation"] == "storage"

    responses.replace(
        responses.GET,
        f"{API}/pages",
        json={"results": [{"id": "100", "title": "T", "version": {"number": 3}}]},
    )
    responses.put(f"{API}/pages/100", json={"id": "100", "title": "T", "version": {"number": 4}})
    page, created = conf.upsert_page("42", "7", "T", "<p>b</p>", "msg")
    assert not created and page.version == 4
    assert json.loads(responses.calls[-1].request.body)["version"]["number"] == 4


@responses.activate
def test_state_create_and_update(conf):
    responses.get(f"{API}/pages/1/properties", json={"results": []})
    responses.post(f"{API}/pages/1/properties", json={})
    conf.set_state("1", {"hash": "abc"})
    assert json.loads(responses.calls[-1].request.body) == {
        "key": STATE_PROPERTY,
        "value": {"hash": "abc"},
    }

    responses.replace(
        responses.GET,
        f"{API}/pages/1/properties",
        json={"results": [{"id": "9", "value": {"hash": "abc"}, "version": {"number": 2}}]},
    )
    assert conf.get_state("1") == {"hash": "abc"}
    responses.put(f"{API}/pages/1/properties/9", json={})
    conf.set_state("1", {"hash": "def"})
    assert json.loads(responses.calls[-1].request.body)["version"]["number"] == 3


@responses.activate
def test_retries_429_then_succeeds(conf):
    responses.get(f"{API}/spaces", status=429)
    responses.get(f"{API}/spaces", json={"results": [{"id": 1}]})
    assert conf.space("ENG")[0] == "1"


def test_retry_after_accepts_seconds_and_dates():
    assert _retry_after_seconds("7", 2.0) == 7
    assert _retry_after_seconds(None, 2.0) == 2
    assert _retry_after_seconds("soon", 2.0) == 2
    future = formatdate(time.time() + 30, usegmt=True)
    assert 25 < _retry_after_seconds(future, 2.0) <= 30
    assert _retry_after_seconds("Wed, 21 Oct 2015 07:28:00 GMT", 2.0) == 0


@responses.activate
@pytest.mark.parametrize("error", [requests.ConnectionError, requests.Timeout])
def test_get_retried_after_network_error(conf, error):
    responses.get(f"{API}/spaces", body=error("dropped"))
    responses.get(f"{API}/spaces", json={"results": [{"id": 1}]})
    assert conf.space("ENG")[0] == "1"


@responses.activate
def test_network_error_reported_after_retries_run_out(conf):
    responses.get(f"{API}/spaces", body=requests.ConnectionError("dropped"))
    with pytest.raises(ConfluenceError, match="could not reach Confluence"):
        conf.space("ENG")
    assert len(responses.calls) == conf.max_retries + 1


@responses.activate
def test_post_not_retried_after_network_error(conf):
    responses.post(f"{API}/pages", body=requests.ConnectionError("dropped"))
    with pytest.raises(ConfluenceError, match="could not reach Confluence"):
        conf.create_page("1", "", "T", "b")
    assert len(responses.calls) == 1


@responses.activate
def test_post_not_retried_on_500(conf):
    responses.post(f"{API}/pages", status=500)
    with pytest.raises(ConfluenceError):
        conf.create_page("1", "", "T", "b")
    assert len(responses.calls) == 1


@responses.activate
def test_child_pages_follows_cursor(conf):
    responses.get(
        f"{API}/pages/9/children",
        json={
            "results": [{"id": "1", "title": "A"}],
            "_links": {"next": "/wiki/api/v2/pages/9/children?cursor=abc&limit=250"},
        },
        match=[responses.matchers.query_param_matcher({"limit": "250"})],
    )
    responses.get(
        f"{API}/pages/9/children",
        json={"results": [{"id": "2", "title": "B"}]},
        match=[responses.matchers.query_param_matcher({"limit": "250", "cursor": "abc"})],
    )
    assert [p.title for p in conf.child_pages("9")] == ["A", "B"]


@responses.activate
def test_add_label_uses_v1_api(conf):
    responses.post(f"{BASE}/wiki/rest/api/content/5/label", json={})
    conf.add_label("5", "docbot-outdated")
    assert json.loads(responses.calls[0].request.body) == [
        {"prefix": "global", "name": "docbot-outdated"}
    ]


@responses.activate
def test_remove_label_ignores_missing_label_but_not_other_errors(conf):
    url = f"{BASE}/wiki/rest/api/content/5/label"
    responses.delete(url, status=404, body="nope")
    conf.remove_label("5", "docbot-outdated")
    responses.replace(responses.DELETE, url, status=403, body="no")
    with pytest.raises(ConfluenceError):
        conf.remove_label("5", "docbot-outdated")
