"""Modelo de configuração, perfis de qualidade e persistência atômica em JSON."""

from __future__ import annotations

import json
import logging
import os
import tempfile
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from audio_network_stream.core.paths import config_dir

log = logging.getLogger("ans.config")

ProfileName = Literal["economy", "balanced", "high", "custom"]


@dataclass(frozen=True)
class QualityProfile:
    """Parâmetros efetivos de codificação/transmissão de um perfil de qualidade."""

    key: str
    label: str
    description: str
    bitrate_kbps: int
    channels: int
    sample_rate: int
    ptime_ms: int
    fec: bool
    application: str  # "audio" | "voip" | "lowdelay" (modo do codificador Opus)
    playback_buffer_ms: int
    vbr: bool = True
    content_hint: str = "music"  # "music" | "speech" (contentHint do WebRTC)

    @property
    def frame_samples(self) -> int:
        return self.sample_rate * self.ptime_ms // 1000

    @property
    def frame_bytes(self) -> int:
        # PCM s16le entrelaçado
        return self.frame_samples * self.channels * 2

    @property
    def bytes_per_second(self) -> int:
        return self.bitrate_kbps * 1000 // 8

    def to_dict(self) -> dict:
        data = asdict(self)
        data.update(
            frame_samples=self.frame_samples,
            frame_bytes=self.frame_bytes,
            bytes_per_second=self.bytes_per_second,
        )
        return data


PROFILE_LABELS: dict[str, str] = {
    "economy": "Econômica",
    "balanced": "Equilibrada",
    "high": "Alta qualidade",
    "custom": "Personalizada",
}

# Perfis fixos. "balanced" é o padrão: Opus 64 kbps estéreo, 20 ms, FEC, modo música.
FIXED_PROFILES: dict[str, QualityProfile] = {
    "economy": QualityProfile(
        key="economy",
        label="Econômica",
        description="Opus 32 kbps mono, 20 ms, FEC. Ideal para redes Wi-Fi congestionadas ou muitos clientes.",
        bitrate_kbps=32,
        channels=1,
        sample_rate=48000,
        ptime_ms=20,
        fec=True,
        application="voip",
        playback_buffer_ms=100,
        content_hint="speech",
    ),
    "balanced": QualityProfile(
        key="balanced",
        label="Equilibrada",
        description="Opus 64 kbps estéreo, 20 ms, FEC. Melhor equilíbrio entre qualidade, consumo de rede e latência.",
        bitrate_kbps=64,
        channels=2,
        sample_rate=48000,
        ptime_ms=20,
        fec=True,
        application="audio",
        playback_buffer_ms=80,
        content_hint="music",
    ),
    "high": QualityProfile(
        key="high",
        label="Alta qualidade",
        description="Opus 128 kbps estéreo, 20 ms, FEC. Música em qualidade superior; requer Wi-Fi estável.",
        bitrate_kbps=128,
        channels=2,
        sample_rate=48000,
        ptime_ms=20,
        fec=True,
        application="audio",
        playback_buffer_ms=100,
        content_hint="music",
    ),
}


class CustomQuality(BaseModel):
    """Parâmetros do perfil personalizado."""

    model_config = ConfigDict(extra="ignore")

    bitrate_kbps: int = Field(default=96, ge=16, le=256)
    channels: Literal[1, 2] = 2
    ptime_ms: Literal[10, 20, 40] = 20
    fec: bool = True
    playback_buffer_ms: int = Field(default=80, ge=0, le=500)


class QualitySettings(BaseModel):
    model_config = ConfigDict(extra="ignore")

    profile: ProfileName = "balanced"
    custom: CustomQuality = Field(default_factory=CustomQuality)


def resolve_quality(quality: QualitySettings) -> QualityProfile:
    """Converte a configuração escolhida em parâmetros efetivos de transmissão."""
    if quality.profile != "custom":
        return FIXED_PROFILES[quality.profile]
    custom = quality.custom
    application = "lowdelay" if custom.ptime_ms == 10 else "audio"
    return QualityProfile(
        key="custom",
        label=PROFILE_LABELS["custom"],
        description="Perfil personalizado definido no painel de controle.",
        bitrate_kbps=custom.bitrate_kbps,
        channels=custom.channels,
        sample_rate=48000,
        ptime_ms=custom.ptime_ms,
        fec=custom.fec,
        application=application,
        playback_buffer_ms=custom.playback_buffer_ms,
        content_hint="music" if custom.channels == 2 else "speech",
    )


class ServerSettings(BaseModel):
    model_config = ConfigDict(extra="ignore")

    port: int = Field(default=8765, ge=1024, le=65535)
    bind_host: str = "0.0.0.0"
    open_browser: bool = True


class NetworkSettings(BaseModel):
    model_config = ConfigDict(extra="ignore")

    # Nome da interface (ex.: "wlan0", "eth0"). Vazio = seleção automática.
    interface: str = ""


class AudioSettings(BaseModel):
    model_config = ConfigDict(extra="ignore")

    # ID do dispositivo de captura. Vazio = fonte padrão do sistema.
    device_id: str = ""
    # Mantém uma captura leve apenas para o VU Meter quando a transmissão está parada.
    vu_preview_when_idle: bool = True
    # Ao abrir o aplicativo, retoma a transmissão se ela estava ativa ao fechar.
    resume_stream_on_start: bool = True


class SecuritySettings(BaseModel):
    model_config = ConfigDict(extra="ignore")

    password_hash: str = ""
    max_clients: int = Field(default=16, ge=1, le=64)
    session_ttl_hours: int = Field(default=12, ge=1, le=168)
    # Limite de tentativas de senha por IP a cada minuto.
    auth_attempts_per_minute: int = Field(default=8, ge=1, le=60)


class Settings(BaseModel):
    model_config = ConfigDict(extra="ignore")

    version: int = 1
    station_name: str = Field(default="Audio Network Stream", min_length=1, max_length=48)
    server: ServerSettings = Field(default_factory=ServerSettings)
    network: NetworkSettings = Field(default_factory=NetworkSettings)
    audio: AudioSettings = Field(default_factory=AudioSettings)
    quality: QualitySettings = Field(default_factory=QualitySettings)
    security: SecuritySettings = Field(default_factory=SecuritySettings)
    log_level: Literal["DEBUG", "INFO", "WARNING"] = "INFO"

    @field_validator("station_name")
    @classmethod
    def _clean_name(cls, value: str) -> str:
        cleaned = " ".join(value.split())
        if not cleaned:
            raise ValueError("O nome da transmissão não pode ficar vazio.")
        return cleaned

    def public_dict(self) -> dict:
        """Configuração sem segredos (hash de senha nunca sai do servidor)."""
        data = self.model_dump()
        password_hash = data["security"].pop("password_hash", "")
        data["security"]["password_enabled"] = bool(password_hash)
        return data


class ConfigStore:
    """Carrega e salva ``config.json`` com escrita atômica e recuperação de arquivo corrompido."""

    def __init__(self, path: Path | str | None = None) -> None:
        self.path = Path(path) if path else config_dir() / "config.json"
        self.last_stream_device_id: str = ""
        self.stream_was_running: bool = False
        self.settings: Settings = self.load()

    def load(self) -> Settings:
        if not self.path.exists():
            return Settings()
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                raise ValueError("conteúdo não é um objeto JSON")
            return Settings.model_validate(raw)
        except Exception as exc:  # noqa: BLE001 - qualquer falha vira configuração padrão
            backup = self.path.with_name(f"{self.path.name}.corrupt-{int(time.time())}")
            try:
                self.path.replace(backup)
            except OSError:
                backup = None
            log.warning(
                "Configuração inválida (%s). Padrões restaurados%s.",
                exc,
                f"; backup salvo em {backup}" if backup else "",
            )
            return Settings()

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = self.settings.model_dump()
        payload["_runtime"] = {
            "last_stream_device_id": self.last_stream_device_id,
            "stream_was_running": self.stream_was_running,
        }
        data = json.dumps(payload, ensure_ascii=False, indent=2)
        fd, tmp_name = tempfile.mkstemp(prefix=".config-", suffix=".tmp", dir=str(self.path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_name, self.path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

    def load_runtime(self) -> None:
        """Lê os campos de runtime (_runtime) do arquivo, se existirem."""
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            runtime = raw.get("_runtime", {}) if isinstance(raw, dict) else {}
            self.last_stream_device_id = str(runtime.get("last_stream_device_id", "") or "")
            self.stream_was_running = bool(runtime.get("stream_was_running", False))
        except Exception:  # noqa: BLE001
            self.last_stream_device_id = ""
            self.stream_was_running = False

    def replace(self, settings: Settings) -> None:
        self.settings = settings
        self.save()
