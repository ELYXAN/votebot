"""Bildvergleich für die automatische Tod-Erkennung.

Ein *Todesbild* ist ein Ausschnitt des Spielbilds (z. B. der Schriftzug
„YOU DIED“), verkleinert auf ein grobes Raster aus Farbwerten. Für jedes neue
Standbild schneidet Tally denselben Ausschnitt aus, verkleinert ihn auf dasselbe
Raster und vergleicht beide per normierter Kreuzkorrelation (NCC):

- 1,0 = gleiches Muster, 0 = kein Zusammenhang.
- Helligkeit und Kontrast spielen keine Rolle. Ein Schriftzug, der gerade erst
  einblendet, passt daher schon, bevor er voll zu sehen ist.
- Fast einfarbige Ausschnitte (Schwarzbild, Ladebildschirm) ergeben 0, weil es
  dort kein Muster gibt, das passen könnte.

Die Ausschnitte stehen in relativen Koordinaten (0–1); die Auflösung des
Standbilds spielt deshalb keine Rolle.
"""
from __future__ import annotations

import base64
import io
import math

from PIL import Image

GRID_CELLS = 640        # so viele Rasterfelder ungefähr je Todesbild
MIN_STD = 6.0           # darunter gilt ein Ausschnitt als einfarbig
PREVIEW_MAX_W = 360


def decode(data_url: str) -> Image.Image:
    """Data-URL (PNG/JPEG/BMP) → RGB-Bild."""
    raw = data_url.split(",", 1)[1] if data_url.startswith("data:") else data_url
    img = Image.open(io.BytesIO(base64.b64decode(raw)))
    return img.convert("RGB")


def encode_png(img: Image.Image) -> str:
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


def clean_region(region: dict) -> dict:
    """Ausschnitt auf gültige Werte bringen; wirft ValueError, wenn er zu klein ist."""
    try:
        x, y, w, h = (float(region.get(k)) for k in ("x", "y", "w", "h"))
    except (TypeError, ValueError, AttributeError) as e:
        raise ValueError("Ungültiger Ausschnitt.") from e
    x, y = max(0.0, min(1.0, x)), max(0.0, min(1.0, y))
    w, h = max(0.0, min(1.0 - x, w)), max(0.0, min(1.0 - y, h))
    if w < 0.03 or h < 0.02:
        raise ValueError("Der Rahmen ist zu klein. Zieh ihn um den ganzen Schriftzug.")
    return {"x": round(x, 4), "y": round(y, 4), "w": round(w, 4), "h": round(h, 4)}


def grid_for(img: Image.Image, region: dict) -> tuple[int, int]:
    """Rastergröße mit dem Seitenverhältnis des Ausschnitts (in Pixeln gemessen)."""
    aspect = (region["w"] * img.width) / max(1e-6, region["h"] * img.height)
    gw = max(4, min(96, round(math.sqrt(GRID_CELLS * aspect))))
    gh = max(3, min(48, round(GRID_CELLS / gw)))
    return gw, gh


def crop(img: Image.Image, region: dict) -> Image.Image:
    box = (round(region["x"] * img.width), round(region["y"] * img.height),
           round((region["x"] + region["w"]) * img.width), round((region["y"] + region["h"]) * img.height))
    if box[2] - box[0] < 2 or box[3] - box[1] < 2:
        raise ValueError("Der Ausschnitt ist zu klein für dieses Bild.")
    return img.crop(box)


def vector(img: Image.Image, region: dict, grid: tuple[int, int]) -> list[float]:
    """Farbwerte des Ausschnitts als Liste (R, G, B je Rasterfeld)."""
    small = crop(img, region).resize((int(grid[0]), int(grid[1])), Image.BOX)
    return [float(v) for v in small.tobytes()]


def std(vec: list[float]) -> float:
    n = len(vec)
    if not n:
        return 0.0
    mean = sum(vec) / n
    return math.sqrt(sum((v - mean) ** 2 for v in vec) / n)


def ncc(a: list[float], b: list[float]) -> float:
    """Normierte Kreuzkorrelation zweier gleich langer Vektoren (−1 … 1)."""
    n = len(a)
    if n == 0 or n != len(b):
        return 0.0
    ma, mb = sum(a) / n, sum(b) / n
    num = da = db = 0.0
    for x, y in zip(a, b):
        x -= ma
        y -= mb
        num += x * y
        da += x * x
        db += y * y
    if da <= 0 or db <= 0:
        return 0.0
    return num / math.sqrt(da * db)


def match(img: Image.Image, template: dict) -> float:
    """Übereinstimmung eines Standbilds mit einem Todesbild (0 … 1)."""
    vec = vector(img, template["region"], template["grid"])
    # Nahezu einfarbig (Schwarzbild, Überblendung): kein Muster, kein Treffer.
    if std(vec) < max(MIN_STD, 0.2 * float(template.get("std") or 0)):
        return 0.0
    return max(0.0, ncc(vec, template["vector"]))


def make_template(img: Image.Image, region: dict) -> dict:
    """Todesbild aus einem Standbild und einem Ausschnitt anlegen."""
    region = clean_region(region)
    grid = grid_for(img, region)
    vec = vector(img, region, grid)
    s = std(vec)
    if s < MIN_STD * 2:
        raise ValueError("In diesem Ausschnitt ist kaum etwas zu sehen (fast einfarbig). Nimm das Bild auf, "
                         "während der Schriftzug deutlich zu sehen ist, und zieh den Rahmen eng darum.")
    part = crop(img, region)
    if part.width > PREVIEW_MAX_W:
        part = part.resize((PREVIEW_MAX_W, max(1, round(part.height * PREVIEW_MAX_W / part.width))), Image.LANCZOS)
    return {"region": region, "grid": list(grid), "vector": [round(v, 1) for v in vec], "std": round(s, 2),
            "preview": encode_png(part)}
