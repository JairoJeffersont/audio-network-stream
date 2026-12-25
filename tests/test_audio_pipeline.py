"""Pipeline de áudio: reamostragem, mixagem de canais, VU Meter e distribuição por assinante."""

from __future__ import annotations

import asyncio
import math
import time

import numpy as np
import pytest

from audio_network_stream.audio.pipeline import AudioHub, Subscription
from audio_network_stream.audio.resample import AudioConverter, mix_channels
from audio_network_stream.audio.vu import MIN_DB, VUMeter, compute_levels
from audio_network_stream.config.settings import (
    FIXED_PROFILES,
    CustomQuality,
    QualitySettings,
    resolve_quality,
)
from conftest import EXPECTED_PEAK_DB, EXPECTED_RMS_DB, TONE_AMP, TONE_HZ


def sine(rate: int = 48000, seconds: float = 0.1, freq: float = TONE_HZ, amp: float = TONE_AMP, channels: int = 2) -> np.ndarray:
    t = np.arange(int(rate * seconds), dtype=np.float64) / rate
    sig = np.rint(amp * 32767 * np.sin(2 * math.pi * freq * t)).astype(np.int16)
    return np.repeat(sig[:, None], channels, axis=1)


def pcm_bytes(samples: np.ndarray) -> bytes:
    return np.ascontiguousarray(samples, dtype="<i2").tobytes()


# --------------------------------------------------------------------------- VU
def test_compute_levels_for_known_sine():
    levels = compute_levels(sine(seconds=0.5))
    assert levels["channels"] == 2
    assert levels["silent"] is False
    assert levels["clipped"] is False
    for value in levels["rms_db"]:
        assert value == pytest.approx(EXPECTED_RMS_DB, abs=0.05)
    for value in levels["peak_db"]:
        assert value == pytest.approx(EXPECTED_PEAK_DB, abs=0.05)


def test_compute_levels_silence_and_clipping():
    silent = compute_levels(np.zeros((480, 2), dtype=np.int16))
    assert silent["silent"] is True
    assert silent["rms_db"] == [MIN_DB, MIN_DB]
    assert silent["peak_db"] == [MIN_DB, MIN_DB]
    assert silent["clipped"] is False

    clipped = compute_levels(np.array([[32767, -32768], [32767, -32768]], dtype=np.int16))
    assert clipped["clipped"] is True
    assert clipped["peak_db"] == [0.0, 0.0]

    empty = compute_levels(np.zeros((0, 1), dtype=np.int16))
    assert empty["silent"] is True
    assert empty["rms_db"] == [MIN_DB, MIN_DB]


def test_compute_levels_mono_is_replicated_to_both_channels():
    levels = compute_levels(sine(channels=1, seconds=0.25))
    assert levels["channels"] == 1
    assert levels["rms_db"][0] == levels["rms_db"][1]
    assert levels["peak_db"][0] == levels["peak_db"][1]
    assert levels["rms_db"][0] == pytest.approx(EXPECTED_RMS_DB, abs=0.05)


def test_compute_levels_channels_are_independent():
    left = np.full(480, 16384, dtype=np.int16)
    right = np.zeros(480, dtype=np.int16)
    levels = compute_levels(np.stack([left, right], axis=1))
    assert levels["rms_db"][0] == pytest.approx(20 * math.log10(0.5), abs=0.02)
    assert levels["rms_db"][1] == MIN_DB
    assert levels["peak_db"][0] == pytest.approx(20 * math.log10(0.5), abs=0.02)


def test_vumeter_update_reset_and_snapshot():
    meter = VUMeter()
    initial = meter.snapshot()
    assert initial["active"] is False and initial["silent"] is True
    meter.update(sine(seconds=0.2))
    snap = meter.snapshot()
    assert snap["active"] is True
    assert snap["updated_at"] > 0
    assert snap["rms_db"][0] == pytest.approx(EXPECTED_RMS_DB, abs=0.05)
    # o snapshot devolve cópias (mutar não afeta o estado interno)
    snap["rms_db"][0] = 0.0
    assert meter.snapshot()["rms_db"][0] != 0.0
    meter.reset(active=True)
    after = meter.snapshot()
    assert after["active"] is True and after["silent"] is True
    assert after["rms_db"] == [MIN_DB, MIN_DB]


# --------------------------------------------------------------------------- mixagem e reamostragem
def test_mix_channels_variants():
    mono = np.array([[100], [-200], [300]], dtype=np.int16)
    stereo = np.repeat(mono, 2, axis=1)
    assert np.array_equal(mix_channels(mono, 2), stereo)
    assert mix_channels(stereo, 2) is stereo

    left = np.array([100, 200, -300], dtype=np.int16)
    right = np.array([300, 400, 300], dtype=np.int16)
    mixed = mix_channels(np.stack([left, right], axis=1), 1)
    assert mixed.shape == (3, 1)
    assert mixed[:, 0].tolist() == [200, 300, 0]  # média inteira (truncada)

    # >2 canais: usa apenas os dois primeiros (L/R)
    surround = np.array([[10, 20, 30, 40], [50, 60, 70, 80]], dtype=np.int16)
    assert mix_channels(surround, 2).tolist() == [[10, 20], [50, 60]]
    assert mix_channels(surround, 1).tolist() == [[15], [55]]

    with pytest.raises(ValueError):
        mix_channels(mono, 3)


def test_converter_same_rate_only_mixes_channels():
    conv = AudioConverter(48000, 2, 48000, 1)
    assert conv.needs_resample is False
    out = conv.convert(sine(channels=2, seconds=0.02))
    assert out.shape == (960, 1)
    assert out.dtype == np.int16

    conv = AudioConverter(48000, 1, 48000, 2)
    out = conv.convert(sine(channels=1, seconds=0.02))
    assert out.shape == (960, 2)


def test_converter_rejects_too_few_channels():
    conv = AudioConverter(48000, 2, 48000, 2)
    with pytest.raises(ValueError):
        conv.convert(np.zeros((10, 1), dtype=np.int16))


def test_converter_resamples_44100_to_48000_continuously():
    src_rate, dst_rate = 44100, 48000
    full = sine(rate=src_rate, seconds=0.5, freq=1000.0, channels=2)
    conv = AudioConverter(src_rate, 2, dst_rate, 2)
    assert conv.needs_resample is True
    chunks = []
    rng = np.random.default_rng(1234)
    pos = 0
    while pos < len(full):
        step = int(rng.integers(100, 900))
        chunks.append(conv.convert(full[pos : pos + step]))
        pos += step
    out = np.concatenate(chunks, axis=0)
    # 0,5 s a 48 kHz = 24000 amostras (com uma pequena margem de borda da interpolação)
    assert abs(len(out) - 24000) <= 2
    # o sinal continua sendo uma senoide de 1 kHz (sem descontinuidades entre blocos)
    mono = out[:, 0].astype(np.float64)
    mono = mono[100:-100]
    zc = int(np.sum(np.diff(np.signbit(mono - mono.mean())) != 0))
    freq = zc / 2.0 / (len(mono) / dst_rate)
    assert freq == pytest.approx(1000.0, rel=0.01)
    assert np.max(np.abs(out)) <= int(0.5 * 32767) + 2


def test_converter_resamples_96k_mono_to_48k_stereo():
    full = sine(rate=96000, seconds=0.2, freq=440.0, channels=1)
    conv = AudioConverter(96000, 1, 48000, 2)
    first = conv.convert(full[:4800])
    second = conv.convert(full[4800:])
    out = np.concatenate([first, second], axis=0)
    assert out.shape[1] == 2
    assert abs(len(out) - 9600) <= 2
    centered = out[10:-10, 0].astype(np.float64) - out[10:-10, 0].mean()
    zc = int(np.sum(np.diff(np.signbit(centered)) != 0))
    assert zc / 2.0 / (len(centered) / 48000.0) == pytest.approx(440.0, rel=0.02)


def test_converter_handles_tiny_input_and_reset():
    conv = AudioConverter(44100, 1, 48000, 1)
    assert conv.convert(np.zeros((1, 1), dtype=np.int16)).shape == (0, 1)
    assert conv.convert(np.zeros((0, 1), dtype=np.int16)).shape == (0, 1)
    first = conv.convert(sine(rate=44100, seconds=0.02, channels=1))
    assert len(first) > 0
    conv.reset()
    second = conv.convert(sine(rate=44100, seconds=0.02, channels=1))
    assert len(second) > 0


# --------------------------------------------------------------------------- AudioHub
def _hub(profile_key: str = "balanced", loop: asyncio.AbstractEventLoop | None = None) -> AudioHub:
    loop = loop or asyncio.get_running_loop()
    return AudioHub(FIXED_PROFILES[profile_key], loop)


async def _flush(loop: asyncio.AbstractEventLoop, rounds: int = 3) -> None:
    for _ in range(rounds):
        await asyncio.sleep(0)


async def test_hub_updates_vu_even_when_not_streaming():
    hub = _hub()
    hub.on_pcm(pcm_bytes(sine(seconds=0.05)), 48000, 2)
    snap = hub.vu.snapshot()
    assert snap["active"] is True
    assert snap["rms_db"][0] == pytest.approx(EXPECTED_RMS_DB, abs=0.1)
    assert snap["peak_db"][0] == pytest.approx(EXPECTED_PEAK_DB, abs=0.1)
    assert hub.frames_published == 0  # nada entregue sem streaming/assinantes


async def test_hub_builds_frames_with_profile_ptime_and_channels():
    loop = asyncio.get_running_loop()
    hub = _hub("balanced", loop)
    sub = hub.subscribe()
    hub.set_streaming(True)
    # 100 ms de áudio estéreo => 5 quadros de 20 ms (960 amostras, 3840 bytes)
    hub.on_pcm(pcm_bytes(sine(seconds=0.1)), 48000, 2)
    await _flush(loop)
    items = [sub.queue.get_nowait() for _ in range(sub.queue.qsize())]
    assert len(items) == 5
    for index, (frame, pts) in enumerate(items):
        assert len(frame) == 960 * 2 * 2
        assert pts == index * 960
    assert hub.frames_published == 5
    assert hub.frames_delivered == 5
    hub.unsubscribe(sub)


@pytest.mark.parametrize(
    ("key", "channels", "ptime", "seconds", "expected_frames", "expected_bytes"),
    [
        ("economy", 1, 20, 0.1, 5, 960 * 2),
        ("balanced", 2, 20, 0.1, 5, 960 * 4),
        ("high", 2, 20, 0.1, 5, 960 *4),
        ("custom10", 2, 10, 0.1, 10, 480 * 4),
        ("custom40", 1, 40, 0.2, 5, 1920 * 2),
    ],
)
async def test_hub_frame_sizes_per_profile(key, channels, ptime, seconds, expected_frames, expected_bytes):
    loop = asyncio.get_running_loop()
    if key.startswith("custom"):
        profile = resolve_quality(
            QualitySettings(
                profile="custom",
                custom=CustomQuality(bitrate_kbps=64, channels=channels, ptime_ms=ptime),
            )
        )
    else:
        profile = FIXED_PROFILES[key]
    hub = AudioHub(profile, loop)
    sub = hub.subscribe()
    hub.set_streaming(True)
    hub.on_pcm(pcm_bytes(sine(seconds=seconds, channels=channels)), 48000, channels)
    await _flush(loop)
    items = [sub.queue.get_nowait() for _ in range(sub.queue.qsize())]
    assert len(items) == expected_frames
    assert all(len(frame) == expected_bytes for frame, _ in items)
    assert [pts for _, pts in items] == [i * profile.frame_samples for i in range(expected_frames)]
    hub.unsubscribe(sub)


async def test_hub_converts_mono_44100_source_to_stereo_48000():
    loop = asyncio.get_running_loop()
    hub = _hub("balanced", loop)
    sub = hub.subscribe()
    hub.set_streaming(True)
    # Fonte mono 44,1 kHz; perfil espera estéreo 48 kHz.
    hub.on_pcm(pcm_bytes(sine(rate=44100, seconds=0.1, channels=1)), 44100, 1)
    await _flush(loop)
    frames = []
    while not sub.queue.empty():
        frames.append(sub.queue.get_nowait()[0])
    assert len(frames) >= 4
    assert all(len(frame) == 3840 for frame in frames)
    # decodifica o primeiro quadro: L == R e frequência preservada
    pcm = np.frombuffer(frames[0], dtype="<i2").reshape(-1, 2)
    assert len(pcm) == 960
    assert np.array_equal(pcm[:, 0], pcm[:, 1])
    centered = pcm[:, 0].astype(np.float64) - pcm[:, 0].mean()
    zc = int(np.sum(np.diff(np.signbit(centered)) != 0))
    assert zc / 2.0 / 0.02 == pytest.approx(TONE_HZ, rel=0.05)
    hub.unsubscribe(sub)


async def test_hub_subscriber_isolation_drop_oldest_and_slow_client():
    loop = asyncio.get_running_loop()
    hub = _hub("balanced", loop)
    hub.queue_ms = 60  # força fila de 3 quadros (60 // 20)
    hub._queue_frames = 3  # noqa: SLF001 - configuração de teste para fila pequena
    slow = hub.subscribe()
    fast = hub.subscribe()
    assert slow.maxsize == 3 and fast.maxsize == 3
    hub.set_streaming(True)

    received: list[bytes] = []

    async def consumer() -> None:
        while True:
            item = await fast.queue.get()
            if item is None:
                return
            received.append(item[0])

    consumer_task = asyncio.create_task(consumer())
    total = 50
    # 1 s de áudio publicado bloco a bloco (1 quadro de 20 ms por vez)
    for index in range(total):
        hub.on_pcm(pcm_bytes(sine(seconds=0.02)), 48000, 2)
        await _flush(loop)
        if index % 2 == 0:
            await asyncio.sleep(0.002)  # dá chance ao consumidor rápido
    deadline = time.monotonic() + 3.0
    while len(received) < total and time.monotonic() < deadline:
        await asyncio.sleep(0.01)
    assert len(received) == total
    fast.queue.put_nowait(None)
    await consumer_task

    # o cliente rápido recebeu todos os quadros...
    assert len(received) == total
    # ...enquanto o cliente lento (ninguém consumiu) manteve só os 3 mais recentes
    assert slow.queue.qsize() == 3
    assert slow.dropped == total - 3
    assert slow.delivered == total
    dropped_items = []
    while not slow.queue.empty():
        dropped_items.append(slow.queue.get_nowait())
    # os quadros restantes são os últimos publicados (drop-oldest)
    assert [pts for _, pts in dropped_items] == [(total - 3 + i) * 960 for i in range(3)]

    # uma nova publicação continua entregando normalmente ao cliente lento
    hub.on_pcm(pcm_bytes(sine(seconds=0.02)), 48000, 2)
    await _flush(loop)
    assert slow.queue.qsize() == 1
    hub.unsubscribe(slow)
    hub.unsubscribe(fast)
    assert hub.subscriber_count == 0


async def test_hub_set_streaming_false_drains_and_stops_delivery():
    loop = asyncio.get_running_loop()
    hub = _hub()
    sub = hub.subscribe()
    hub.set_streaming(True)
    hub.on_pcm(pcm_bytes(sine(seconds=0.05)), 48000, 2)
    await _flush(loop)
    assert sub.queue.qsize() == 2
    hub.set_streaming(False)
    await _flush(loop)  # call_soon_threadsafe(_clear_subscriber_queues)
    assert sub.queue.qsize() == 0
    hub.on_pcm(pcm_bytes(sine(seconds=0.05)), 48000, 2)
    await _flush(loop)
    assert sub.queue.qsize() == 0
    assert hub.frames_published == 2  # só os publicados enquanto ativo
    hub.unsubscribe(sub)


async def test_hub_without_subscribers_discards_carry_to_avoid_stale_audio():
    loop = asyncio.get_running_loop()
    hub = _hub()
    hub.set_streaming(True)
    # sem assinantes: só VU
    hub.on_pcm(pcm_bytes(sine(seconds=0.05)), 48000, 2)
    await _flush(loop)
    assert hub.frames_published == 0
    sub = hub.subscribe()
    # um bloco menor que um quadro não deve completar com áudio antigo
    hub.on_pcm(pcm_bytes(sine(seconds=0.01)), 48000, 2)  # 10 ms < 20 ms
    await _flush(loop)
    assert sub.queue.qsize() == 0
    hub.on_pcm(pcm_bytes(sine(seconds=0.02)), 48000, 2)  # +20 ms = 30 ms => 1 quadro
    await _flush(loop)
    assert sub.queue.qsize() == 1
    hub.unsubscribe(sub)


async def test_hub_configure_applies_new_profile_and_resets_buffers():
    loop = asyncio.get_running_loop()
    hub = _hub("balanced", loop)
    sub = hub.subscribe()
    hub.set_streaming(True)
    hub.on_pcm(pcm_bytes(sine(seconds=0.01)), 48000, 2)  # sobra no carry
    await _flush(loop)
    assert sub.queue.qsize() == 0

    config = QualitySettings(
        profile="custom",
        custom=CustomQuality(bitrate_kbps=48, channels=1, ptime_ms=10),
    )
    profile = resolve_quality(config)
    hub.set_streaming(False)
    await _flush(loop)
    hub.configure(profile)
    hub.set_streaming(True)
    hub.on_pcm(pcm_bytes(sine(seconds=0.05, channels=2)), 48000, 2)
    await _flush(loop)
    items = [sub.queue.get_nowait() for _ in range(sub.queue.qsize())]
    assert len(items) == 5  # 50 ms / 10 ms
    assert all(len(frame) == 480 * 1 * 2 for frame, _ in items)
    hub.unsubscribe(sub)


async def test_hub_set_source_format_reconfigures_converter():
    loop = asyncio.get_running_loop()
    hub = _hub("balanced", loop)
    sub = hub.subscribe()
    hub.set_streaming(True)
    # áudio em 24 kHz (120 ms => 5760 amostras de saída; a interpolação linear
    # precisa de 1 amostra de lookahead, então sobram 5759 => 5 quadros completos)
    hub.on_pcm(pcm_bytes(sine(rate=24000, seconds=0.12)), 24000, 2)
    await _flush(loop)
    items = [sub.queue.get_nowait()[0] for _ in range(sub.queue.qsize())]
    assert len(items) == 5
    assert all(len(frame) == 3840 for frame in items)
    hub.unsubscribe(sub)


def test_subscription_close_wakes_consumer_with_none():
    sub = Subscription(1, 2)
    sub.push((b"a", 0))
    sub.push((b"b", 1))
    sub.push((b"c", 2))  # descarta "a"
    assert sub.dropped == 1
    sub.close()
    assert sub.queue.qsize() == 1
    assert sub.queue.get_nowait() is None
    sub.close()  # idempotente


async def test_hub_on_pcm_ignores_empty_and_partial_samples():
    hub = _hub()
    hub.on_pcm(b"")
    hub.on_pcm(b"\x01")  # menos de uma amostra
    snap = hub.vu.snapshot()
    assert snap["silent"] is True


# tempo real curto: garante que a entrega via call_soon_threadsafe funciona de outra thread
def test_hub_accepts_pcm_from_another_thread():
    loop = asyncio.new_event_loop()
    import threading

    ready = threading.Event()

    def run() -> None:
        asyncio.set_event_loop(loop)
        ready.set()
        loop.run_forever()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    ready.wait(2)
    try:
        async def scenario():
            hub = _hub("balanced", loop)
            sub = hub.subscribe()
            hub.set_streaming(True)

            def producer() -> None:
                hub.on_pcm(pcm_bytes(sine(seconds=0.05)), 48000, 2)

            threading.Thread(target=producer).start()
            await asyncio.sleep(0.1)
            assert sub.queue.qsize() == 2
            hub.unsubscribe(sub)

        asyncio.run_coroutine_threadsafe(scenario(), loop).result(timeout=5)
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=2)
        loop.close()


async def test_vu_updates_are_visible_during_playback_with_real_time(tmp_path):
    """Sem dormir além do necessário: confirma que o VU reage em tempo real."""
    from audio_network_stream.audio.vu import VUMeter

    meter = VUMeter()
    for _ in range(5):
        meter.update(sine(seconds=0.01))
        await asyncio.sleep(0.005)
    assert time.time() - meter.snapshot()["updated_at"] < 1.0
    assert meter.snapshot()["rms_db"][0] == pytest.approx(EXPECTED_RMS_DB, abs=0.1)
