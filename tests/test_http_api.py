"""API HTTP, páginas, segurança de acesso, configurações e VU Meter via servidor real."""

from __future__ import annotations

import asyncio
import json
import sys

import httpx
import pytest

from audio_network_stream import APP_NAME, __version__
from audio_network_stream.server.http import CSP, AuthRateLimiter, is_loopback_host
from conftest import EXPECTED_PEAK_DB, EXPECTED_RMS_DB, wait_until


def _client(ctl, host: str = "127.0.0.1") -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=ctl.fastapi_app, client=(host, 40000))
    return httpx.AsyncClient(transport=transport, base_url="http://testserver")


def test_is_loopback_host_variants():
    for host in ("127.0.0.1", "127.0.0.2", "::1", "localhost", "LOCALHOST", "[::1]", "::ffff:127.0.0.1", "testclient"):
        assert is_loopback_host(host) is True, host
    for host in ("192.168.1.10", "10.0.0.5", "::ffff:192.168.1.10", "example.com", "", None, "127.0.0.1.evil.com"):
        assert is_loopback_host(host) is False, host


def test_auth_rate_limiter_window():
    limiter = AuthRateLimiter()
    assert limiter.retry_after("1.2.3.4", 3) == 0.0
    limiter.record_failure("1.2.3.4")
    limiter.record_failure("1.2.3.4")
    assert limiter.retry_after("1.2.3.4", 3) == 0.0
    limiter.record_failure("1.2.3.4")
    wait = limiter.retry_after("1.2.3.4", 3)
    assert 0 < wait <= 60
    assert limiter.retry_after("5.6.7.8", 3) == 0.0  # contagem é por IP
    limiter.reset("1.2.3.4")
    assert limiter.retry_after("1.2.3.4", 3) == 0.0


# --------------------------------------------------------------------------- páginas e cabeçalhos
async def test_pages_static_assets_and_security_headers(app):
    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{app.port}") as http:
        r = await http.get("/admin")
        assert r.status_code == 200
        assert "Painel — Audio Network Stream" in r.text
        assert r.headers["content-security-policy"] == CSP
        assert r.headers["x-content-type-options"] == "nosniff"
        assert r.headers["x-frame-options"] == "DENY"
        assert r.headers["referrer-policy"] == "no-referrer"
        assert "camera=()" in r.headers["permissions-policy"]
        assert r.headers["cache-control"] == "no-cache"
        assert "server" not in {k.lower() for k in r.headers}

        r = await http.get("/")
        assert r.status_code == 200
        assert "Painel — Audio Network Stream" in r.text  # loopback recebe o painel

        r = await http.get("/client")
        assert r.status_code == 200
        assert "Ouvir — Audio Network Stream" in r.text

        r = await http.get("/sw.js")
        assert r.status_code == 200
        assert r.headers["service-worker-allowed"] == "/"
        assert "javascript" in r.headers["content-type"]
        assert "ans-shell" in r.text

        r = await http.get("/manifest.json")
        assert r.status_code == 200
        assert "manifest+json" in r.headers["content-type"]
        assert json.loads(r.text)["display"] == "standalone"

        r = await http.get("/offline.html")
        assert r.status_code == 200 and "<html" in r.text.lower()

        r = await http.get("/favicon.ico")
        assert r.status_code == 200

        for asset in (
            "/static/css/base.css",
            "/static/css/admin.css",
            "/static/css/client.css",
            "/static/js/admin.js",
            "/static/js/client.js",
            "/static/js/theme.js",
            "/static/icons/icon-192.png",
            "/static/icons/icon-512.png",
            "/static/icons/apple-touch-icon.png",
        ):
            r = await http.get(asset)
            assert r.status_code == 200, asset
            assert r.headers["content-security-policy"] == CSP

        r = await http.get("/api/nao-existe")
        assert r.status_code == 404
        assert r.headers["cache-control"] == "no-store"
        assert r.headers["content-security-policy"] == CSP

        r = await http.get("/rota-inexistente")
        assert r.status_code == 404


async def test_lan_clients_cannot_reach_admin_area(app):
    async with _client(app, "192.168.10.50") as lan:
        r = await lan.get("/")
        assert r.status_code == 200
        # dispositivo da LAN recebe a página do cliente, nunca o painel
        assert "Ouvir — Audio Network Stream" in r.text
        assert "Painel — Audio Network Stream" not in r.text

        r = await lan.get("/client")
        assert r.status_code == 200 and "Ouvir — Audio Network Stream" in r.text

        r = await lan.get("/admin")
        assert r.status_code == 403
        assert "Painel administrativo restrito" in r.text
        assert "localhost" in r.text
        assert r.headers["x-frame-options"] == "DENY"

        for method, path in (
            ("GET", "/api/status"),
            ("GET", "/api/qr.svg"),
            ("POST", "/api/stream/start"),
            ("POST", "/api/stream/stop"),
            ("POST", "/api/devices/refresh"),
            ("PUT", "/api/settings/quality"),
            ("PUT", "/api/settings/security"),
            ("PUT", "/api/settings/server"),
            ("PUT", "/api/settings/network"),
            ("PUT", "/api/settings/audio"),
            ("POST", "/api/server/restart"),
            ("POST", "/api/clients/abc/disconnect"),
        ):
            r = await lan.request(method, path, json={})
            assert r.status_code == 403, (method, path, r.status_code)
            assert r.headers["cache-control"] == "no-store"

        # API pública continua acessível para os clientes da LAN
        r = await lan.get("/api/public")
        assert r.status_code == 200
        assert r.json()["app"] == {"name": APP_NAME, "version": __version__}
        assert r.headers["cache-control"] == "no-store"


# --------------------------------------------------------------------------- API pública / status
async def test_public_info_and_initial_snapshot(app):
    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{app.port}") as http:
        r = await http.get("/api/public")
        assert r.status_code == 200
        info = r.json()
        assert info["station_name"] == "Audio Network Stream"
        assert info["password_required"] is False
        assert info["max_clients"] == 16
        assert info["stream"]["streaming"] is False
        assert info["stream"]["state"] == "stopped"
        assert info["stream"]["quality"] == {
            "label": "Equilibrada",
            "bitrate_kbps": 64,
            "channels": 2,
            "ptime_ms": 20,
        }

        r = await http.get("/api/status")
        assert r.status_code == 200
        snap = r.json()
        assert snap["type"] == "snapshot"
        assert snap["app"] == {"name": APP_NAME, "version": __version__, "platform": sys.platform}
        assert snap["clients"] == []
        assert snap["stream"]["state"] == "stopped"
        assert snap["stream"]["streaming"] is False
        assert set(snap["fixed_profiles"]) == {"economy", "balanced", "high"}
        assert snap["quality"]["profile"] == "balanced"
        assert snap["quality"]["bitrate_kbps"] == 64
        assert len(snap["devices"]) == 2
        assert snap["devices"][0]["id"] == "pulse:fake.monitor"
        assert snap["device_errors"] == {}
        assert snap["network"]["selected"] is not None
        assert snap["network"]["url"].startswith("http://")
        assert snap["settings"]["security"]["password_enabled"] is False
        assert "password_hash" not in snap["settings"]["security"]
        assert "hash" not in json.dumps(snap["settings"])
        assert "rms_db" in snap["vu"] and "peak_db" in snap["vu"]
        assert isinstance(snap["log_file"], str)


# --------------------------------------------------------------------------- transmissão e VU
async def test_stream_start_stop_vu_and_preview(app):
    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{app.port}") as http:
        await wait_until(lambda: app.hub.vu.snapshot()["active"] is True)

        r = await http.post("/api/stream/start", json={})
        assert r.status_code == 200
        body = r.json()
        assert body["ok"] is True
        assert body["stream"]["state"] == "live"
        assert body["stream"]["streaming"] is True
        assert body["stream"]["capture_active"] is True
        assert body["stream"]["device"]["id"] == "pulse:fake.monitor"
        assert body["stream"]["quality"]["label"] == "Equilibrada"
        assert body["stream"]["started_at"] > 0

        # VU mede o tom real (440 Hz, amplitude 0,5) que vem da captura
        await wait_until(
            lambda: abs(app.hub.vu.snapshot()["rms_db"][0] - EXPECTED_RMS_DB) < 0.3
            and abs(app.hub.vu.snapshot()["peak_db"][0] - EXPECTED_PEAK_DB) < 0.3,
            timeout=4,
        )
        snap = (await http.get("/api/status")).json()
        assert snap["stream"]["state"] == "live"
        assert snap["vu"]["active"] is True and snap["vu"]["silent"] is False
        assert snap["vu"]["channels"] == 2
        assert snap["vu"]["rms_db"][0] == pytest.approx(EXPECTED_RMS_DB, abs=0.3)
        assert snap["vu"]["peak_db"][0] == pytest.approx(EXPECTED_PEAK_DB, abs=0.3)
        assert snap["vu"]["updated_at"] > 0

        # parar: clientes ficariam em espera; preview mantém a captura e o VU
        r = await http.post("/api/stream/stop")
        assert r.status_code == 200
        body = r.json()
        assert body["ok"] is True
        assert body["stream"]["state"] == "stopped"
        assert body["stream"]["streaming"] is False
        assert body["stream"]["capture_active"] is True  # preview ligado por padrão
        assert body["stream"]["started_at"] is None
        assert (await http.get("/api/public")).json()["stream"]["streaming"] is False

        # desligar o preview encerra a captura e zera o VU
        r = await http.put("/api/settings/audio", json={"vu_preview_when_idle": False})
        assert r.status_code == 200
        body = r.json()
        assert body["ok"] is True
        assert body["stream"]["capture_active"] is False
        assert body["settings"]["audio"]["vu_preview_when_idle"] is False
        await wait_until(lambda: app.hub.vu.snapshot()["active"] is False)
        assert app.hub.vu.snapshot()["silent"] is True

        # religar o preview reabre a captura sem iniciar a transmissão
        r = await http.put("/api/settings/audio", json={"vu_preview_when_idle": True})
        assert r.status_code == 200
        assert r.json()["stream"]["streaming"] is False
        await wait_until(lambda: app.hub.vu.snapshot()["active"] is True)


async def test_stream_start_with_specific_device_and_unknown_device(app):
    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{app.port}") as http:
        r = await http.post("/api/stream/start", json={"device_id": "pulse:fake-mic"})
        assert r.status_code == 200
        assert r.json()["stream"]["device"]["id"] == "pulse:fake-mic"
        assert app.config.settings.audio.device_id == "pulse:fake-mic"
        assert app.manager.device_id == "pulse:fake-mic"
        # /api/public não expõe detalhes do dispositivo
        assert "device" not in (await http.get("/api/public")).json()["stream"]

        r = await http.post("/api/stream/start", json={"device_id": "pulse:nao-existe"})
        assert r.status_code == 404
        assert "não encontrado" in r.json()["detail"]

        r = await http.post("/api/stream/start")
        assert r.status_code == 200 and r.json()["ok"] is True

        r = await http.post("/api/garbage")
        assert r.status_code in (404, 405)


async def test_devices_refresh_and_qr(app):
    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{app.port}") as http:
        r = await http.post("/api/devices/refresh")
        assert r.status_code == 200
        body = r.json()
        assert body["ok"] is True
        assert body["changed"] is False
        assert [d["id"] for d in body["devices"]] == ["pulse:fake.monitor", "pulse:fake-mic"]
        assert body["errors"] == {}

        r = await http.get("/api/qr.svg")
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("image/svg+xml")
        assert r.headers["cache-control"] == "no-store"
        assert "<svg" in r.text
        assert app.client_url is not None


async def test_qr_returns_404_without_network(app):
    app._network_watcher_original = app.network_watcher  # noqa: SLF001
    from audio_network_stream.network.interfaces import NetworkSnapshot

    empty = NetworkSnapshot(interfaces=(), selected=None, url=None, port=app.port)
    app._apply_network_snapshot(empty)  # noqa: SLF001
    try:
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{app.port}") as http:
            r = await http.get("/api/qr.svg")
            assert r.status_code == 404
            assert "Nenhuma interface" in r.json()["detail"]
            assert (await http.get("/api/public")).status_code == 200
            assert (await http.get("/api/status")).json()["network"]["url"] is None
    finally:
        app.refresh_network()


# --------------------------------------------------------------------------- qualidade
async def test_quality_profiles_custom_and_validation(app):
    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{app.port}") as http:
        r = await http.put("/api/settings/quality", json={"profile": "high"})
        assert r.status_code == 200
        body = r.json()
        assert body["ok"] is True
        assert body["reconfigured"] is True
        assert body["closed_sessions"] == 0
        assert body["quality"]["profile"] == "high"
        assert body["quality"]["bitrate_kbps"] == 128
        assert body["quality"]["label"] == "Alta qualidade"
        assert body["stream"]["quality"]["bitrate_kbps"] == 128
        assert app.hub.profile.bitrate_kbps == 128
        assert (await http.get("/api/public")).json()["stream"]["quality"]["label"] == "Alta qualidade"

        r = await http.put(
            "/api/settings/quality",
            json={
                "profile": "custom",
                "custom": {
                    "bitrate_kbps": 96,
                    "channels": 1,
                    "ptime_ms": 10,
                    "fec": False,
                    "playback_buffer_ms": 60,
                },
            },
        )
        assert r.status_code == 200
        body = r.json()
        assert body["ok"] is True
        q = body["quality"]
        assert (q["profile"], q["bitrate_kbps"], q["channels"], q["ptime_ms"], q["fec"]) == ("custom", 96, 1, 10, False)
        assert q["label"] == "Personalizada"
        assert q["application"] == "lowdelay"
        assert q["frames_per_second"] == 100
        assert body["settings"]["quality"]["custom"]["playback_buffer_ms"] == 60
        assert app.hub.profile.channels == 1 and app.hub.profile.ptime_ms == 10

        # sem "custom" no corpo, mantém o último personalizado salvo
        r = await http.put("/api/settings/quality", json={"profile": "custom"})
        assert r.status_code == 200
        assert r.json()["quality"]["bitrate_kbps"] == 96
        assert r.json()["reconfigured"] is False  # nada estrutural mudou

        # parâmetros inválidos não alteram a configuração
        r = await http.put(
            "/api/settings/quality",
            json={"profile": "custom", "custom": {"bitrate_kbps": 96, "ptime_ms": 15}},
        )
        assert r.status_code == 422
        assert "inválidos" in r.json()["detail"]
        assert app.config.settings.quality.custom.ptime_ms == 10

        r = await http.put("/api/settings/quality", json={"profile": "turbo"})
        assert r.status_code == 422

        r = await http.put("/api/settings/quality", json={"profile": "economy"})
        assert r.status_code == 200
        q = r.json()["quality"]
        assert (q["label"], q["bitrate_kbps"], q["channels"], q["ptime_ms"], q["fec"]) == (
            "Econômica",
            32,
            1,
            20,
            True,
        )
        assert app.config.settings.quality.profile == "economy"
        # persistiu em disco
        saved = json.loads((app.config.path).read_text(encoding="utf-8"))
        assert saved["quality"]["profile"] == "economy"


async def test_quality_change_reopens_capture_when_streaming(app):
    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{app.port}") as http:
        assert (await http.post("/api/stream/start")).json()["ok"] is True
        await wait_until(lambda: app.manager.stream_status()["state"] == "live")
        provider = app.devices.providers[0]
        captures_before = len(provider.captures)

        r = await http.put("/api/settings/quality", json={"profile": "high"})
        assert r.status_code == 200
        body = r.json()
        assert body["reconfigured"] is True
        assert body["stream"]["streaming"] is True
        assert body["stream"]["state"] == "live"
        assert len(provider.captures) == captures_before + 1
        # a nova captura foi aberta com o mesmo formato do perfil (48 kHz, estéreo, blocos de 10 ms)
        device, rate, channels, chunk_ms = provider.opened[-1]
        assert (rate, channels, chunk_ms) == (48000, 2, 10)
        await wait_until(lambda: app.hub.vu.snapshot()["silent"] is False)


# --------------------------------------------------------------------------- configurações
async def test_audio_settings_device_selection_and_errors(app):
    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{app.port}") as http:
        r = await http.put("/api/settings/audio", json={"device_id": "pulse:fake-mic"})
        assert r.status_code == 200
        body = r.json()
        assert body["ok"] is True
        assert body["settings"]["audio"]["device_id"] == "pulse:fake-mic"
        assert app.manager.device_id == "pulse:fake-mic"
        # preview ligado: a nova fonte já está sendo capturada
        await wait_until(lambda: app.manager.stream_status()["capture_active"] is True)

        r = await http.put("/api/settings/audio", json={"device_id": "pulse:inexistente"})
        assert r.status_code == 404
        assert app.config.settings.audio.device_id == "pulse:fake-mic"

        r = await http.put("/api/settings/audio", json={"resume_stream_on_start": False})
        assert r.status_code == 200
        assert r.json()["settings"]["audio"]["resume_stream_on_start"] is False
        assert (await http.get("/api/status")).json()["settings"]["audio"]["resume_stream_on_start"] is False

        # device_id vazio/ausente não troca a fonte selecionada
        r = await http.put("/api/settings/audio", json={"device_id": ""})
        assert r.status_code == 200
        assert app.config.settings.audio.device_id == "pulse:fake-mic"
        r = await http.put("/api/settings/audio", json={})
        assert r.status_code == 200
        assert app.config.settings.audio.device_id == "pulse:fake-mic"


async def test_network_settings_selection_and_validation(app):
    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{app.port}") as http:
        snap = (await http.get("/api/status")).json()["network"]
        names = [i["name"] for i in snap["interfaces"]]
        assert names
        chosen = names[-1]

        r = await http.put("/api/settings/network", json={"interface": "interface-que-nao-existe"})
        assert r.status_code == 422
        assert "não encontrada" in r.json()["detail"]

        r = await http.put("/api/settings/network", json={"interface": chosen})
        assert r.status_code == 200
        body = r.json()
        assert body["ok"] is True
        assert body["settings"]["network"]["interface"] == chosen
        assert body["network"]["manual"] is True
        assert body["network"]["selected"]["name"] == chosen
        assert body["network"]["selected"]["is_manual"] is True
        assert app.config.settings.network.interface == chosen

        r = await http.put("/api/settings/network", json={"interface": ""})
        assert r.status_code == 200
        assert r.json()["network"]["manual"] is False
        assert r.json()["settings"]["network"]["interface"] == ""


async def test_server_settings_station_name_and_bounds(app):
    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{app.port}") as http:
        r = await http.put("/api/settings/server", json={"station_name": "  Rádio   da   Oficina "})
        assert r.status_code == 200
        body = r.json()
        assert body["ok"] is True
        assert body["restart_required"] is False
        assert body["settings"]["station_name"] == "Rádio da Oficina"
        assert (await http.get("/api/public")).json()["station_name"] == "Rádio da Oficina"
        assert app.config.settings.station_name == "Rádio da Oficina"

        r = await http.put("/api/settings/server", json={"open_browser": False})
        assert r.status_code == 200
        assert r.json()["settings"]["server"]["open_browser"] is False

        # mesma porta: nenhum reinício é solicitado
        r = await http.put("/api/settings/server", json={"port": app.port})
        assert r.status_code == 200
        assert r.json()["restart_required"] is False
        assert r.json()["port"] == app.port

        for payload in (
            {"port": 80},
            {"port": 70000},
            {"station_name": "   "},
            {"station_name": "x" * 49},
        ):
            r = await http.put("/api/settings/server", json=payload)
            assert r.status_code == 422, payload
        # tentativas inválidas não corrompem a configuração
        assert app.config.settings.station_name == "Rádio da Oficina"


# --------------------------------------------------------------------------- senha e autenticação
async def test_password_set_login_check_and_remove(app):
    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{app.port}") as http:
        r = await http.post("/api/auth", json={"password": "qualquer"})
        assert r.status_code == 200
        assert r.json() == {"token": None, "required": False, "expires_in": 0}
        assert (await http.get("/api/auth/check")).json() == {"valid": True, "required": False}

        r = await http.put("/api/settings/security", json={"new_password": "senha-forte-123"})
        assert r.status_code == 200
        body = r.json()
        assert body["ok"] is True
        assert body["settings"]["security"]["password_enabled"] is True
        assert "senha-forte-123" not in r.text
        stored = app.config.settings.security.password_hash
        assert stored.startswith("pbkdf2_sha256$")
        saved = (app.config.path).read_text(encoding="utf-8")
        assert "senha-forte-123" not in saved and stored in saved

        info = (await http.get("/api/public")).json()
        assert info["password_required"] is True
        assert "password_hash" not in info

        assert (await http.get("/api/auth/check")).json() == {"valid": False, "required": True}
        assert (await http.get("/api/auth/check", headers={"Authorization": "Bearer lixo"})).json()["valid"] is False
        assert (await http.get("/api/auth/check", headers={"Authorization": "Basic xyz"})).json()["valid"] is False

        r = await http.post("/api/auth", json={"password": "errada"})
        assert r.status_code == 401
        assert r.json()["detail"] == "Senha incorreta."

        r = await http.post("/api/auth", json={"password": "senha-forte-123"})
        assert r.status_code == 200
        body = r.json()
        assert body["required"] is True
        assert body["expires_in"] == 12 * 3600
        token = body["token"]
        assert token and "." in token

        r = await http.get("/api/auth/check", headers={"Authorization": f"Bearer {token}"})
        assert r.json() == {"valid": True, "required": True}

        # o painel administrativo local continua acessível sem token (acesso é por loopback)
        assert (await http.get("/api/status")).status_code == 200

        # remover a senha invalida tokens e libera o acesso
        r = await http.put("/api/settings/security", json={"remove_password": True})
        assert r.status_code == 200
        assert r.json()["settings"]["security"]["password_enabled"] is False
        assert app.config.settings.security.password_hash == ""
        assert (await http.get("/api/public")).json()["password_required"] is False
        assert (await http.get("/api/auth/check", headers={"Authorization": f"Bearer {token}"})).json() == {
            "valid": True,
            "required": False,
        }
        assert (await http.post("/api/auth", json={"password": "x"})).json()["required"] is False


async def test_password_change_invalidates_previous_tokens(app):
    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{app.port}") as http:
        await http.put("/api/settings/security", json={"new_password": "primeira-senha"})
        old_token = (await http.post("/api/auth", json={"password": "primeira-senha"})).json()["token"]
        assert (await http.get("/api/auth/check", headers={"Authorization": f"Bearer {old_token}"})).json()["valid"] is True

        r = await http.put("/api/settings/security", json={"new_password": "segunda-senha"})
        assert r.status_code == 200
        assert (await http.get("/api/auth/check", headers={"Authorization": f"Bearer {old_token}"})).json()["valid"] is False
        assert (await http.post("/api/auth", json={"password": "primeira-senha"})).status_code == 401
        new_token = (await http.post("/api/auth", json={"password": "segunda-senha"})).json()["token"]
        assert (await http.get("/api/auth/check", headers={"Authorization": f"Bearer {new_token}"})).json()["valid"] is True


async def test_login_rate_limit_and_reset_on_password_change(app):
    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{app.port}") as http:
        r = await http.put(
            "/api/settings/security", json={"new_password": "senha-certa", "auth_attempts_per_minute": 3}
        )
        assert r.status_code == 200
        for _ in range(3):
            r = await http.post("/api/auth", json={"password": "errada"})
            assert r.status_code == 401
        r = await http.post("/api/auth", json={"password": "senha-certa"})
        assert r.status_code == 429  # bloqueado mesmo com a senha correta
        assert "Muitas tentativas" in r.json()["detail"]
        assert int(r.headers["retry-after"]) >= 1

        # alterar a senha zera o limitador
        r = await http.put("/api/settings/security", json={"new_password": "senha-nova"})
        assert r.status_code == 200
        r = await http.post("/api/auth", json={"password": "senha-nova"})
        assert r.status_code == 200 and r.json()["token"]


async def test_security_settings_validation_and_limits(app):
    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{app.port}") as http:
        for payload in (
            {"new_password": "abc"},
            {"new_password": "    "},
            {"new_password": "x" * 129},
            {"new_password": ""},
            {"max_clients": 0},
            {"max_clients": 65},
            {"session_ttl_hours": 0},
            {"session_ttl_hours": 169},
            {"auth_attempts_per_minute": 0},
            {"auth_attempts_per_minute": 61},
        ):
            r = await http.put("/api/settings/security", json=payload)
            assert r.status_code == 422, payload

        r = await http.put(
            "/api/settings/security",
            json={"max_clients": 5, "session_ttl_hours": 24, "auth_attempts_per_minute": 10},
        )
        assert r.status_code == 200
        settings = r.json()["settings"]["security"]
        assert (settings["max_clients"], settings["session_ttl_hours"], settings["auth_attempts_per_minute"]) == (
            5,
            24,
            10,
        )
        assert settings["password_enabled"] is False
        assert (await http.get("/api/public")).json()["max_clients"] == 5
        assert app.tokens.ttl_seconds == 24 * 3600
        token = app.tokens.issue()
        # novo TTL passa a valer para os tokens emitidos
        import base64

        body = token.split(".")[0]
        payload = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        import time as _time

        assert payload["exp"] - int(_time.time()) == pytest.approx(24 * 3600, abs=5)


# --------------------------------------------------------------------------- erros e limites
async def test_admin_disconnect_unknown_client_returns_404(app):
    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{app.port}") as http:
        r = await http.post("/api/clients/naoexiste/disconnect")
        assert r.status_code == 404
        assert "não encontrado" in r.json()["detail"].lower()
        r = await http.post("/api/clients/" + "a" * 100 + "/disconnect")
        assert r.status_code == 404


async def test_api_rejects_oversized_request_body(app):
    async with _client(app) as client:
        big = b"{" + b" " * (128 * 1024) + b"}"
        r = await client.post("/api/stream/start", content=big, headers={"content-type": "application/json"})
        assert r.status_code == 413
        assert r.json()["detail"] == "Requisição muito grande."
        assert r.headers["cache-control"] == "no-store"
        assert r.headers["content-security-policy"] == CSP


async def test_malformed_json_returns_422_without_crashing(app):
    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{app.port}") as http:
        r = await http.post("/api/stream/start", content=b"{isso nao e json", headers={"content-type": "application/json"})
        assert r.status_code == 422
        r = await http.put("/api/settings/security", json={"max_clients": "muitos"})
        assert r.status_code == 422
        # servidor continua saudável
        assert (await http.get("/api/public")).status_code == 200


async def test_restart_endpoint_keeps_server_available(app):
    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{app.port}") as http:
        old_task = app._server_task  # noqa: SLF001
        r = await http.post("/api/server/restart")
        assert r.status_code == 200 and r.json() == {"ok": True}
        # o reinício é agendado (0,35 s); aguarda concluir e confirma o serviço no ar
        await wait_until(lambda: app._server_task is not old_task and app.server_running, timeout=8)  # noqa: SLF001
        r = None
        for _ in range(40):
            try:
                r = await http.get("/api/public")
                if r.status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            await asyncio.sleep(0.1)
        assert r is not None and r.status_code == 200
        assert (await http.get("/api/status")).status_code == 200
