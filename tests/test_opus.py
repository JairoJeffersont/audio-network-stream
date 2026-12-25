"""Codificador Opus configurável e gancho no aiortc."""

from __future__ import annotations

import math
from fractions import Fraction

import av
import numpy as np
import pytest

from audio_network_stream.config.settings import (
    FIXED_PROFILES,
    CustomQuality,
    QualitySettings,
    resolve_quality,
)
from audio_network_stream.streaming.opus import (
    ConfigurableOpusEncoder,
    OpusSettings,
    current_opus_settings,
    ensure_opus_sdp_channels,
    install_opus_patch,
    is_opus_patch_installed,
    use_opus_settings,
)


def make_frame(samples: int, channels: int, freq: float = 440.0, pts: int = 0, fmt: str = "s16", sample_rate: int = 48000) -> av.AudioFrame:
    layout = "stereo" if channels == 2 else "mono"
    frame = av.AudioFrame(format=fmt, layout=layout, samples=samples)
    frame.sample_rate = sample_rate
    frame.pts = pts
    t = np.arange(samples, dtype=np.float64) / sample_rate
    sig = np.rint(0.5 * 32767 * np.sin(2 * math.pi * freq * t)).astype("<i2")
    data = np.repeat(sig[:, None], 2, axis=1) if channels == 2 else sig
    if fmt == "flt":
        frame.planes[0].update(data.astype(np.float32).ravel().tobytes())
    else:
        frame.planes[0].update(data.tobytes())
    return frame


def test_install_patch_is_idempotent():
    assert install_opus_patch() in (True, False)
    first = is_opus_patch_installed()
    assert install_opus_patch() is True
    assert is_opus_patch_installed() == first is True


def test_patch_only_activates_inside_context():
    assert install_opus_patch() is True
    import aiortc.rtcrtpsender as rtcrtpsender
    from aiortc.codecs import get_encoder as original_get_encoder
    from aiortc.rtcrtpsender import RTCRtpSender

    opus_codec = next(c for c in RTCRtpSender.getCapabilities("audio").codecs if c.mimeType.lower() == "audio/opus")
    other_codec = next(c for c in RTCRtpSender.getCapabilities("audio").codecs if c.mimeType.lower() != "audio/opus")

    # fora do contexto: codificador padrão do aiortc
    assert current_opus_settings() is None
    default = rtcrtpsender.get_encoder(opus_codec)
    assert not isinstance(default, ConfigurableOpusEncoder)
    assert type(default).__module__.startswith("aiortc")

    # dentro do contexto: nosso codificador com as configurações do perfil
    settings = OpusSettings.from_profile(FIXED_PROFILES["balanced"])
    with use_opus_settings(settings):
        assert current_opus_settings() == settings
        encoder = rtcrtpsender.get_encoder(opus_codec)
        assert isinstance(encoder, ConfigurableOpusEncoder)
        assert encoder.settings == settings
        # outros codecs continuam usando o caminho original
        other = rtcrtpsender.get_encoder(other_codec)
        assert not isinstance(other, ConfigurableOpusEncoder)
    assert current_opus_settings() is None
    assert callable(original_get_encoder)


@pytest.mark.parametrize(
    ("profile_key", "channels", "ptime", "expected_samples", "ts_step"),
    [
        ("economy", 1, 20, 960, 960),
        ("balanced", 2, 20, 960, 960),
        ("high", 2, 20, 960, 960),
    ],
)
def test_encoder_encodes_frames_and_timestamps(profile_key, channels, ptime, expected_samples, ts_step):
    settings = OpusSettings.from_profile(FIXED_PROFILES[profile_key])
    encoder = ConfigurableOpusEncoder(settings)
    assert encoder.frame_samples == expected_samples
    timestamps = []
    sizes = []
    for index in range(5):
        frame = make_frame(expected_samples, channels, pts=index * expected_samples)
        payloads, timestamp = encoder.encode(frame)
        assert isinstance(payloads, list) and len(payloads) == 1
        assert len(payloads[0]) > 0
        timestamps.append(timestamp)
        sizes.append(len(payloads[0]))
    assert timestamps == [index * ts_step for index in range(5)]
    assert encoder.packets_encoded == 5
    # Opus é eficiente: quadros de 20 ms a 64 kbps ficam bem abaixo do PCM cru
    if profile_key == "balanced":
        assert sum(sizes) / len(sizes) < expected_samples * channels * 2


def test_custom_ptime_10_and_40_ms():
    profile = resolve_quality(
        QualitySettings(profile="custom", custom=CustomQuality(bitrate_kbps=48, channels=1, ptime_ms=10, fec=False))
    )
    settings = OpusSettings.from_profile(profile)
    assert settings.frame_samples == 480
    encoder = ConfigurableOpusEncoder(settings)
    payloads, ts = encoder.encode(make_frame(480, 1, pts=0))
    assert len(payloads) == 1 and ts == 0
    payloads, ts = encoder.encode(make_frame(480, 1, pts=480))
    assert len(payloads) == 1 and ts == 480

    profile40 = resolve_quality(
        QualitySettings(profile="custom", custom=CustomQuality(bitrate_kbps=32, channels=2, ptime_ms=40))
    )
    settings40 = OpusSettings.from_profile(profile40)
    assert settings40.frame_samples == 1920
    encoder40 = ConfigurableOpusEncoder(settings40)
    payloads, ts = encoder40.encode(make_frame(1920, 2, pts=1920))
    assert len(payloads) == 1 and ts == 0  # primeiro timestamp vira referência zero
    payloads, ts = encoder40.encode(make_frame(1920, 2, pts=3840))
    assert ts == 1920


def test_encoder_validates_frame_format_layout_and_size():
    settings = OpusSettings.from_profile(FIXED_PROFILES["balanced"])
    encoder = ConfigurableOpusEncoder(settings)
    with pytest.raises(ValueError, match="formato inesperado"):
        encoder.encode(make_frame(960, 2, fmt="flt"))
    with pytest.raises(ValueError, match="formato inesperado"):
        encoder.encode(make_frame(960, 1))  # mono quando o perfil pede estéreo
    with pytest.raises(ValueError, match="960"):
        encoder.encode(make_frame(480, 2))  # ptime errado
    with pytest.raises(TypeError):
        encoder.encode(b"nao e um frame")  # type: ignore[arg-type]

    mono = ConfigurableOpusEncoder(OpusSettings.from_profile(FIXED_PROFILES["economy"]))
    with pytest.raises(ValueError):
        mono.encode(make_frame(960, 2))  # estéreo quando o perfil pede mono


def test_encoder_respects_remb_ceiling_and_minimum():
    settings = OpusSettings.from_profile(FIXED_PROFILES["high"])  # 128 kbps
    encoder = ConfigurableOpusEncoder(settings)

    class Config:
        def __init__(self, target):
            self.target_bitrate = target

    assert encoder._target_bitrate(None) == 128000  # noqa: SLF001
    assert encoder._target_bitrate(Config(96000)) == 96000  # noqa: SLF001 - REMB menor limita
    assert encoder._target_bitrate(Config(200000)) == 128000  # noqa: SLF001 - nunca ultrapassa o perfil
    assert encoder._target_bitrate(Config(1000)) == 128000  # noqa: SLF001 - REMB irreal é ignorado
    assert encoder._target_bitrate(Config("abc")) == 128000  # noqa: SLF001

    low = ConfigurableOpusEncoder(
        OpusSettings(bitrate_bps=1000, channels=2, ptime_ms=20, fec=True, application="audio")
    )
    assert low._target_bitrate(None) == 6000  # noqa: SLF001 - piso de segurança


def test_encoder_changes_bitrate_when_remb_changes_significantly():
    settings = OpusSettings.from_profile(FIXED_PROFILES["high"])
    encoder = ConfigurableOpusEncoder(settings)

    class Config:
        def __init__(self, target):
            self.target_bitrate = target

    encoder.encode(make_frame(960, 2, pts=0), config=Config(128000))
    assert encoder._current_bitrate == 128000  # noqa: SLF001
    encoder.encode(make_frame(960, 2, pts=960), config=Config(64000))
    assert encoder._current_bitrate == 64000  # noqa: SLF001
    # pequena oscilação (< 12%) não recria o codec
    encoder.encode(make_frame(960, 2, pts=1920), config=Config(65000))
    assert encoder._current_bitrate == 64000  # noqa: SLF001


def test_encoder_reset_restarts_reference_timestamp():
    settings = OpusSettings.from_profile(FIXED_PROFILES["balanced"])
    encoder = ConfigurableOpusEncoder(settings)
    encoder.encode(make_frame(960, 2, pts=0))
    _, ts = encoder.encode(make_frame(960, 2, pts=960))
    assert ts == 960
    encoder.reset()
    assert encoder.packets_encoded == 0
    _, ts = encoder.encode(make_frame(960, 2, pts=5000))
    assert ts == 0
    _, ts = encoder.encode(make_frame(960, 2, pts=5960))
    assert ts == 960


def test_ensure_opus_sdp_channels_announces_and_removes_stereo():
    base = (
        "v=0\r\nm=audio 9 UDP/TLS/RTP/SAVPF 96 0\r\n"
        "a=rtpmap:96 opus/48000/2\r\n"
        "a=rtpmap:0 PCMU/8000\r\n"
    )
    stereo = ensure_opus_sdp_channels(base, 2)
    assert "a=rtpmap:96 opus/48000/2\r\na=fmtp:96 stereo=1;sprop-stereo=1\r\n" in stereo
    assert "a=rtpmap:0 PCMU/8000\r\n" in stereo
    assert "\r\n" in stereo
    # idempotente
    assert ensure_opus_sdp_channels(stereo, 2) == stereo

    # perfil mono remove os parâmetros de estéreo e preserva os demais
    existing = stereo.replace(
        "stereo=1;sprop-stereo=1", "stereo=1;sprop-stereo=1;useinbandfec=1;minptime=10"
    )
    mono = ensure_opus_sdp_channels(existing, 1)
    assert "a=fmtp:96 useinbandfec=1;minptime=10" in mono
    assert "stereo=1" not in mono and "sprop-stereo=1" not in mono

    # fmtp já existente recebe os parâmetros sem perder os outros
    with_fmtp = (
        "v=0\nm=audio 9 RTP/AVP 111\na=rtpmap:111 opus/48000/2\n"
        "a=fmtp:111 minptime=10;useinbandfec=1\n"
    )
    patched = ensure_opus_sdp_channels(with_fmtp, 2)
    assert "a=fmtp:111 minptime=10;useinbandfec=1;stereo=1;sprop-stereo=1\n" in patched

    # SDP sem Opus não é alterado
    without_opus = "v=0\nm=audio 9 RTP/AVP 0\na=rtpmap:0 PCMU/8000\n"
    assert ensure_opus_sdp_channels(without_opus, 2) == without_opus


def _packet(payload: bytes, pts: int) -> av.Packet:
    packet = av.Packet(payload)
    packet.pts = pts
    packet.time_base = Fraction(1, 48000)
    return packet


def test_encoder_pack_uses_packet_pts():
    settings = OpusSettings.from_profile(FIXED_PROFILES["balanced"])
    encoder = ConfigurableOpusEncoder(settings)
    # pacote Opus real, apenas para exercitar a interface pack()
    payloads_out, _ = encoder.encode(make_frame(960, 2, pts=0))
    fresh = ConfigurableOpusEncoder(settings)
    payloads, ts = fresh.pack(_packet(payloads_out[0], 960))
    assert payloads == [payloads_out[0]]
    assert ts == 0  # primeira referência do fluxo
    payloads, ts = fresh.pack(_packet(payloads_out[0], 1920))
    assert ts == 960
    # pack() não interfere na contagem de pacotes codificados por encode()
    assert encoder.packets_encoded == 1
