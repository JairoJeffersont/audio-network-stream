"""Teste de estabilidade (soak) com dois clientes WebRTC reais por 40 segundos.

Marcado com ``slow``: execute com ``pytest -m slow``. Verifica que o fluxo
contínuo de Opus/RTP não derruba sessões, não acumula assinaturas e mantém
o tom e as métricas reais até o fim.
"""

from __future__ import annotations

import asyncio
import time

import psutil
import pytest

from conftest import (
    EXPECTED_RMS_DB,
    LoopbackClient,
    api_client,
    make_controller,
    running,
    wait_until,
)

pytestmark = [pytest.mark.asyncio, pytest.mark.slow]

SOAK_SECONDS = 40.0


async def test_soak_two_clients_40_seconds(tmp_path):
    ctl = make_controller(tmp_path / "soak", stats_interval=0.5, vu_interval=0.1)
    async with running(ctl):
        await ctl.manager.wait_ready()
        assert (await ctl.manager.start_stream())["ok"] is True
        clients = [LoopbackClient(ctl.port, name=f"Soak {i + 1}") for i in range(2)]
        for client in clients:
            await client.connect()
        try:
            await wait_until(lambda: len(ctl.manager.sessions) == 2, timeout=10)
            await wait_until(
                lambda: all(s.state == "connected" for s in ctl.manager.sessions), timeout=10
            )
            assert ctl.hub.subscriber_count == 2

            process = psutil.Process()
            rss_before_mb = process.memory_info().rss / (1024 * 1024)
            received = [0, 0]
            started = time.monotonic()
            next_check = started + 5.0
            snapshots = 0
            while time.monotonic() - started < SOAK_SECONDS:
                await asyncio.sleep(0.25)
                for index, client in enumerate(clients):
                    received[index] += client.drain_frames()
                if time.monotonic() >= next_check:
                    next_check += 5.0
                    async with api_client(ctl) as http:
                        response = await http.get("/api/status")
                        assert response.status_code == 200
                        snap = response.json()
                    assert snap["stream"]["state"] == "live"
                    assert snap["stream"]["clients"] == 2
                    assert all(row["state"] == "connected" for row in snap["clients"])
                    assert ctl.hub.subscriber_count == 2
                    snapshots += 1
            elapsed = time.monotonic() - started
            rss_after_mb = process.memory_info().rss / (1024 * 1024)

            # 50 quadros/s por cliente => ~2000 quadros em 40 s; exige pelo menos 60%
            for index, count in enumerate(received):
                assert count >= 50 * elapsed * 0.6, f"cliente {index} recebeu só {count} quadros"
            assert snapshots >= 6
            assert len(ctl.manager.sessions) == 2
            assert ctl.hub.subscriber_count == 2
            for session in ctl.manager.sessions:
                assert not session.is_closed
                assert session.track.frames_received > 1000
            assert ctl.hub.frames_delivered > 2000
            async with api_client(ctl) as http:
                snap = (await http.get("/api/status")).json()
            for row in snap["clients"]:
                assert row["frames_sent"] > 1000
                assert row["queue_dropped"] < 50  # fila curta com descarte só em picos
                assert row["metrics"]["bitrate_kbps"] is not None
                assert row["metrics"]["updated_at"] > 0

            # o áudio continua sendo o tom de 440 Hz ao final do soak
            await asyncio.sleep(0.3)
            clients[0].drain_frames()
            tone = await clients[0].collect_tone(min_frames=20, max_seconds=6)
            assert tone.freq_hz == pytest.approx(440.0, rel=0.03)
            assert tone.rms_db == pytest.approx(EXPECTED_RMS_DB, abs=1.5)

            # sem crescimento de memória descontrolado (margem folgada; só detecta vazamentos graves)
            growth_mb = rss_after_mb - rss_before_mb
            print(
                f"\n[soak] {elapsed:.1f}s | quadros recebidos={received} | RSS {rss_before_mb:.1f} -> "
                f"{rss_after_mb:.1f} MB (delta {growth_mb:+.1f} MB)"
            )
            assert growth_mb < 150.0

            # conexões seguem saudáveis: ping/pong em ambos
            for index, client in enumerate(clients):
                await client.send({"type": "ping", "t": 9000 + index})
                pong = await client.wait_type("pong", timeout=4)
                assert pong["t"] == 9000 + index
        finally:
            for client in clients:
                await client.close()
        await wait_until(lambda: len(ctl.manager.sessions) == 0, timeout=10)
        await wait_until(lambda: ctl.hub.subscriber_count == 0, timeout=10)
