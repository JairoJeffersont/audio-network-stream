"""Testes de ponta a ponta com WebRTC real.

Sobem o ``AppController`` completo (FastAPI + Uvicorn + aiortc) em uma porta
efêmera e conectam clientes ``aiortc`` reais via WebSocket de sinalização e
``RTCPeerConnection``. O áudio trafega em Opus/RTP/UDP de verdade e é
decodificado no cliente; a única peça substituída é a captura, que gera uma
senoide conhecida de 440 Hz (amplitude 0,5).
"""

from __future__ import annotations

import asyncio
import json
import time

import httpx
import pytest
import websockets

from conftest import (
    EXPECTED_PEAK_DB,
    EXPECTED_RMS_DB,
    TONE_RIGHT_HZ,
    FakeProvider,
    LoopbackClient,
    analyze_stereo_frames,
    api_client,
    make_controller,
    running,
    wait_until,
)

pytestmark = pytest.mark.asyncio


async def _status(ctl, http: httpx.AsyncClient) -> dict:
    response = await http.get("/api/status")
    assert response.status_code == 200
    return response.json()


async def _wait_status(ctl, http: httpx.AsyncClient, predicate, *, timeout: float = 12.0) -> dict:
    deadline = time.monotonic() + timeout
    last: dict | None = None
    while time.monotonic() < deadline:
        last = await _status(ctl, http)
        if predicate(last):
            return last
        await asyncio.sleep(0.1)
    raise TimeoutError(f"condição não satisfeita em /api/status; último snapshot: {json.dumps(last)[:800]}")


async def _wait_sessions(ctl, count: int, *, timeout: float = 10.0) -> None:
    await wait_until(lambda: len(ctl.manager.sessions) == count, timeout=timeout)


# --------------------------------------------------------------------------- áudio real
async def test_client_receives_real_opus_tone_with_real_metrics(live_app):
    ctl = live_app
    async with api_client(ctl) as http:
        client = LoopbackClient(ctl.port, name="Sala 1")
        await client.connect()
        try:
            answer = client.answer
            assert answer is not None
            assert answer["config"]["station_name"] == "Audio Network Stream"
            assert answer["config"]["quality"]["label"] == "Equilibrada"
            assert answer["config"]["quality"]["bitrate_kbps"] == 64
            assert answer["config"]["playback_buffer_ms"] == 80
            assert answer["config"]["streaming"] is True
            session_id = answer["session_id"]

            await _wait_sessions(ctl, 1)
            await wait_until(lambda: ctl.manager.sessions[0].state == "connected", timeout=10)
            assert ctl.hub.subscriber_count == 1
            assert ctl.manager.sessions[0].id == session_id
            assert ctl.manager.sessions[0].name == "Sala 1"

            # --- o cliente recebe a senoide de 440 Hz codificada em Opus
            tone = await client.collect_tone(min_frames=25, max_seconds=6)
            assert tone.frames >= 20  # collect_tone(min_frames=25) descarta os 3 primeiros quadros
            assert tone.freq_hz == pytest.approx(440.0, rel=0.03)
            assert tone.rms_db == pytest.approx(EXPECTED_RMS_DB, abs=1.5)
            assert tone.peak_db == pytest.approx(EXPECTED_PEAK_DB, abs=1.5)
            assert ctl.hub.frames_delivered > 25

            # --- métricas reais no painel (bitrate IP, RTT, perda, jitter)
            snap = await _wait_status(
                ctl,
                http,
                lambda s: len(s["clients"]) == 1
                and s["clients"][0]["metrics"]["bitrate_kbps"] is not None
                and s["clients"][0]["metrics"]["rtt_ms"] is not None
                and s["clients"][0]["metrics"]["loss_percent"] is not None
                and s["clients"][0]["metrics"]["jitter_ms"] is not None,
                timeout=20,
            )
            row = snap["clients"][0]
            assert row["id"] == session_id
            assert row["name"] == "Sala 1"
            assert row["browser"] == "Chrome" and row["os"] == "Linux"
            assert row["device_type"] == "desktop"
            assert row["ip"] == "127.0.0.1"
            assert row["state"] == "connected"
            assert row["frames_sent"] > 20
            assert row["stream_quality"]["label"] == "Equilibrada"
            metrics = row["metrics"]
            assert metrics["bitrate_kbps"] > 20  # perfil de 64 kbps + cabeçalhos IP/SRTP
            assert 0 <= metrics["loss_percent"] < 5
            assert metrics["rtt_ms"] >= 0
            assert metrics["jitter_ms"] >= 0
            assert metrics["quality"] in {"excellent", "good"}
            assert metrics["updated_at"] > 0
            assert snap["stream"]["clients"] == 1
            assert snap["stream"]["state"] == "live"

            # --- mensagens "stats" chegam ao cliente com as mesmas métricas
            stats_msg = await client.wait_type("stats", timeout=6)
            assert stats_msg["session_id"] == session_id
            assert stats_msg["clients"] == 1
            assert "bitrate_kbps" in stats_msg["metrics"]
            assert stats_msg["metrics"]["updated_at"] > 0

            # --- ping/pong e estado de reprodução informado pelo cliente
            await client.send({"type": "ping", "t": 123456})
            pong = await client.wait_type("pong", timeout=4)
            assert pong["t"] == 123456

            await client.send({"type": "state", "playing": True})
            await _wait_status(ctl, http, lambda s: s["clients"][0]["playing"] is True)
            await client.send({"type": "state", "playing": False})
            await _wait_status(ctl, http, lambda s: s["clients"][0]["playing"] is False)
        finally:
            await client.close()

    await _wait_sessions(ctl, 0)
    await wait_until(lambda: ctl.hub.subscriber_count == 0, timeout=6)
    async with api_client(ctl) as http:
        snap = await _status(ctl, http)
        assert snap["clients"] == []
        assert snap["stream"]["clients"] == 0
        assert snap["stream"]["state"] == "live"  # transmissão continua no ar


@pytest.mark.parametrize("profile_key", ["economy", "balanced", "high"])
async def test_each_quality_profile_reaches_the_client(app, profile_key):
    """Confere que o perfil escolhido é realmente aplicado na sessão WebRTC."""
    ctl = app
    expected = {
        "economy": ("Econômica", 32, "mono", 960),
        "balanced": ("Equilibrada", 64, "stereo", 960),
        "high": ("Alta qualidade", 128, "stereo", 960),
    }[profile_key]
    label, kbps, layout, frame_samples = expected
    async with api_client(ctl) as http:
        r = await http.put("/api/settings/quality", json={"profile": profile_key})
        assert r.status_code == 200
        assert r.json()["quality"]["label"] == label
        assert (await http.post("/api/stream/start", json={})).json()["ok"] is True
    client = LoopbackClient(ctl.port, name=f"Perfil {profile_key}")
    await client.connect()
    try:
        assert client.answer["config"]["quality"]["label"] == label
        assert client.answer["config"]["quality"]["bitrate_kbps"] == kbps
        assert client.answer["config"]["quality"]["channels"] == (1 if layout == "mono" else 2)
        answer_sdp = client.answer["sdp"]
        if layout == "stereo":
            assert "a=fmtp:" in answer_sdp and "stereo=1;sprop-stereo=1" in answer_sdp
        else:
            assert "stereo=1" not in answer_sdp and "sprop-stereo=1" not in answer_sdp
        session = ctl.manager.sessions[0]
        assert session.opus_settings.bitrate_bps == kbps * 1000
        assert session.opus_settings.layout == layout
        assert session.opus_settings.frame_samples == frame_samples
        frame = await client.next_frame(timeout=6)
        assert frame.samples == frame_samples
        assert session.opus_settings.channels == (1 if layout == "mono" else 2)
        # três quadros consecutivos provam que o fluxo continua fluindo
        for _ in range(2):
            frame = await client.next_frame(timeout=4)
            assert frame.samples == frame_samples
    finally:
        await client.close()


async def test_stereo_profile_preserves_distinct_left_and_right_channels(tmp_path):
    """Regressão: o canal direito não pode ser descartado/mixado no caminho WebRTC."""
    provider = FakeProvider(right_freq=TONE_RIGHT_HZ)
    ctl = make_controller(
        tmp_path / "stereo",
        providers=[provider],
        device_poll_interval=1.5,
        stats_interval=0.5,
        vu_interval=0.1,
        network_poll_interval=2.0,
    )
    async with running(ctl):
        async with api_client(ctl) as http:
            response = await http.post("/api/stream/start", json={})
            assert response.status_code == 200 and response.json()["ok"] is True
        client = LoopbackClient(ctl.port, name="Estéreo real")
        await client.connect()
        try:
            assert client.answer is not None
            assert client.answer["config"]["quality"]["channels"] == 2
            assert "stereo=1;sprop-stereo=1" in client.answer["sdp"]
            # a captura foi aberta em estéreo (2 canais)
            assert provider.opened[-1][2] == 2
            frames = await client.collect_frames(60, timeout=10)
            left, right = analyze_stereo_frames(frames)
            assert left.freq_hz == pytest.approx(440.0, rel=0.06)
            assert right.freq_hz == pytest.approx(TONE_RIGHT_HZ, rel=0.06)
            assert abs(left.freq_hz - right.freq_hz) > 400
            assert left.rms_db == pytest.approx(EXPECTED_RMS_DB, abs=1.5)
            assert right.rms_db == pytest.approx(EXPECTED_RMS_DB, abs=1.5)
        finally:
            await client.close()


# --------------------------------------------------------------------------- múltiplos clientes
async def test_multiple_clients_are_independent_and_stream_pause_resume(live_app):
    ctl = live_app
    clients = [LoopbackClient(ctl.port, name=f"Cliente {i + 1}") for i in range(3)]
    for client in clients:
        await client.connect()
    try:
        await _wait_sessions(ctl, 3)
        assert ctl.hub.subscriber_count == 3
        await wait_until(lambda: all(s.state == "connected" for s in ctl.manager.sessions), timeout=10)
        # cada sessão tem o próprio id e a própria assinatura
        ids = {s.id for s in ctl.manager.sessions}
        assert len(ids) == 3

        total_received = 0
        for client in clients:
            client.drain_frames()
            received = 0
            for _ in range(8):
                frame = await client.next_frame(timeout=6)
                assert frame.samples == 960
                received += 1
            total_received += received
        assert total_received == 24

        # --- desconectar um cliente não afeta os demais
        await clients[1].close()
        await _wait_sessions(ctl, 2)
        await wait_until(lambda: ctl.hub.subscriber_count == 2, timeout=6)
        for index in (0, 2):
            clients[index].drain_frames()
            await clients[index].next_frame(timeout=6)

        # --- parar a transmissão: sessões ficam em espera, sem áudio
        async with api_client(ctl) as http:
            r = await http.post("/api/stream/stop", json={})
            assert r.status_code == 200
            assert r.json()["stream"]["state"] == "stopped"
            assert len(ctl.manager.sessions) == 2  # ninguém foi desconectado
        for index in (0, 2):
            msg = await clients[index].wait_type("stream_state", timeout=5)
            assert msg["streaming"] is False and msg["state"] == "stopped"
        await asyncio.sleep(0.4)
        for index in (0, 2):
            clients[index].drain_frames()
        await asyncio.sleep(0.5)
        for index in (0, 2):
            assert clients[index].frames.empty(), "não deveria chegar áudio com a transmissão parada"
        assert ctl.manager.streaming is False
        assert ctl.hub.subscriber_count == 2  # assinaturas seguem vivas, em espera

        # --- retomar: os clientes existentes voltam a receber sem reconectar
        async with api_client(ctl) as http:
            r = await http.post("/api/stream/start", json={})
            assert r.status_code == 200 and r.json()["ok"] is True
        for index in (0, 2):
            msg = await clients[index].wait_type("stream_state", timeout=5)
            assert msg["streaming"] is True and msg["state"] == "live"
            tone = await clients[index].collect_tone(min_frames=15, max_seconds=6)
            assert tone.freq_hz == pytest.approx(440.0, rel=0.04)
            assert tone.rms_db == pytest.approx(EXPECTED_RMS_DB, abs=1.5)

        async with api_client(ctl) as http:
            snap = await _status(ctl, http)
            assert snap["stream"]["clients"] == 2
            by_name = {row["name"]: row for row in snap["clients"]}
            assert set(by_name) == {"Cliente 1", "Cliente 3"}
    finally:
        for client in clients:
            await client.close()

    await _wait_sessions(ctl, 0)
    await wait_until(lambda: ctl.hub.subscriber_count == 0, timeout=6)


async def test_admin_disconnects_only_the_selected_client(live_app):
    ctl = live_app
    target = LoopbackClient(ctl.port, name="Alvo")
    other = LoopbackClient(ctl.port, name="Restante")
    await target.connect()
    await other.connect()
    try:
        await _wait_sessions(ctl, 2)
        async with api_client(ctl) as http:
            snap = await _wait_status(ctl, http, lambda s: len(s["clients"]) == 2)
            target_id = next(row["id"] for row in snap["clients"] if row["name"] == "Alvo")
            other_id = next(row["id"] for row in snap["clients"] if row["name"] == "Restante")
            assert target_id != other_id
            r = await http.post(f"/api/clients/{target_id}/disconnect")
            assert r.status_code == 200
            assert r.json()["ok"] is True
            # o id não existe mais
            assert (await http.post(f"/api/clients/{target_id}/disconnect")).status_code == 404

        message = await target.wait_type("disconnected", timeout=6)
        assert message["code"] == "removed"
        assert "transmissor" in message["reason"]
        assert await target.wait_closed(timeout=6) == 4001

        await _wait_sessions(ctl, 1)
        assert ctl.manager.sessions[0].id == other_id
        assert ctl.hub.subscriber_count == 1
        # o outro cliente continua ouvindo normalmente
        other.drain_frames()
        frames = [await other.next_frame(timeout=6) for _ in range(5)]
        assert all(frame.samples == 960 for frame in frames)
        async with api_client(ctl) as http:
            snap = await _status(ctl, http)
            assert [row["name"] for row in snap["clients"]] == ["Restante"]
    finally:
        await target.close()
        await other.close()
    await _wait_sessions(ctl, 0)


# --------------------------------------------------------------------------- qualidade
async def test_quality_change_closes_sessions_with_4010_and_new_profile_applies(live_app):
    ctl = live_app
    client = LoopbackClient(ctl.port, name="Antes da troca")
    await client.connect()
    try:
        await _wait_sessions(ctl, 1)
        assert client.answer["config"]["quality"]["bitrate_kbps"] == 64
        await client.next_frame(timeout=6)
        async with api_client(ctl) as http:
            r = await http.put("/api/settings/quality", json={"profile": "high"})
            assert r.status_code == 200
            body = r.json()
            assert body["ok"] is True
            assert body["closed_sessions"] == 1
            assert body["reconfigured"] is True
            assert body["quality"]["label"] == "Alta qualidade"
            assert body["stream"]["streaming"] is True
            assert body["stream"]["state"] == "live"

        disconnected = await client.wait_type("disconnected", timeout=6)
        assert disconnected["code"] == "settings_changed"
        assert "qualidade" in disconnected["reason"].lower()
        assert await client.wait_closed(timeout=6) == 4010
    finally:
        await client.close()

    await _wait_sessions(ctl, 0)
    await wait_until(lambda: ctl.hub.subscriber_count == 0, timeout=6)
    # a transmissão continua no ar com o novo perfil e aceita novas conexões
    async with api_client(ctl) as http:
        snap = await _status(ctl, http)
        assert snap["stream"]["state"] == "live"
        assert snap["stream"]["quality"]["bitrate_kbps"] == 128

    second = LoopbackClient(ctl.port, name="Depois da troca")
    await second.connect()
    try:
        assert second.answer["config"]["quality"]["label"] == "Alta qualidade"
        assert second.answer["config"]["quality"]["bitrate_kbps"] == 128
        tone = await second.collect_tone(min_frames=15, max_seconds=6)
        assert tone.freq_hz == pytest.approx(440.0, rel=0.03)
        assert tone.rms_db == pytest.approx(EXPECTED_RMS_DB, abs=1.5)
    finally:
        await second.close()
    await _wait_sessions(ctl, 0)


# --------------------------------------------------------------------------- limites e rejeições
async def test_client_limit_reached_and_slot_reuse(live_app):
    ctl = live_app
    async with api_client(ctl) as http:
        r = await http.put("/api/settings/security", json={"max_clients": 2})
        assert r.status_code == 200
        assert r.json()["settings"]["security"]["max_clients"] == 2
    first = LoopbackClient(ctl.port, name="Primeiro")
    second = LoopbackClient(ctl.port, name="Segundo")
    await first.connect()
    await second.connect()
    third = LoopbackClient(ctl.port, name="Terceiro")
    fourth = LoopbackClient(ctl.port, name="Quarto")
    try:
        await _wait_sessions(ctl, 2)
        # terceiro cliente: rejeitado com 4003 limit_reached, sem afetar os dois ativos
        await third.open_ws()
        error = await third.wait_type("error", timeout=4)
        assert error["code"] == "limit_reached"
        assert "2" in error["message"]
        assert await third.wait_closed(timeout=4) == 4003
        await third.close(send_bye=False)

        for client in (first, second):
            client.drain_frames()
            await client.next_frame(timeout=6)
        async with api_client(ctl) as http:
            snap = await _wait_status(ctl, http, lambda s: s["clients"] and len(s["clients"]) == 2)
            assert {row["name"] for row in snap["clients"]} == {"Primeiro", "Segundo"}

        # liberar um lugar permite nova conexão
        await first.close()
        await _wait_sessions(ctl, 1)
        await fourth.connect()
        await _wait_sessions(ctl, 2)
        frame = await fourth.next_frame(timeout=6)
        assert frame.samples == 960
    finally:
        await first.close()
        await second.close()
        await third.close(send_bye=False)
        await fourth.close()
    await _wait_sessions(ctl, 0)


async def test_pending_signaling_busy_rejection(live_app):
    ctl = live_app
    ctl.manager.max_pending_signaling = 1
    holding = LoopbackClient(ctl.port, name="Segurando vaga")
    overflow = LoopbackClient(ctl.port, name="Excedente")
    try:
        await holding.open_ws()  # conecta e não envia oferta: ocupa a vaga pendente
        await wait_until(lambda: ctl.manager._pending == 1, timeout=4)  # noqa: SLF001
        await overflow.open_ws()
        error = await overflow.wait_type("error", timeout=4)
        assert error["code"] == "busy"
        assert await overflow.wait_closed(timeout=4) == 4029
    finally:
        await overflow.close(send_bye=False)
        await holding.close(send_bye=False)
    await wait_until(lambda: ctl.manager._pending == 0, timeout=6)  # noqa: SLF001
    assert len(ctl.manager.sessions) == 0
    ctl.manager.max_pending_signaling = 8


async def test_signaling_rejected_when_stream_stopped_and_for_bad_offers(app):
    ctl = app
    # transmissão parada: 4004 stream_stopped
    early = LoopbackClient(ctl.port, name="Cedo demais")
    await early.open_ws()
    error = await early.wait_type("error", timeout=4)
    assert error["code"] == "stream_stopped"
    assert await early.wait_closed(timeout=4) == 4004
    await early.close(send_bye=False)

    assert (await ctl.manager.start_stream())["ok"] is True

    # oferta vazia / mensagem que não é oferta: 4400 bad_offer
    bad = LoopbackClient(ctl.port, name="Oferta vazia")
    await bad.open_ws()
    await bad.send({"type": "offer", "sdp": "   "})
    error = await bad.wait_type("error", timeout=4)
    assert error["code"] == "bad_offer"
    assert await bad.wait_closed(timeout=4) == 4400
    await bad.close(send_bye=False)

    # JSON inválido
    garbage = LoopbackClient(ctl.port, name="Lixo")
    await garbage.open_ws()
    await garbage.ws.send("isto não é json")
    error = await garbage.wait_type("error", timeout=4)
    assert error["code"] == "bad_offer"
    assert await garbage.wait_closed(timeout=4) == 4400
    await garbage.close(send_bye=False)

    # SDP sintaticamente inválido: falha na negociação e fecha com 4400
    bogus = LoopbackClient(ctl.port, name="SDP inválido")
    await bogus.open_ws()
    await bogus.send({"type": "offer", "sdp": "v=0\r\nisto não é um SDP válido\r\n"})
    assert await bogus.wait_closed(timeout=10) == 4400
    await bogus.close(send_bye=False)

    await wait_until(lambda: ctl.manager._pending == 0, timeout=6)  # noqa: SLF001
    assert len(ctl.manager.sessions) == 0
    assert ctl.hub.subscriber_count == 0
    # o servidor continua saudável e aceita um cliente legítimo
    good = LoopbackClient(ctl.port, name="Legítimo")
    await good.connect()
    try:
        await _wait_sessions(ctl, 1)
        assert (await good.next_frame(timeout=6)).samples == 960
    finally:
        await good.close()
    await _wait_sessions(ctl, 0)


# --------------------------------------------------------------------------- senha
async def test_password_protects_signaling_and_change_disconnects_clients(app):
    ctl = app
    assert (await ctl.manager.start_stream())["ok"] is True
    async with api_client(ctl) as http:
        r = await http.put("/api/settings/security", json={"new_password": "segredo-e2e"})
        assert r.status_code == 200

    # sem token
    anon = LoopbackClient(ctl.port, name="Sem token")
    await anon.open_ws()
    error = await anon.wait_type("error", timeout=4)
    assert error["code"] == "auth_required"
    assert await anon.wait_closed(timeout=4) == 4401
    await anon.close(send_bye=False)

    # token inválido
    bogus = LoopbackClient(ctl.port, name="Token inválido", token="invalido.token")
    await bogus.open_ws()
    error = await bogus.wait_type("error", timeout=4)
    assert error["code"] == "auth_required"
    assert await bogus.wait_closed(timeout=4) == 4401
    await bogus.close(send_bye=False)

    # token real obtido em /api/auth
    async with api_client(ctl) as http:
        r = await http.post("/api/auth", json={"password": "segredo-e2e"})
        assert r.status_code == 200
        token = r.json()["token"]
        assert token

    authorized = LoopbackClient(ctl.port, name="Autorizado", token=token)
    await authorized.connect()
    try:
        await _wait_sessions(ctl, 1)
        assert (await authorized.next_frame(timeout=6)).samples == 960
        # trocar a senha encerra a sessão existente com código auth_changed / 4401
        async with api_client(ctl) as http:
            r = await http.put("/api/settings/security", json={"new_password": "outra-senha-e2e"})
            assert r.status_code == 200
        disconnected = await authorized.wait_type("disconnected", timeout=6)
        assert disconnected["code"] == "auth_changed"
        assert await authorized.wait_closed(timeout=6) == 4401
    finally:
        await authorized.close(send_bye=False)
    await _wait_sessions(ctl, 0)
    await wait_until(lambda: ctl.hub.subscriber_count == 0, timeout=6)

    # o token antigo deixou de valer (segredo rotacionado)
    stale = LoopbackClient(ctl.port, name="Token antigo", token=token)
    await stale.open_ws()
    error = await stale.wait_type("error", timeout=4)
    assert error["code"] == "auth_required"
    assert await stale.wait_closed(timeout=4) == 4401
    await stale.close(send_bye=False)

    # remover a senha volta a aceitar conexões sem token
    async with api_client(ctl) as http:
        r = await http.put("/api/settings/security", json={"remove_password": True})
        assert r.status_code == 200
    open_client = LoopbackClient(ctl.port, name="Sem senha")
    await open_client.connect()
    try:
        await _wait_sessions(ctl, 1)
        assert (await open_client.next_frame(timeout=6)).samples == 960
    finally:
        await open_client.close()
    await _wait_sessions(ctl, 0)


# --------------------------------------------------------------------------- painel em tempo real
async def test_admin_websocket_snapshot_and_realtime_events(live_app):
    ctl = live_app
    admin = await websockets.connect(
        f"ws://127.0.0.1:{ctl.port}/ws/admin", max_size=4 * 1024 * 1024, open_timeout=5
    )
    client = LoopbackClient(ctl.port, name="Cliente do painel")
    try:
        first = json.loads(await asyncio.wait_for(admin.recv(), timeout=5))
        assert first["type"] == "snapshot"
        assert first["stream"]["state"] == "live"
        assert first["devices"] and first["devices"][0]["id"] == "pulse:fake.monitor"
        assert "rms_db" in first["vu"] and "peak_db" in first["vu"]
        assert "settings" in first and "network" in first
        assert "password_hash" not in json.dumps(first["settings"])

        await client.connect()
        seen: dict[str, dict] = {}
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            message = json.loads(await asyncio.wait_for(admin.recv(), timeout=5))
            seen[message["type"]] = message
            clients_msg = seen.get("clients")
            if (
                "vu" in seen
                and "status" in seen
                and clients_msg is not None
                and clients_msg["count"] == 1
                and clients_msg["clients"][0]["state"] == "connected"
            ):
                break
        assert "vu" in seen and "status" in seen
        assert seen["status"]["stream"]["state"] == "live"
        assert seen["status"]["stream"]["clients"] == 1
        row = seen["clients"]["clients"][0]
        assert row["name"] == "Cliente do painel"
        assert row["ip"] == "127.0.0.1"
        assert row["state"] == "connected"
        assert "metrics" in row and "frames_sent" in row

        # o VU enviado pelo WebSocket traz o nível real do tom capturado
        vu_real = None
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            message = json.loads(await asyncio.wait_for(admin.recv(), timeout=5))
            if message["type"] == "vu" and message["active"] and not message["silent"]:
                vu_real = message
                break
        assert vu_real is not None
        assert vu_real["rms_db"][0] == pytest.approx(EXPECTED_RMS_DB, abs=0.5)
        assert vu_real["peak_db"][0] == pytest.approx(EXPECTED_PEAK_DB, abs=0.5)

        # métricas reais aparecem no evento "clients" após a coleta periódica
        metrics_seen = False
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            message = json.loads(await asyncio.wait_for(admin.recv(), timeout=5))
            if (
                message["type"] == "clients"
                and message["clients"]
                and message["clients"][0]["metrics"]["bitrate_kbps"] is not None
            ):
                metrics_seen = True
                assert message["clients"][0]["metrics"]["updated_at"] > 0
                break
        assert metrics_seen

        await client.close()
        # após a saída do cliente, o painel recebe count 0
        left = False
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            message = json.loads(await asyncio.wait_for(admin.recv(), timeout=5))
            if message["type"] == "clients" and message["count"] == 0:
                left = True
                break
        assert left
    finally:
        await client.close()
        await admin.close()


async def test_admin_websocket_and_admin_page_are_forbidden_from_lan(live_app):
    """Acessando pelo IP da LAN (não-loopback), painel e /ws/admin são bloqueados."""
    ctl = live_app
    snapshot = ctl.network
    if snapshot is None or snapshot.url is None:
        pytest.skip("máquina sem interface de rede utilizável")
    lan_ip = snapshot.url.split("://", 1)[1].rsplit(":", 1)[0]
    if lan_ip.startswith("127."):
        pytest.skip("apenas loopback disponível")

    async with httpx.AsyncClient(base_url=f"http://{lan_ip}:{ctl.port}", timeout=5) as lan_http:
        r = await lan_http.get("/admin")
        assert r.status_code == 403
        r = await lan_http.get("/api/status")
        assert r.status_code == 403
        r = await lan_http.get("/api/public")
        assert r.status_code == 200
        r = await lan_http.get("/client")
        assert r.status_code == 200
        # o cliente web (página do cliente) é acessível pela LAN
        r = await lan_http.get("/sw.js")
        assert r.status_code == 200

    admin_ws = await websockets.connect(f"ws://{lan_ip}:{ctl.port}/ws/admin", open_timeout=5)
    try:
        message = json.loads(await asyncio.wait_for(admin_ws.recv(), timeout=4))
        assert message["type"] == "error" and message["code"] == "forbidden"
        with pytest.raises(websockets.exceptions.ConnectionClosed) as excinfo:
            await asyncio.wait_for(admin_ws.recv(), timeout=4)
        assert excinfo.value.rcvd.code == 4403
    finally:
        await admin_ws.close()

    # a sinalização de clientes funciona pela LAN (sem token, pois não há senha)
    lan_client = LoopbackClient(ctl.port, name="Cliente LAN", host=lan_ip)
    await lan_client.connect()
    try:
        await _wait_sessions(ctl, 1)
        assert ctl.manager.sessions[0].ip == lan_ip
        tone = await lan_client.collect_tone(min_frames=15, max_seconds=6)
        assert tone.freq_hz == pytest.approx(440.0, rel=0.04)
    finally:
        await lan_client.close()
    await _wait_sessions(ctl, 0)
