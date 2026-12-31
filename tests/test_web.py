import time

import pytest
from fastapi.testclient import TestClient

from app import printers
from app.web import create_app

PASSWORD = "correct horse"
ORIGIN = {"origin": "http://testserver"}


@pytest.fixture
def anyone(store):
    with TestClient(create_app(store, PASSWORD, run_scheduler=False), headers=ORIGIN,
                    follow_redirects=False) as client:
        yield client


@pytest.fixture
def client(anyone):
    assert anyone.post("/login", data={"password": PASSWORD}).status_code == 303
    return anyone


def build(client):
    assert client.post("/api/build").status_code == 202
    deadline = time.monotonic() + 30
    while client.get("/api/status").json()["activity"]:
        assert time.monotonic() < deadline
        time.sleep(0.05)
    return client.get("/api/status").json()["built"][:10]


def test_refuses_to_start_without_a_password(store):
    for password in ("", "short"):
        with pytest.raises(SystemExit):
            create_app(store, password)


@pytest.mark.parametrize("path", ["/", "/archive", "/settings", "/printers", "/reports/2026-01-01",
                                  "/reports/2026-01-01/pdf"])
def test_pages_need_a_login(anyone, path):
    response = anyone.get(path)
    assert response.status_code == 303 and response.headers["location"] == "/login"


def test_api_needs_a_login(anyone):
    assert anyone.post("/api/build").status_code == 401
    assert anyone.get("/api/status").status_code == 401
    assert anyone.get("/healthz").status_code == 200


def test_wrong_passwords_are_limited(anyone):
    codes = [anyone.post("/login", data={"password": "no"}).status_code for _ in range(11)]
    assert codes == [401] * 10 + [429]
    assert anyone.post("/login", data={"password": PASSWORD}).status_code == 429


@pytest.mark.parametrize("origin", ["http://evil.example", "null", ""])
def test_other_sites_are_rejected(client, origin):
    assert client.post("/api/build", headers={"origin": origin}).status_code == 403


def test_new_password_signs_everyone_out(client, store):
    cookie = client.cookies["brief"]
    with TestClient(create_app(store, "another password", run_scheduler=False),
                    follow_redirects=False, cookies={"brief": cookie}) as other:
        assert other.get("/").status_code == 303


def test_build_view_archive_and_download(client):
    assert "No brief yet" in client.get("/").text
    day = build(client)
    assert "OpenAI unveils" in client.get("/").text
    assert client.get(f"/reports/{day}").status_code == 200
    pdf = client.get(f"/reports/{day}/pdf?download=true")
    assert pdf.content.startswith(b"%PDF") and "attachment" in pdf.headers["content-disposition"]
    assert "OpenAI unveils" in client.get("/archive?q=openai").text
    assert "No headlines match" in client.get("/archive?q=zebra").text
    for bad in ("2020-01-01", "nonsense", "..%2f..%2fbrief.db"):
        assert client.get(f"/reports/{bad}/pdf").status_code == 404


def test_settings_round_trip(client, store):
    page = client.get("/settings").text
    assert "https://a.example/rss" in page
    new = store.settings().model_dump() | {"schedule_time": "06:15", "theme": "monokai"}
    assert client.put("/api/settings", json=new).status_code == 200
    assert store.settings().schedule_time == "06:15"
    assert 'data-theme="monokai"' in client.get("/").text


@pytest.mark.parametrize("change, message", [
    ({"schedule_time": "25:00"}, "24-hour"), ({"timezone": "Mars/Base"}, "time zone"),
    ({"feeds": [{"name": "x", "publisher": "x", "url": "file:///etc/passwd"}]}, "http"),
    ({"feeds": []}, "feeds"), ({"retention_days": 0}, "retention days"),
    ({"printer": "Ghost"}, "no longer exists"),
])
def test_bad_settings_are_explained(client, store, change, message):
    response = client.put("/api/settings", json=store.settings().model_dump() | change)
    assert response.status_code in (400, 422) and message in response.json()["detail"]


def test_themes(client):
    for theme in ("dark", "monokai", "cyberpunk"):
        assert client.put("/api/theme", json={"theme": theme}).status_code == 200
        assert f'data-theme="{theme}"' in client.get("/archive").text
    assert client.put("/api/theme", json={"theme": "x"}).status_code == 400


def test_printer_life_cycle(client, store, monkeypatch):
    commands = []

    def run(*command, **_):
        commands.append(command)
        if command[0] == "lpinfo":
            return "drv:///brlaser.drv/br7065d.ppd Brother DCP-7065DN, using brlaser v6\nother.ppd Other\n"
        return "request id is Brother-1 (1 file(s))" if command[0] == "lp" else ""
    monkeypatch.setattr(printers, "run", run)
    monkeypatch.setattr(printers, "available", lambda: True)
    printers._drivers.cache_clear()
    new = {"name": "Brother", "protocol": "socket", "host": "192.168.1.9",
           "driver": "drv:///brlaser.drv/br7065d.ppd"}
    assert client.post("/api/printers", json=new | {"driver": "other.ppd"}).status_code == 400
    assert client.post("/api/printers", json=new | {"host": "x; rm"}).status_code == 400
    assert client.post("/api/printers", json=new).status_code == 200
    assert store.settings().printer == "Brother"        # the first one becomes the default
    assert "socket://192.168.1.9:9100" in client.get("/printers").text
    assert "sent" in client.post("/api/printers/Brother/test").json()["message"]
    assert client.delete("/api/printers/Brother").status_code == 200
    assert store.settings().printer == "" and store.printers() == []
    assert ("lpadmin", "-x", "Brother") in commands
    printers._drivers.cache_clear()


def test_hostile_text_is_escaped(client, store):
    store.save_report("2026-01-01", "2026-01-01T05:30:00", "T", [{
        "section": "top", "headline": "<script>x</script>", "text": "", "source": "s",
        "url": "https://a.example", "topics": [], "links": []}], [], "", b"%PDF")
    page = client.get("/reports/2026-01-01")
    assert "<script>x" not in page.text and "&lt;script&gt;x" in page.text
    assert "default-src 'self'" in page.headers["content-security-policy"]
