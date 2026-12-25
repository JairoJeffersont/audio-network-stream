"""Teste de interface real: Playwright + Google Chrome (headless) contra o servidor real.

Requer o Google Chrome instalado (``/usr/bin/google-chrome``) e o Playwright.
Execute com ``pytest -m browser``. As capturas de tela usadas na documentação
são gravadas em ``docs/screenshots/``.
"""

from __future__ import annotations

import asyncio
import re
import shutil
from pathlib import Path

import pytest

from conftest import PROJECT_ROOT, TONE_RIGHT_HZ, FakeProvider, api_client, make_controller, running

pytestmark = pytest.mark.browser

CHROME_CANDIDATES = (
    "/usr/bin/google-chrome",
    "/usr/bin/google-chrome-stable",
    "/opt/google/chrome/google-chrome",
)
SHOTS_DIR = PROJECT_ROOT / "docs" / "screenshots"

CHROME_ARGS = [
    "--no-sandbox",
    "--autoplay-policy=no-user-gesture-required",
    # testes em 127.0.0.1: evita que o Chrome esconda os IPs locais via mDNS
    "--disable-features=WebRtcHideLocalIpsWithMdns",
]


def _find_chrome() -> str | None:
    for candidate in CHROME_CANDIDATES:
        if Path(candidate).is_file():
            return candidate
    return shutil.which("google-chrome") or shutil.which("google-chrome-stable")


def _require_chrome() -> tuple[object, str]:
    chrome = _find_chrome()
    if chrome is None:
        pytest.skip("Google Chrome não encontrado (procurei em /usr/bin e /opt/google/chrome)")
    try:
        from playwright.async_api import async_playwright  # noqa: PLC0415
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"Playwright indisponível: {exc}")
    return async_playwright, chrome


async def _wait_text(page, selector: str, expected: str, *, timeout: int = 15000) -> str:
    """Aguarda o elemento conter o texto esperado e devolve o texto completo."""
    from playwright.async_api import expect  # noqa: PLC0415

    locator = page.locator(selector)
    await expect(locator).to_contain_text(expected, timeout=timeout)
    return (await locator.inner_text()).strip()


async def _wait_status_title(page, expected: str, *, timeout: int = 15000) -> None:
    from playwright.async_api import expect  # noqa: PLC0415

    await expect(page.locator("#status-title")).to_have_text(expected, timeout=timeout)


def _parse_br_number(text: str) -> float:
    match = re.search(r"-?\d+(?:[.,]\d+)?", text)
    assert match, f"nenhum número em {text!r}"
    return float(match.group(0).replace(",", "."))


async def test_real_chrome_admin_and_client_end_to_end(tmp_path: Path):
    async_playwright, chrome_path = _require_chrome()
    SHOTS_DIR.mkdir(parents=True, exist_ok=True)
    console_problems: list[str] = []
    unexpected_401 = 0

    controller = make_controller(
        tmp_path / "browser",
        device_poll_interval=1.5,
        stats_interval=0.5,
        vu_interval=0.1,
        network_poll_interval=2.0,
    )
    async with running(controller):
        ctl = controller
        await ctl.manager.wait_ready()
        base = f"http://127.0.0.1:{ctl.port}"
        async with api_client(ctl) as http:
            response = await http.post("/api/stream/start", json={})
            assert response.status_code == 200 and response.json()["ok"] is True

        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(
                executable_path=chrome_path, headless=True, args=CHROME_ARGS
            )
            try:
                # ------------------------------------------------------------ painel admin
                admin_ctx = await browser.new_context(
                    viewport={"width": 1440, "height": 1000}, color_scheme="dark"
                )
                admin = await admin_ctx.new_page()
                admin.set_default_timeout(15000)

                def on_admin_console(message) -> None:
                    if message.type in ("error", "warning"):
                        console_problems.append(f"[admin:{message.type}] {message.text}")

                admin.on("console", on_admin_console)
                admin.on("pageerror", lambda err: console_problems.append(f"[admin:pageerror] {err}"))

                response = await admin.goto(f"{base}/admin", wait_until="networkidle")
                assert response is not None and response.status == 200
                assert await admin.title() == "Painel — Audio Network Stream"
                await _wait_text(admin, "#stream-state-badge", "No ar")
                await _wait_text(admin, "#stream-state-text", "No ar")
                await _wait_text(admin, "#hero-subtitle", "Transmitindo em Equilibrada (64 kbps, estéreo, 20 ms)")
                await _wait_text(admin, "#hero-subtitle", "para 0 ouvintes")
                await _wait_text(admin, "#clients-count", "0")
                await _wait_text(admin, "#clients-limit-badge", "Limite: 16")
                assert (await admin.locator("#hero-title").inner_text()).strip() == "Audio Network Stream"
                # VU do painel está recebendo o tom real capturado (mesmo com 0 ouvintes)
                await admin.wait_for_function(
                    """() => {
                        const el = document.querySelector('#vu-cover-l');
                        return el && parseFloat(el.style.width) > 5;
                    }""",
                    timeout=8000,
                )
                vu_admin = await admin.locator("#vu-rms").inner_text()
                assert -9.8 <= _parse_br_number(vu_admin) <= -8.2, vu_admin
                await admin.screenshot(path=str(SHOTS_DIR / "admin-dark.png"), full_page=True)

                # tema claro
                await admin.locator("[data-theme-toggle]").first.click()
                await admin.wait_for_function(
                    "() => document.documentElement.dataset.theme === 'light'", timeout=4000
                )
                await admin.wait_for_timeout(250)
                await admin.screenshot(path=str(SHOTS_DIR / "admin-light.png"), full_page=True)
                await admin.locator("[data-theme-toggle]").first.click()
                await admin.wait_for_function(
                    "() => document.documentElement.dataset.theme !== 'light'", timeout=4000
                )

                # responsivo (390 px)
                await admin.set_viewport_size({"width": 390, "height": 844})
                await admin.wait_for_timeout(450)
                overflow = await admin.evaluate(
                    "() => document.documentElement.scrollWidth - window.innerWidth"
                )
                assert overflow <= 2, f"painel admin com rolagem horizontal no mobile: {overflow}px"
                await admin.screenshot(path=str(SHOTS_DIR / "admin-mobile.png"), full_page=True)
                await admin.set_viewport_size({"width": 1440, "height": 1000})
                await admin.wait_for_timeout(300)

                # ------------------------------------------------------------ cliente
                client_ctx = await browser.new_context(
                    viewport={"width": 1100, "height": 1000}, color_scheme="dark"
                )
                client = await client_ctx.new_page()
                client.set_default_timeout(15000)

                def on_client_console(message) -> None:
                    nonlocal unexpected_401
                    if message.type in ("error", "warning"):
                        text = message.text
                        if "401" in text:
                            unexpected_401 += 1
                            return
                        console_problems.append(f"[client:{message.type}] {text}")

                client.on("console", on_client_console)
                client.on("pageerror", lambda err: console_problems.append(f"[client:pageerror] {err}"))

                response = await client.goto(f"{base}/client", wait_until="networkidle")
                assert response is not None and response.status == 200
                assert await client.title() == "Ouvir — Audio Network Stream"
                await _wait_status_title(client, "Pronto para ouvir")
                await _wait_text(client, "#live-badge", "No ar")
                await _wait_text(client, "#station-title", "Audio Network Stream")
                await client.screenshot(path=str(SHOTS_DIR / "client-idle.png"), full_page=True)

                # clicar em "Ouvir" inicia a reprodução WebRTC real
                await client.locator("#btn-play").click()
                await _wait_status_title(client, "Reproduzindo ao vivo", timeout=20000)
                await _wait_text(client, "#live-badge", "Ao vivo")

                # métricas reais preenchidas (RTT, bitrate, perda, jitter, qualidade)
                await client.wait_for_function(
                    """() => {
                        const rtt = document.querySelector('#metric-rtt')?.textContent || '';
                        const bit = document.querySelector('#metric-bitrate')?.textContent || '';
                        const q = document.querySelector('#conn-quality')?.textContent || '';
                        return /\\d/.test(rtt) && /kbps/.test(bit) && q.trim() === 'Excelente';
                    }""",
                    timeout=20000,
                )
                await _wait_text(client, "#metric-loss", "%")
                await _wait_text(client, "#metric-jitter", "ms")
                rtt_ms = _parse_br_number(await client.locator("#metric-rtt").inner_text())
                bitrate_kbps = _parse_br_number(await client.locator("#metric-bitrate").inner_text())
                loss_text = (await client.locator("#metric-loss").inner_text()).strip()
                jitter_ms = _parse_br_number(await client.locator("#metric-jitter").inner_text())
                assert rtt_ms >= 0
                assert bitrate_kbps > 20, f"bitrate inesperado: {bitrate_kbps}"
                assert loss_text in {"0,0%", "0,0 %"} or loss_text.startswith("0")
                assert jitter_ms >= 0
                await _wait_text(client, "#chip-quality", "Equilibrada · 64 kbps · estéreo")
                await _wait_text(client, "#conn-quality", "Excelente")
                # o <audio> está recebendo uma faixa de áudio viva do WebRTC
                audio_state = await client.evaluate(
                    """() => {
                        const el = document.querySelector('#audio');
                        const tracks = el.srcObject ? el.srcObject.getAudioTracks() : [];
                        return {paused: el.paused, tracks: tracks.map(t => t.kind + ':' + t.readyState), muted: el.muted};
                    }"""
                )
                assert audio_state["paused"] is False, audio_state
                assert audio_state["tracks"] == ["audio:live"], audio_state
                assert audio_state["muted"] is False

                # VU Meter real (RMS/pico/coberturas) reagindo ao tom de 440 Hz
                await client.wait_for_function(
                    """() => {
                        const el = document.querySelector('#vu-cover-l');
                        const rms = parseFloat((document.querySelector('#vu-rms')?.textContent || '').replace(',', '.'));
                        return el && parseFloat(el.style.width) > 5 && rms < -6 && rms > -14;
                    }""",
                    timeout=10000,
                )
                vu_rms = _parse_br_number(await client.locator("#vu-rms").inner_text())
                vu_peak = _parse_br_number(await client.locator("#vu-pk").inner_text())
                vu_left = _parse_br_number(await client.locator("#vu-val-l").inner_text())
                vu_right = _parse_br_number(await client.locator("#vu-val-r").inner_text())
                cover_l = await client.locator("#vu-cover-l").evaluate("el => parseFloat(el.style.width)")
                # atenuação da senoide 0,5 em Opus (+ folga de medição na janela do VU)
                assert -13.0 <= vu_rms <= -6.0, vu_rms
                assert -10.0 <= vu_peak <= -3.5, vu_peak
                assert -13.0 <= vu_left <= -6.0 and -13.0 <= vu_right <= -6.0
                assert cover_l > 5
                await _wait_text(client, "#chip-timer", "00:0")
                await client.screenshot(path=str(SHOTS_DIR / "client-playing.png"), full_page=True)

                # mobile do cliente
                await client.set_viewport_size({"width": 390, "height": 844})
                await client.wait_for_timeout(450)
                client_overflow = await client.evaluate(
                    "() => document.documentElement.scrollWidth - window.innerWidth"
                )
                assert client_overflow <= 2, f"cliente com rolagem horizontal no mobile: {client_overflow}px"
                await client.screenshot(path=str(SHOTS_DIR / "client-mobile.png"), full_page=True)
                await client.set_viewport_size({"width": 1100, "height": 1000})

                # o painel admin lista o cliente com dados e métricas reais
                await _wait_text(admin, "#clients-count", "1")
                await admin.wait_for_function(
                    "() => document.querySelectorAll('#clients-body tr').length === 1", timeout=10000
                )
                row_text = (await admin.locator("#clients-body tr").first.inner_text()).replace("\n", " | ")
                for expected in ("Chrome", "Linux", "127.0.0.1", "Conectado", "Reproduzindo", "kbps", "Excelente"):
                    assert expected in row_text, f"{expected!r} ausente na linha do cliente: {row_text}"
                assert "Desconectar" in row_text
                await admin.screenshot(path=str(SHOTS_DIR / "admin-com-cliente.png"), full_page=True)

                # ------------------------------------------------------------ pausar / retomar transmissão
                async with api_client(ctl) as http:
                    response = await http.post("/api/stream/stop", json={})
                    assert response.status_code == 200
                await _wait_text(client, "#live-badge", "Pausada")
                await _wait_text(client, "#status-detail", "transmissor")
                await client.screenshot(path=str(SHOTS_DIR / "client-paused.png"), full_page=True)
                async with api_client(ctl) as http:
                    response = await http.post("/api/stream/start", json={})
                    assert response.status_code == 200 and response.json()["ok"] is True
                await _wait_status_title(client, "Reproduzindo ao vivo", timeout=15000)
                await _wait_text(client, "#live-badge", "Ao vivo")

                # ------------------------------------------------------------ desconexão individual pelo painel
                async with api_client(ctl) as http:
                    status = (await http.get("/api/status")).json()
                    assert len(status["clients"]) == 1
                    client_id = status["clients"][0]["id"]
                    response = await http.post(f"/api/clients/{client_id}/disconnect")
                    assert response.status_code == 200
                await _wait_status_title(client, "Você foi desconectado", timeout=10000)
                await _wait_text(client, "#live-badge", "Desconectado")
                alert = client.locator("#status-alert")
                assert await alert.is_visible()
                assert "hidden" not in (await alert.get_attribute("hidden") or "")
                await client.screenshot(path=str(SHOTS_DIR / "client-removed.png"), full_page=True)
                # não reconecta sozinho: continua bloqueado após alguns segundos
                await asyncio.sleep(2.5)
                assert (await client.locator("#status-title").inner_text()).strip() == "Você foi desconectado"
                assert await client.locator("#btn-retry").is_visible()
                # tentar novamente volta a ouvir (nova sessão WebRTC)
                await client.locator("#btn-retry").click()
                await _wait_status_title(client, "Reproduzindo ao vivo", timeout=20000)
                await _wait_text(client, "#live-badge", "Ao vivo")

                # parar manualmente no próprio cliente
                if await client.locator("#btn-play").get_attribute("data-mode") == "stop":
                    await client.locator("#btn-play").click()
                    await _wait_status_title(client, "Pronto para ouvir", timeout=8000)
                    await _wait_text(client, "#live-badge", "No ar")

                # ------------------------------------------------------------ senha de acesso
                async with api_client(ctl) as http:
                    response = await http.put(
                        "/api/settings/security", json={"new_password": "segredo123"}
                    )
                    assert response.status_code == 200
                await client_ctx.close()
                client_ctx = await browser.new_context(
                    viewport={"width": 1100, "height": 1000}, color_scheme="dark"
                )
                protected = await client_ctx.new_page()
                protected.set_default_timeout(15000)
                protected.on(
                    "console",
                    lambda m: console_problems.append(f"[client2:{m.type}] {m.text}")
                    if m.type in ("error", "warning") and "401" not in m.text
                    else None,
                )
                protected.on("pageerror", lambda e: console_problems.append(f"[client2:pageerror] {e}"))
                await protected.goto(f"{base}/client", wait_until="networkidle")
                await _wait_status_title(protected, "Pronto para ouvir")
                await _wait_text(protected, "#status-detail", "exige senha de acesso")

                # clicar em ouvir abre o modal de senha
                await protected.locator("#btn-play").click()
                await protected.locator("#password-modal").wait_for(state="visible", timeout=6000)
                await protected.screenshot(path=str(SHOTS_DIR / "client-password.png"), full_page=True)
                await protected.fill("#password-input", "errada")
                await protected.locator("#btn-password-submit").click()
                await _wait_text(protected, "#password-error", "Senha incorreta")
                await protected.fill("#password-input", "segredo123")
                await protected.locator("#btn-password-submit").click()
                await _wait_status_title(protected, "Reproduzindo ao vivo", timeout=20000)
                await protected.locator("#password-modal").wait_for(state="hidden", timeout=5000)
                await _wait_text(protected, "#conn-quality", "Excelente", timeout=15000)
                await _wait_text(protected, "#chip-quality", "Equilibrada · 64 kbps · estéreo")

                # remover a senha com cliente conectado não o derruba
                async with api_client(ctl) as http:
                    response = await http.put("/api/settings/security", json={"remove_password": True})
                    assert response.status_code == 200
                await asyncio.sleep(0.8)
                assert (await protected.locator("#status-title").inner_text()).strip() == "Reproduzindo ao vivo"
                assert not await protected.locator("#password-modal").is_visible()
                await protected.screenshot(path=str(SHOTS_DIR / "client-auth-changed.png"), full_page=True)
                await client_ctx.close()
                await admin_ctx.close()
            finally:
                await browser.close()

        # nenhum erro de console inesperado (o único 401 é a senha errada, tratado na UI)
        assert unexpected_401 == 0, f"401 inesperado no console: {unexpected_401}"
        assert console_problems == [], f"erros/avisos no console do navegador: {console_problems}"

        async with api_client(ctl) as http:
            final = (await http.get("/api/status")).json()
        assert final["clients"] == []
        assert final["stream"]["state"] == "live"
        assert ctl.hub.subscriber_count == 0

    # servidor encerrado e recursos liberados
    assert ctl.server_running is False
    assert ctl.hub.subscriber_count == 0
    for shot in (
        "admin-dark.png",
        "admin-light.png",
        "admin-mobile.png",
        "admin-com-cliente.png",
        "client-idle.png",
        "client-playing.png",
        "client-mobile.png",
        "client-paused.png",
        "client-removed.png",
        "client-password.png",
        "client-auth-changed.png",
    ):
        path = SHOTS_DIR / shot
        assert path.is_file() and path.stat().st_size > 10_000, f"screenshot ausente/vazio: {path}"

async def test_real_chrome_receives_true_stereo_audio(tmp_path: Path):
    """Regressão: Chrome precisa receber os dois canais separados, sem downmix mono."""
    async_playwright, chrome_path = _require_chrome()
    provider = FakeProvider(right_freq=TONE_RIGHT_HZ)
    controller = make_controller(
        tmp_path / "browser-stereo",
        providers=[provider],
        device_poll_interval=1.5,
        stats_interval=0.5,
        vu_interval=0.1,
        network_poll_interval=2.0,
    )
    async with running(controller):
        ctl = controller
        base = f"http://127.0.0.1:{ctl.port}"
        async with api_client(ctl) as http:
            # Começa em mono e troca para estéreo em execução: é o fluxo relatado
            # pelos usuários e força a reconexão da sessão WebRTC.
            response = await http.put("/api/settings/quality", json={"profile": "economy"})
            assert response.status_code == 200
            response = await http.post("/api/stream/start", json={})
            assert response.status_code == 200 and response.json()["ok"] is True
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(
                executable_path=chrome_path, headless=True, args=CHROME_ARGS
            )
            try:
                context = await browser.new_context(viewport={"width": 1100, "height": 1000})
                page = await context.new_page()
                page.set_default_timeout(15000)
                await page.goto(f"{base}/client", wait_until="networkidle")
                await page.locator("#btn-play").click()
                await _wait_status_title(page, "Reproduzindo ao vivo", timeout=20000)
                await _wait_text(page, "#chip-quality", "Econômica · 32 kbps · mono")
                assert provider.opened[-1][2] == 1

                async with api_client(ctl) as http:
                    response = await http.put(
                        "/api/settings/quality", json={"profile": "balanced"}
                    )
                    assert response.status_code == 200
                await _wait_text(page, "#chip-quality", "Equilibrada · 64 kbps · estéreo")
                await _wait_status_title(page, "Reproduzindo ao vivo", timeout=20000)
                assert provider.opened[-1][2] == 2
                await page.wait_for_function(
                    """() => {
                        const audio = document.querySelector('#audio');
                        const stream = audio && audio.srcObject;
                        const track = stream && stream.getAudioTracks()[0];
                        return !!track && track.readyState === 'live';
                    }""",
                    timeout=10000,
                )
                stereo = await page.evaluate(
                    """async () => {
                        const audio = document.querySelector('#audio');
                        const stream = audio.srcObject;
                        const track = stream.getAudioTracks()[0];
                        const settings = track.getSettings();
                        const ctx = new (window.AudioContext || window.webkitAudioContext)();
                        await ctx.resume();
                        const src = ctx.createMediaStreamSource(stream);
                        const splitter = ctx.createChannelSplitter(2);
                        src.connect(splitter);
                        const mk = () => {
                            const a = ctx.createAnalyser();
                            a.fftSize = 8192;
                            a.smoothingTimeConstant = 0;
                            return a;
                        };
                        const al = mk(), ar = mk();
                        splitter.connect(al, 0);
                        splitter.connect(ar, 1);
                        await new Promise(r => setTimeout(r, 700));
                        const measure = (a) => {
                            const b = new Float32Array(a.fftSize);
                            a.getFloatTimeDomainData(b);
                            let rms = 0, crossings = 0;
                            for (let i = 0; i < b.length; i++) {
                                rms += b[i] * b[i];
                                if (i > 0 && Math.sign(b[i]) !== Math.sign(b[i - 1])) crossings++;
                            }
                            return {
                                rms: Math.sqrt(rms / b.length),
                                freq: crossings / 2 / (b.length / a.context.sampleRate)
                            };
                        };
                        const result = {
                            channelCount: settings.channelCount,
                            left: measure(al),
                            right: measure(ar)
                        };
                        await ctx.close();
                        return result;
                    }"""
                )
                assert stereo["channelCount"] == 2, stereo
                assert stereo["left"]["rms"] > 0.1 and stereo["right"]["rms"] > 0.1, stereo
                assert stereo["left"]["freq"] == pytest.approx(440.0, rel=0.12), stereo
                assert stereo["right"]["freq"] == pytest.approx(TONE_RIGHT_HZ, rel=0.12), stereo
                assert abs(stereo["left"]["freq"] - stereo["right"]["freq"]) > 300, stereo
                await context.close()
            finally:
                await browser.close()
