#!/usr/bin/env python3
"""Gera os ícones do PWA, favicon e ícone da bandeja do sistema.

Uso: python scripts/generate_icons.py
Saída: web/static/icons/
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "web" / "static" / "icons"
SS = 4  # supersampling para bordas suaves

BAR_HEIGHTS = (0.34, 0.58, 0.86, 0.62, 0.40)


def _lerp(a: tuple[int, int, int], b: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    return (
        int(round(a[0] + (b[0] - a[0]) * t)),
        int(round(a[1] + (b[1] - a[1]) * t)),
        int(round(a[2] + (b[2] - a[2]) * t)),
    )


def draw_icon(size: int, *, rounded: bool = True, maskable: bool = False) -> Image.Image:
    """Desenha o ícone em tamanho arbitrário (com supersampling interno)."""
    w = size * SS
    image = Image.new("RGBA", (w, w), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)

    if rounded:
        radius = int(w * 0.23)
        draw.rounded_rectangle((0, 0, w - 1, w - 1), radius=radius, fill=(11, 18, 32, 255))
    else:
        draw.rectangle((0, 0, w - 1, w - 1), fill=(11, 18, 32, 255))

    # Gradiente vertical suave no fundo, recortado pela máscara do fundo.
    bg = Image.new("RGBA", (w, w), (0, 0, 0, 0))
    bg_draw = ImageDraw.Draw(bg)
    top = (15, 27, 51)
    bottom = (7, 12, 23)
    for y in range(w):
        t = y / max(1, w - 1)
        bg_draw.line((0, y, w, y), fill=(*_lerp(top, bottom, t), 255))
    mask = Image.new("L", (w, w), 0)
    mask_draw = ImageDraw.Draw(mask)
    if rounded:
        mask_draw.rounded_rectangle((0, 0, w - 1, w - 1), radius=int(w * 0.23), fill=255)
    else:
        mask_draw.rectangle((0, 0, w - 1, w - 1), fill=255)
    image.paste(bg, (0, 0), mask)
    draw = ImageDraw.Draw(image)

    # Brilho radial no canto superior esquerdo (profundidade).
    glow = Image.new("RGBA", (w, w), (0, 0, 0, 0))
    glow_draw = ImageDraw.Draw(glow)
    glow_draw.ellipse(
        (-w * 0.25, -w * 0.35, w * 0.75, w * 0.65), fill=(34, 211, 238, 46)
    )
    glow = glow.filter(ImageFilter.GaussianBlur(w * 0.10))
    glow.putalpha(Image.composite(glow.getchannel("A"), Image.new("L", (w, w), 0), mask))
    image.alpha_composite(glow)
    draw = ImageDraw.Draw(image)

    # Barras de forma de onda.
    content = 0.62 if maskable else 0.70
    bar_w = w * content * 0.115
    gap = w * content * 0.075
    total = len(BAR_HEIGHTS) * bar_w + (len(BAR_HEIGHTS) - 1) * gap
    start_x = (w - total) / 2
    center_y = w * 0.50
    max_half = w * content * 0.36
    accent_top = (103, 232, 249)
    accent_bottom = (6, 182, 212)
    for index, factor in enumerate(BAR_HEIGHTS):
        half = max_half * factor
        x0 = start_x + index * (bar_w + gap)
        x1 = x0 + bar_w
        # sombra suave
        shadow = Image.new("RGBA", (w, w), (0, 0, 0, 0))
        sdraw = ImageDraw.Draw(shadow)
        sdraw.rounded_rectangle(
            (x0, center_y - half, x1, center_y + half), radius=bar_w / 2, fill=(6, 182, 212, 110)
        )
        shadow = shadow.filter(ImageFilter.GaussianBlur(w * 0.022))
        image.alpha_composite(shadow)
        draw = ImageDraw.Draw(image)
        # barra com gradiente vertical (topo claro → base mais escura), recortada
        # por uma máscara de retângulo arredondado para pontas de cápsula perfeitas.
        bar_mask = Image.new("L", (w, w), 0)
        ImageDraw.Draw(bar_mask).rounded_rectangle(
            (x0, center_y - half, x1, center_y + half), radius=bar_w / 2, fill=255
        )
        bar = Image.new("RGBA", (w, w), (0, 0, 0, 0))
        bar_draw = ImageDraw.Draw(bar)
        steps = max(2, int(half * 2))
        for step in range(steps):
            t = step / max(1, steps - 1)
            y = center_y - half + step
            color = _lerp(accent_top, accent_bottom, t)
            bar_draw.line((x0, y, x1, y), fill=(*color, 255))
        image.paste(bar, (0, 0), bar_mask)
        draw = ImageDraw.Draw(image)

    # Ponto "no ar" (vermelho suave) no canto superior direito, fora da zona segura do maskable.
    if not maskable:
        dot_r = w * 0.045
        cx, cy = w * 0.735, w * 0.255
        draw.ellipse((cx - dot_r, cy - dot_r, cx + dot_r, cy + dot_r), fill=(248, 113, 113, 255))

    return image.resize((size, size), Image.LANCZOS)


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    specs = [
        ("icon-192.png", 192, {"rounded": True}),
        ("icon-512.png", 512, {"rounded": True}),
        ("icon-512-maskable.png", 512, {"rounded": False, "maskable": True}),
        ("apple-touch-icon.png", 180, {"rounded": False}),
        ("tray.png", 64, {"rounded": True}),
    ]
    for name, size, kwargs in specs:
        icon = draw_icon(size, **kwargs)
        icon.save(OUT_DIR / name, "PNG", optimize=True)
        print(f"gerado {name} ({size}x{size})")

    # favicon.ico com vários tamanhos
    base = draw_icon(256, rounded=True)
    ico_sizes = [(16, 16), (32, 32), (48, 48), (64, 64)]
    base.save(OUT_DIR / "favicon.ico", format="ICO", sizes=ico_sizes)
    print("gerado favicon.ico")

    # Ícones do empacotamento: Windows (.ico multi-tamanho + png) e Linux (png).
    win_dir = ROOT / "packaging" / "windows"
    if win_dir.is_dir():
        ico = draw_icon(256, rounded=True)
        ico.save(win_dir / "app.ico", format="ICO", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
        ico.save(win_dir / "app.png", "PNG", optimize=True)
        print("gerados packaging/windows/app.ico e app.png")
    linux_dir = ROOT / "packaging" / "linux"
    if linux_dir.is_dir():
        for size in (64, 128, 256, 512):
            draw_icon(size, rounded=True).save(linux_dir / f"audio-network-stream-{size}.png", "PNG", optimize=True)
        print("gerados ícones hicolor em packaging/linux/")

    total = sum(p.stat().st_size for p in OUT_DIR.iterdir() if p.is_file())
    print(f"{len(list(OUT_DIR.iterdir()))} arquivos, {total / 1024:.1f} KB em {OUT_DIR}")


if __name__ == "__main__":
    main()
