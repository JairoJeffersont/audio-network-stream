"""Configuração, perfis de qualidade, senhas, tokens e utilitários de sessão."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest
from pydantic import ValidationError

from audio_network_stream.config.settings import (
    FIXED_PROFILES,
    ConfigStore,
    CustomQuality,
    QualitySettings,
    Settings,
    resolve_quality,
)
from audio_network_stream.core.instance_lock import InstanceLock
from audio_network_stream.core.security import (
    PBKDF2_ITERATIONS,
    TokenManager,
    hash_password,
    verify_password,
)
from audio_network_stream.streaming.opus import OpusSettings, describe_profile
from audio_network_stream.streaming.session import (
    classify_quality,
    client_identity,
    parse_user_agent,
    sanitize_text,
)


# --------------------------------------------------------------------------- configuração
def test_default_settings():
    s = Settings()
    assert s.station_name == "Audio Network Stream"
    assert s.server.port == 8765
    assert s.server.bind_host == "0.0.0.0"
    assert s.network.interface == ""
    assert s.audio.vu_preview_when_idle is True
    assert s.audio.resume_stream_on_start is True
    assert s.quality.profile == "balanced"
    assert s.security.password_hash == ""
    assert s.security.max_clients == 16
    assert s.security.session_ttl_hours == 12


def test_public_dict_never_exposes_password_hash():
    s = Settings()
    s.security.password_hash = hash_password("segredo")
    public = s.public_dict()
    assert "password_hash" not in public["security"]
    assert public["security"]["password_enabled"] is True
    assert "segredo" not in json.dumps(public)


def test_station_name_is_normalized_and_cannot_be_blank():
    assert Settings(station_name="  Rádio   da   Sala  ").station_name == "Rádio da Sala"
    with pytest.raises(ValidationError):
        Settings(station_name="   ")
    with pytest.raises(ValidationError):
        Settings(station_name="x" * 49)


def test_server_port_bounds():
    with pytest.raises(ValidationError):
        Settings.model_validate({"server": {"port": 1023}})
    with pytest.raises(ValidationError):
        Settings.model_validate({"server": {"port": 70000}})
    assert Settings.model_validate({"server": {"port": 1024}}).server.port == 1024


def test_config_store_roundtrip_and_runtime_fields(tmp_path: Path):
    path = tmp_path / "config.json"
    store = ConfigStore(path)
    store.settings.station_name = "Sala de Aula"
    store.settings.quality = QualitySettings(profile="high")
    store.last_stream_device_id = "pulse:fake.monitor"
    store.stream_was_running = True
    store.save()
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["_runtime"] == {
        "last_stream_device_id": "pulse:fake.monitor",
        "stream_was_running": True,
    }
    reloaded = ConfigStore(path)
    assert reloaded.settings.station_name == "Sala de Aula"
    assert reloaded.settings.quality.profile == "high"
    reloaded.load_runtime()
    assert reloaded.last_stream_device_id == "pulse:fake.monitor"
    assert reloaded.stream_was_running is True
    # nenhum arquivo temporário deve sobrar após a escrita atômica
    assert not list(tmp_path.glob(".config-*.tmp"))


def test_config_store_recovers_from_corrupt_file(tmp_path: Path):
    path = tmp_path / "config.json"
    path.write_text("{ isto não é json", encoding="utf-8")
    store = ConfigStore(path)
    assert store.settings == Settings()
    backups = list(tmp_path.glob("config.json.corrupt-*"))
    assert len(backups) == 1
    assert not path.exists()  # o arquivo inválido foi movido para backup


def test_config_store_rejects_invalid_schema(tmp_path: Path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"server": {"port": 1}}), encoding="utf-8")
    store = ConfigStore(path)
    assert store.settings.server.port == 8765
    assert list(tmp_path.glob("config.json.corrupt-*"))


def test_config_replace_persists(tmp_path: Path):
    store = ConfigStore(tmp_path / "config.json")
    new = store.settings.model_copy(deep=True)
    new.station_name = "Nova"
    store.replace(new)
    assert ConfigStore(tmp_path / "config.json").settings.station_name == "Nova"


# --------------------------------------------------------------------------- perfis
def test_fixed_profiles_have_expected_parameters():
    assert set(FIXED_PROFILES) == {"economy", "balanced", "high"}
    economy = FIXED_PROFILES["economy"]
    assert (economy.bitrate_kbps, economy.channels, economy.ptime_ms) == (32, 1, 20)
    assert economy.application == "voip" and economy.fec is True
    balanced = FIXED_PROFILES["balanced"]
    assert (balanced.bitrate_kbps, balanced.channels, balanced.ptime_ms) == (64, 2, 20)
    assert balanced.application == "audio"
    high = FIXED_PROFILES["high"]
    assert (high.bitrate_kbps, high.channels) == (128, 2)
    for profile in FIXED_PROFILES.values():
        assert profile.sample_rate == 48000
        assert profile.frame_samples == 960
        assert profile.frame_bytes == 960 * profile.channels * 2


def test_resolve_quality_fixed_and_custom():
    assert resolve_quality(QualitySettings(profile="economy")).key == "economy"
    assert resolve_quality(QualitySettings(profile="high")).key == "high"
    custom = QualitySettings(
        profile="custom",
        custom=CustomQuality(bitrate_kbps=96, channels=1, ptime_ms=10, fec=False, playback_buffer_ms=40),
    )
    resolved = resolve_quality(custom)
    assert resolved.key == "custom"
    assert resolved.bitrate_kbps == 96
    assert resolved.channels == 1
    assert resolved.ptime_ms == 10
    assert resolved.fec is False
    assert resolved.application == "lowdelay"  # 10 ms usa modo de baixa latência
    assert resolved.playback_buffer_ms == 40
    assert resolved.content_hint == "speech"
    assert resolved.frame_samples == 480


def test_custom_quality_validation():
    with pytest.raises(ValidationError):
        CustomQuality(bitrate_kbps=8)
    with pytest.raises(ValidationError):
        CustomQuality(bitrate_kbps=512)
    with pytest.raises(ValidationError):
        CustomQuality(ptime_ms=15)
    with pytest.raises(ValidationError):
        CustomQuality(channels=3)
    with pytest.raises(ValidationError):
        CustomQuality(playback_buffer_ms=1000)


def test_describe_profile_and_opus_settings():
    balanced = FIXED_PROFILES["balanced"]
    info = describe_profile(balanced)
    assert info == {
        "profile": "balanced",
        "label": "Equilibrada",
        "description": balanced.description,
        "codec": "opus",
        "bitrate_kbps": 64,
        "channels": 2,
        "sample_rate": 48000,
        "ptime_ms": 20,
        "fec": True,
        "application": "audio",
        "playback_buffer_ms": 80,
        "frames_per_second": 50,
        "estimated_kbps_per_client": 73,
    }
    settings = OpusSettings.from_profile(balanced)
    assert settings.bitrate_bps == 64000
    assert settings.layout == "stereo"
    assert settings.frame_samples == 960
    assert OpusSettings.from_profile(FIXED_PROFILES["economy"]).layout == "mono"


# --------------------------------------------------------------------------- senhas e tokens
def test_hash_password_format_and_verify():
    stored = hash_password("minha-senha")
    scheme, iterations, salt, digest = stored.split("$")
    assert scheme == "pbkdf2_sha256"
    assert int(iterations) == PBKDF2_ITERATIONS
    assert salt and digest and "minha-senha" not in stored
    assert verify_password("minha-senha", stored) is True
    assert verify_password("minha-senha ", stored) is False
    assert verify_password("outra", stored) is False
    assert verify_password("", stored) is False
    # sal aleatório: o mesmo texto gera hashes diferentes
    assert hash_password("minha-senha") != stored


def test_hash_password_rejects_empty():
    with pytest.raises(ValueError):
        hash_password("")


def test_verify_password_rejects_malformed_hashes():
    for stored in ("", "lixo", "pbkdf2_sha256$x$y$z", "md5$1$a$b", "pbkdf2_sha256$1$!!$!!"):
        assert verify_password("qualquer", stored) is False
    assert verify_password("x", None) is False  # type: ignore[arg-type]


def test_token_manager_issues_and_verifies(tmp_path: Path):
    tm = TokenManager(tmp_path / "secret.key", ttl_seconds=3600)
    token = tm.issue()
    assert "." in token and len(token) < 512
    assert tm.verify(token) is True
    assert tm.verify(None) is False
    assert tm.verify("") is False
    assert tm.verify("sem-ponto") is False
    assert tm.verify(token + "x") is False
    body, _, signature = token.partition(".")
    assert tm.verify(body + "." + "0" * len(signature)) is False

    secret_file = tmp_path / "secret.key"
    if os.name == "posix":
        assert stat.S_IMODE(secret_file.stat().st_mode) == 0o600


def test_token_manager_expiry_and_ttl(tmp_path: Path):
    tm = TokenManager(tmp_path / "secret.key", ttl_seconds=60)
    token = tm.issue(now=1_000_000.0)
    assert tm.verify(token, now=1_000_000.0) is True
    assert tm.verify(token, now=1_000_059.0) is True
    assert tm.verify(token, now=1_000_061.0) is False


def test_token_manager_persists_secret_and_rotate_invalidates(tmp_path: Path):
    path = tmp_path / "secret.key"
    first = TokenManager(path, ttl_seconds=3600)
    token = first.issue()
    second = TokenManager(path, ttl_seconds=3600)
    assert second.verify(token) is True  # sobrevive a reinícios
    second.rotate_secret()
    assert second.verify(token) is False
    # qualquer instância nova (como em um reinício) lê o segredo rotacionado do disco
    assert TokenManager(path, ttl_seconds=3600).verify(token) is False
    assert TokenManager(path, ttl_seconds=3600).verify(second.issue()) is True


def test_token_manager_replaces_weak_secret_file(tmp_path: Path):
    path = tmp_path / "secret.key"
    path.write_text("curto", encoding="ascii")
    tm = TokenManager(path, ttl_seconds=60)
    assert tm.verify(tm.issue()) is True
    assert path.read_text(encoding="ascii") != "curto"


# --------------------------------------------------------------------------- identidade e métricas
def test_sanitize_text_removes_control_chars_and_limits_size():
    assert sanitize_text("  Meu\n\tCelular\x00  ") == "Meu Celular"
    assert sanitize_text("x" * 100, 10) == "x" * 10
    assert sanitize_text(None) == ""
    assert sanitize_text(123) == ""


@pytest.mark.parametrize(
    ("ua", "expected"),
    [
        (
            "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 Chrome/126.0 Mobile Safari/537.36",
            ("Chrome", "Android", "mobile"),
        ),
        (
            "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 Version/17.5 Mobile/15E148 Safari/604.1",
            ("Safari", "iOS", "mobile"),
        ),
        (
            "Mozilla/5.0 (iPad; CPU OS 17_5 like Mac OS X) AppleWebKit/605.1.15 Version/17.5 Safari/604.1",
            ("Safari", "iOS", "tablet"),
        ),
        (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0 Safari/537.36 Edg/126.0",
            ("Edge", "Windows", "desktop"),
        ),
        (
            "Mozilla/5.0 (X11; Linux x86_64; rv:128.0) Gecko/20100101 Firefox/128.0",
            ("Firefox", "Linux", "desktop"),
        ),
        (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/126.0 Safari/537.36 OPR/112.0",
            ("Opera", "macOS", "desktop"),
        ),
    ],
)
def test_parse_user_agent(ua, expected):
    assert parse_user_agent(ua) == expected


def test_parse_user_agent_unknown():
    assert parse_user_agent("") == ("Navegador", "Outro", "desktop")
    assert parse_user_agent("curl/8.0") == ("Navegador", "Outro", "desktop")


def test_client_identity_defaults_and_normalization():
    ident = client_identity(
        {"name": "  Sala\n1 ", "type": "mobile", "browser": "Chrome", "os": "Android"}
    )
    assert ident == {"name": "Sala 1", "device_type": "mobile", "browser": "Chrome", "os": "Android"}
    # sem nome: deriva do User-Agent
    ident = client_identity({"ua": "Mozilla/5.0 (X11; Linux x86_64) Firefox/128.0"})
    assert ident["name"] == "Firefox em Linux"
    assert ident["device_type"] == "desktop"
    # tipo inválido é derivado do UA
    ident = client_identity({"name": "X", "type": "geladeira", "ua": "iPhone Mobile"})
    assert ident["device_type"] == "mobile"
    assert client_identity(None)["name"] == "Navegador em Outro"
    assert client_identity({"name": "  "})["name"] == "Navegador em Outro"


@pytest.mark.parametrize(
    ("loss", "rtt", "jitter", "expected"),
    [
        (None, None, None, "unknown"),
        (0.0, 1.0, 0.5, "excellent"),
        (0.49, 40.0, 12.0, "excellent"),
        (0.5, 10.0, 1.0, "good"),
        (1.99, 90.0, 30.0, "good"),
        (2.0, 10.0, 1.0, "fair"),
        (4.99, 180.0, 60.0, "fair"),
        (5.0, 10.0, 1.0, "poor"),
        (0.0, 500.0, 0.0, "poor"),
        (10.0, 10.0, 1.0, "poor"),
    ],
)
def test_classify_quality(loss, rtt, jitter, expected):
    assert classify_quality(loss, rtt, jitter) == expected


# --------------------------------------------------------------------------- trava de instância
def test_instance_lock_acquire_and_release(tmp_path: Path):
    lock_path = tmp_path / "instance.lock"
    lock = InstanceLock(lock_path)
    assert lock.acquire() is True
    assert lock_path.read_text(encoding="ascii").strip() == str(os.getpid())
    assert lock.current_owner() is None  # o próprio processo não bloqueia a si mesmo
    # um PID inexistente no arquivo não bloqueia
    lock_path.write_text("999999999\n", encoding="ascii")
    lock2 = InstanceLock(lock_path)
    assert lock2.current_owner() is None
    assert lock2.acquire() is True
    lock2.release()
    assert not lock_path.exists()
    lock.release()  # idempotente
