"""Aplicação FastAPI: páginas, API administrativa, autenticação e WebSockets.

Regras de acesso:
- ``/`` e ``/admin``: painel administrativo apenas para conexões locais (loopback);
  dispositivos da LAN recebem a página do cliente em ``/``.
- ``/client``: página do cliente (LAN e local).
- ``/api/*`` administrativo e ``/ws/admin``: somente loopback.
- ``/api/public``, ``/api/auth``, ``/api/auth/check`` e ``/ws/signal``: públicos
  (o WebSocket de sinalização exige token quando há senha configurada).
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import ipaddress
import logging
import time
from collections import defaultdict, deque
from pathlib import Path
from typing import Any, Literal

import qrcode
import qrcode.image.svg
from fastapi import (
    APIRouter,
    Depends,
    FastAPI,
    HTTPException,
    Request,
    Response,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, field_validator

from audio_network_stream import APP_NAME, __version__
from audio_network_stream.config.settings import (
    CustomQuality,
    QualitySettings,
    Settings,
    resolve_quality,
)
from audio_network_stream.core.security import hash_password, verify_password
from audio_network_stream.streaming.opus import describe_profile

log = logging.getLogger("ans.server")

CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "media-src 'self' blob:; connect-src 'self' ws: wss:; font-src 'self'; worker-src 'self'; "
    "manifest-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
)
MAX_API_BODY_BYTES = 128 * 1024


# --------------------------------------------------------------------------- utilidades
def is_loopback_host(host: str | None) -> bool:
    if not host:
        return False
    value = host.strip().lower().strip("[]")
    if value in {"localhost", "testclient"}:
        return True
    try:
        addr = ipaddress.ip_address(value)
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    return addr.is_loopback


def _local_client(request: Request) -> bool:
    return is_loopback_host(request.client.host if request.client else None)


def require_local(request: Request) -> None:
    if not _local_client(request):
        raise HTTPException(
            status_code=403,
            detail="O painel administrativo só pode ser acessado a partir deste computador.",
        )


def _security_headers(response: Response) -> None:
    response.headers.setdefault("Content-Security-Policy", CSP)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=()")


class AuthRateLimiter:
    """Limite simples de tentativas de senha por IP (janela deslizante de 60 s)."""

    def __init__(self) -> None:
        self._failures: dict[str, deque[float]] = defaultdict(deque)

    def _prune(self, ip: str, now: float) -> deque[float]:
        bucket = self._failures[ip]
        while bucket and now - bucket[0] > 60.0:
            bucket.popleft()
        return bucket

    def retry_after(self, ip: str, max_attempts: int) -> float:
        now = time.monotonic()
        bucket = self._prune(ip, now)
        if len(bucket) < max_attempts:
            return 0.0
        return max(0.0, 60.0 - (now - bucket[0]))

    def record_failure(self, ip: str) -> None:
        self._prune(ip, time.monotonic()).append(time.monotonic())

    def reset(self, ip: str) -> None:
        self._failures.pop(ip, None)


def make_qr_svg(url: str) -> bytes:
    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=10,
        border=2,
        image_factory=qrcode.image.svg.SvgPathImage,
    )
    qr.add_data(url)
    qr.make(fit=True)
    image = qr.make_image(fill_color="#0b1220", back_color="#ffffff")
    buffer = io.BytesIO()
    image.save(buffer)
    return buffer.getvalue()


# --------------------------------------------------------------------------- modelos de API
class StartStreamRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    device_id: str | None = Field(default=None, max_length=300)


class LoginRequest(BaseModel):
    password: str = Field(min_length=1, max_length=256)


class QualityUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    profile: Literal["economy", "balanced", "high", "custom"]
    custom: dict[str, Any] | None = None


class AudioSettingsRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    device_id: str | None = Field(default=None, max_length=300)
    vu_preview_when_idle: bool | None = None
    resume_stream_on_start: bool | None = None


class NetworkSettingsRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    interface: str = Field(default="", max_length=128)


class SecuritySettingsRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    new_password: str | None = Field(default=None, min_length=4, max_length=128)
    remove_password: bool = False
    max_clients: int | None = Field(default=None, ge=1, le=64)
    session_ttl_hours: int | None = Field(default=None, ge=1, le=168)
    auth_attempts_per_minute: int | None = Field(default=None, ge=1, le=60)

    @field_validator("new_password")
    @classmethod
    def _not_blank(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("A senha não pode ser apenas espaços.")
        return value


class ServerSettingsRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    port: int | None = Field(default=None, ge=1024, le=65535)
    station_name: str | None = Field(default=None, min_length=1, max_length=48)
    open_browser: bool | None = None


# --------------------------------------------------------------------------- rotas
def _save_settings(ctl, settings: Settings) -> None:  # noqa: ANN001
    ctl.config.replace(settings)
    ctl.manager.broadcast_admin({"type": "settings", "settings": settings.public_dict()})


def _load_page(ctl, relative: str) -> HTMLResponse:  # noqa: ANN001
    path: Path = ctl.web_dir / relative
    if not path.is_file():
        raise HTTPException(status_code=500, detail=f"Arquivo de interface ausente: {relative}")
    return HTMLResponse(path.read_text(encoding="utf-8"))


def _forbidden_page() -> HTMLResponse:
    html = (
        "<!doctype html><html lang='pt-BR'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        "<title>Painel restrito — Audio Network Stream</title>"
        "<link rel='stylesheet' href='/static/css/base.css'></head>"
        "<body class='restricted-page'><main class='restricted-card'>"
        "<h1>Painel administrativo restrito</h1>"
        "<p>Por segurança, o painel só pode ser aberto no próprio computador transmissor "
        "(<code>http://localhost:8765/admin</code>).</p>"
        "<p>Para ouvir a transmissão neste dispositivo, acesse a "
        "<a href='/'>página do cliente</a>.</p></main></body></html>"
    )
    return HTMLResponse(html, status_code=403)


def create_app(ctl) -> FastAPI:  # noqa: ANN001
    """Constrói a aplicação FastAPI ligada ao controlador ``ctl``."""
    app = FastAPI(
        title=APP_NAME,
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.ctl = ctl
    app.state.auth_limiter = AuthRateLimiter()

    # ------------------------------------------------------------- middlewares
    @app.middleware("http")
    async def _middleware(request: Request, call_next):
        path = request.url.path
        if path.startswith("/api/"):
            length = request.headers.get("content-length")
            if length is not None:
                try:
                    if int(length) > MAX_API_BODY_BYTES:
                        response = JSONResponse({"detail": "Requisição muito grande."}, status_code=413)
                        response.headers["Cache-Control"] = "no-store"
                        _security_headers(response)
                        return response
                except ValueError:
                    response = JSONResponse({"detail": "Content-Length inválido."}, status_code=400)
                    response.headers["Cache-Control"] = "no-store"
                    _security_headers(response)
                    return response
        try:
            response = await call_next(request)
        except Exception:  # noqa: BLE001
            log.exception("Erro não tratado em %s %s", request.method, path)
            response = JSONResponse({"detail": "Erro interno do servidor."}, status_code=500)
        _security_headers(response)
        if path.startswith("/api/"):
            response.headers.setdefault("Cache-Control", "no-store")
        elif response.headers.get("content-type", "").startswith("text/html"):
            response.headers.setdefault("Cache-Control", "no-cache")
        return response

    # ------------------------------------------------------------- estáticos
    static_dir = Path(ctl.web_dir) / "static"
    app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

    @app.get("/sw.js", include_in_schema=False)
    async def service_worker() -> FileResponse:
        response = FileResponse(Path(ctl.web_dir) / "sw.js", media_type="text/javascript")
        response.headers["Cache-Control"] = "no-cache"
        response.headers["Service-Worker-Allowed"] = "/"
        return response

    @app.get("/manifest.json", include_in_schema=False)
    async def manifest() -> FileResponse:
        response = FileResponse(Path(ctl.web_dir) / "manifest.json", media_type="application/manifest+json")
        response.headers["Cache-Control"] = "no-cache"
        return response

    @app.get("/favicon.ico", include_in_schema=False)
    async def favicon() -> FileResponse:
        icon = Path(ctl.web_dir) / "static" / "icons" / "favicon.ico"
        if not icon.is_file():
            icon = Path(ctl.web_dir) / "static" / "icons" / "icon-192.png"
        return FileResponse(icon)

    @app.get("/", include_in_schema=False)
    async def root(request: Request) -> Response:
        if _local_client(request):
            return _load_page(ctl, "admin/index.html")
        return _load_page(ctl, "client/index.html")

    @app.get("/admin", include_in_schema=False)
    async def admin_page(request: Request) -> Response:
        if not _local_client(request):
            return _forbidden_page()
        return _load_page(ctl, "admin/index.html")

    @app.get("/client", include_in_schema=False)
    async def client_page() -> Response:
        return _load_page(ctl, "client/index.html")

    @app.get("/offline.html", include_in_schema=False)
    async def offline_page() -> Response:
        return _load_page(ctl, "offline.html")

    # ------------------------------------------------------------- API pública
    public = APIRouter(prefix="/api")

    @public.get("/public")
    async def public_info(request: Request) -> dict:
        settings = ctl.config.settings
        streaming = ctl.manager.stream_status()
        profile = resolve_quality(settings.quality)
        return {
            "app": {"name": APP_NAME, "version": __version__},
            "station_name": settings.station_name,
            "password_required": bool(settings.security.password_hash),
            "stream": {
                "streaming": bool(streaming["streaming"]),
                "state": streaming["state"],
                "quality": {
                    "label": profile.label,
                    "bitrate_kbps": profile.bitrate_kbps,
                    "channels": profile.channels,
                    "ptime_ms": profile.ptime_ms,
                },
            },
            "max_clients": settings.security.max_clients,
        }

    @public.post("/auth")
    async def login(payload: LoginRequest, request: Request) -> dict:
        settings = ctl.config.settings
        ip = request.client.host if request.client else "desconhecido"
        if not settings.security.password_hash:
            return {"token": None, "required": False, "expires_in": 0}
        limiter: AuthRateLimiter = request.app.state.auth_limiter
        wait = limiter.retry_after(ip, settings.security.auth_attempts_per_minute)
        if wait > 0:
            raise HTTPException(
                status_code=429,
                detail="Muitas tentativas de senha. Aguarde um minuto e tente novamente.",
                headers={"Retry-After": str(int(wait) + 1)},
            )
        ok = await asyncio.to_thread(verify_password, payload.password, settings.security.password_hash)
        if not ok:
            limiter.record_failure(ip)
            log.warning("Tentativa de acesso com senha incorreta de %s", ip)
            raise HTTPException(status_code=401, detail="Senha incorreta.")
        limiter.reset(ip)
        return {"token": ctl.tokens.issue(), "required": True, "expires_in": ctl.tokens.ttl_seconds}

    @public.get("/auth/check")
    async def auth_check(request: Request) -> dict:
        settings = ctl.config.settings
        if not settings.security.password_hash:
            return {"valid": True, "required": False}
        header = request.headers.get("authorization", "")
        token = header[7:].strip() if header.lower().startswith("bearer ") else ""
        return {"valid": ctl.tokens.verify(token), "required": True}

    # ------------------------------------------------------------- API administrativa
    admin = APIRouter(prefix="/api", dependencies=[Depends(require_local)])

    @admin.get("/status")
    async def status() -> dict:
        return ctl.manager.snapshot()

    @admin.get("/qr.svg")
    async def qr_svg() -> Response:
        url = ctl.client_url
        if not url:
            raise HTTPException(status_code=404, detail="Nenhuma interface de rede disponível para gerar o QR Code.")
        svg = await asyncio.to_thread(make_qr_svg, url)
        return Response(
            content=svg,
            media_type="image/svg+xml",
            headers={"Cache-Control": "no-store"},
        )

    @admin.post("/stream/start")
    async def stream_start(payload: StartStreamRequest | None = None) -> dict:
        device_id = payload.device_id if payload else None
        if device_id:
            if ctl.manager.devices.get(device_id) is None:
                await asyncio.to_thread(ctl.manager.devices.refresh)
            if ctl.manager.devices.get(device_id) is None:
                raise HTTPException(status_code=404, detail="Dispositivo de áudio não encontrado.")
        return await ctl.manager.start_stream(device_id or None)

    @admin.post("/stream/stop")
    async def stream_stop() -> dict:
        return await ctl.manager.stop_stream()

    @admin.post("/devices/refresh")
    async def devices_refresh() -> dict:
        return await ctl.manager.refresh_devices_now()

    @admin.post("/clients/{client_id}/disconnect")
    async def client_disconnect(client_id: str) -> dict:
        if len(client_id) > 64:
            raise HTTPException(status_code=404, detail="Cliente não encontrado.")
        disconnected = await ctl.manager.disconnect_client(client_id)
        if not disconnected:
            raise HTTPException(status_code=404, detail="Cliente não encontrado ou já desconectado.")
        return {"ok": True}

    @admin.put("/settings/quality")
    async def update_quality(payload: QualityUpdateRequest) -> dict:
        settings = ctl.config.settings.model_copy(deep=True)
        try:
            custom = (
                CustomQuality.model_validate(payload.custom)
                if payload.custom is not None
                else settings.quality.custom
            )
            settings.quality = QualitySettings(profile=payload.profile, custom=custom)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=422, detail=f"Parâmetros de qualidade inválidos: {exc}") from exc
        _save_settings(ctl, settings)
        result = await ctl.manager.apply_quality_change()
        profile = resolve_quality(settings.quality)
        response = {"ok": bool(result.get("ok", True)), "error": result.get("error"), "quality": describe_profile(profile), "settings": settings.public_dict()}
        response.update({k: v for k, v in result.items() if k in {"reconfigured", "closed_sessions", "stream"}})
        return response

    @admin.put("/settings/audio")
    async def update_audio(payload: AudioSettingsRequest) -> dict:
        settings = ctl.config.settings.model_copy(deep=True)
        new_device = payload.device_id.strip() if payload.device_id else None
        if new_device:
            if ctl.manager.devices.get(new_device) is None:
                await asyncio.to_thread(ctl.manager.devices.refresh)
            if ctl.manager.devices.get(new_device) is None:
                raise HTTPException(status_code=404, detail="Dispositivo de áudio não encontrado.")
        preview_before = settings.audio.vu_preview_when_idle
        if payload.vu_preview_when_idle is not None:
            settings.audio.vu_preview_when_idle = payload.vu_preview_when_idle
        if payload.resume_stream_on_start is not None:
            settings.audio.resume_stream_on_start = payload.resume_stream_on_start
        _save_settings(ctl, settings)
        result: dict = {"ok": True}
        if new_device and new_device != ctl.manager.device_id:
            result = await ctl.manager.select_device(new_device)
        if settings.audio.vu_preview_when_idle != preview_before:
            pref = await ctl.manager.apply_audio_preferences()
            if not pref.get("ok", True):
                result = pref
        result.setdefault("ok", True)
        result["stream"] = ctl.manager.stream_status()
        result["settings"] = ctl.config.settings.public_dict()
        return result

    @admin.put("/settings/network")
    async def update_network(payload: NetworkSettingsRequest) -> dict:
        interface = payload.interface.strip()
        snapshot = ctl.network
        if interface and snapshot is not None:
            names = {item.name for item in snapshot.interfaces}
            if interface not in names:
                raise HTTPException(status_code=422, detail="Interface de rede não encontrada neste computador.")
        settings = ctl.config.settings.model_copy(deep=True)
        settings.network.interface = interface
        _save_settings(ctl, settings)
        snapshot = ctl.refresh_network()
        return {"ok": True, "network": snapshot.to_dict(), "settings": settings.public_dict()}

    @admin.put("/settings/security")
    async def update_security(payload: SecuritySettingsRequest, request: Request) -> dict:
        settings = ctl.config.settings.model_copy(deep=True)
        password_changed = False
        if payload.remove_password:
            if settings.security.password_hash:
                password_changed = True
            settings.security.password_hash = ""
        elif payload.new_password is not None:
            if len(payload.new_password) < 4:
                raise HTTPException(status_code=422, detail="A senha deve ter pelo menos 4 caracteres.")
            settings.security.password_hash = hash_password(payload.new_password)
            password_changed = True
        if payload.max_clients is not None:
            settings.security.max_clients = payload.max_clients
        if payload.session_ttl_hours is not None:
            settings.security.session_ttl_hours = payload.session_ttl_hours
        if payload.auth_attempts_per_minute is not None:
            settings.security.auth_attempts_per_minute = payload.auth_attempts_per_minute
        _save_settings(ctl, settings)
        ctl.tokens.ttl_seconds = settings.security.session_ttl_hours * 3600
        if password_changed:
            ctl.tokens.rotate_secret()
            request.app.state.auth_limiter = AuthRateLimiter()
            await ctl.manager.close_all_sessions(
                reason="A senha de acesso foi alterada pelo transmissor. Reconecte para continuar ouvindo.",
                code="auth_changed",
                ws_code=4401,
            )
        return {"ok": True, "settings": settings.public_dict()}

    @admin.put("/settings/server")
    async def update_server(payload: ServerSettingsRequest) -> dict:
        settings = ctl.config.settings.model_copy(deep=True)
        port_changed = False
        if payload.port is not None and payload.port != settings.server.port:
            settings.server.port = payload.port
            port_changed = True
        if payload.station_name is not None:
            settings.station_name = " ".join(payload.station_name.split())
            if not settings.station_name:
                raise HTTPException(status_code=422, detail="O nome da transmissão não pode ficar vazio.")
        if payload.open_browser is not None:
            settings.server.open_browser = payload.open_browser
        _save_settings(ctl, settings)
        if payload.station_name is not None:
            ctl.manager.broadcast_to_clients({"type": "station", "station_name": settings.station_name})
        if port_changed:
            ctl.request_restart(reason="A porta do servidor foi alterada.")
        return {
            "ok": True,
            "restart_required": port_changed,
            "port": settings.server.port,
            "settings": settings.public_dict(),
        }

    @admin.post("/server/restart")
    async def server_restart() -> dict:
        ctl.request_restart(reason="Reinício solicitado pelo painel.")
        return {"ok": True}

    app.include_router(public)
    app.include_router(admin)

    # ------------------------------------------------------------- WebSockets
    @app.websocket("/ws/admin")
    async def ws_admin(ws: WebSocket) -> None:
        host = ws.client.host if ws.client else None
        if not is_loopback_host(host):
            await ws.accept()
            with contextlib.suppress(Exception):
                await ws.send_json({"type": "error", "code": "forbidden", "message": "Painel restrito ao computador local."})
                await ws.close(code=4403)
            return
        await ctl.manager.handle_admin(ws)

    @app.websocket("/ws/signal")
    async def ws_signal(ws: WebSocket) -> None:
        settings = ctl.config.settings
        if settings.security.password_hash:
            token = ws.query_params.get("token", "")
            if not ctl.tokens.verify(token):
                await ws.accept()
                with contextlib.suppress(Exception):
                    await ws.send_json(
                        {"type": "error", "code": "auth_required", "message": "É necessário informar a senha de acesso."}
                    )
                    await ws.close(code=4401)
                return
        try:
            await ctl.manager.handle_signaling(ws)
        except WebSocketDisconnect:
            pass
        except Exception:  # noqa: BLE001
            log.exception("Erro não tratado no WebSocket de sinalização")

    return app
