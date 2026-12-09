"""Signature électronique — normalisation de l'image et apposition sur PDF.

Spec 2026-12-09-signature-electronique :

- §2 : ré-encodage Pillow de l'image tracée/importée — PNG/JPG uniquement,
  conversion RGBA, recadrage des marges vides, largeur ≤ 1200 px, export PNG
  sans métadonnées (l'EXIF disparaît au ré-encodage).
- §4 : tampon « image + attribution » en bas de la dernière page des PDF
  uploadés (overlay pypdf ; la page de tampon est rendue par WeasyPrint pour
  que l'attribution soit du VRAI texte extractible). La convention générée par
  l'appli, elle, est re-rendue depuis le template (aucun calcul de
  coordonnées) — ce module ne la concerne pas.
"""

from __future__ import annotations

import base64
import binascii
import html
import io
import re
from datetime import date

_MAX_SIGNATURE_BYTES = 5 * 1024 * 1024  # 5 Mo — vérifié avant décodage
_MAX_WIDTH_PX = 1200
_MIN_SCALE = 0.5  # en dessous : le tampon écraserait le texte → erreur explicite
_BOTTOM_MARGIN_PT = 14.0
_TEXT_GAP_PT = 6.0
_STAMP_WIDTH_PT = 240.0
_STAMP_HEIGHT_PT = 110.0

_MONTHS_FR = (
    "janvier",
    "février",
    "mars",
    "avril",
    "mai",
    "juin",
    "juillet",
    "août",
    "septembre",
    "octobre",
    "novembre",
    "décembre",
)


class SignatureImageError(ValueError):
    """Image de signature absente, illisible, animée, trop lourde ou vide."""


class SignatureStampError(ValueError):
    """Aucune place en bas de la dernière page sans chevaucher le texte."""


def format_fr_date(d: date) -> str:
    """Date en français long : « 9 décembre 2026 », « 1er janvier 2026 »."""
    month = _MONTHS_FR[d.month - 1]
    if d.day == 1:
        return f"1er {month} {d.year}"
    return f"{d.day} {month} {d.year}"


def parse_signature_data_uri(uri: str) -> bytes:
    """Extrait les octets d'une data URI PNG/JPG base64 (tracé ou import).

    Raises:
        SignatureImageError: URI vide, MIME non pris en charge ou base64
            corrompu.
    """
    uri = (uri or "").strip()
    if not uri:
        raise SignatureImageError("Signature manquante — tracez ou importez votre signature.")
    match = re.match(r"^data:image/(?:png|jpeg);base64,(.+)$", uri, re.DOTALL)
    if not match:
        raise SignatureImageError("Format de signature non pris en charge — PNG ou JPG attendu.")
    try:
        return base64.b64decode(match.group(1), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise SignatureImageError("Données de signature illisibles.") from exc


def normalize_signature_image(data: bytes) -> bytes:
    """Ré-encode une image de signature : PNG sans métadonnées, prête au PDF.

    Vérifications : ≤ 5 Mo (avant décodage), format PNG/JPEG non animé, image
    chargée ; puis conversion RGBA, recadrage sur le contenu (pixels visibles
    non quasi-blancs), réduction à ≤ 1200 px de large (LANCZOS) et export PNG
    — le ré-encodage supprime toute métadonnée (EXIF).

    Raises:
        SignatureImageError: données vides, illisibles, format non pris en
            charge, animées, trop volumineuses ou sans contenu visible.
    """
    from PIL import Image

    if not data:
        raise SignatureImageError("Signature manquante — tracez ou importez votre signature.")
    if len(data) > _MAX_SIGNATURE_BYTES:
        raise SignatureImageError("L'image de signature dépasse la limite de 5 Mo.")
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
    except Exception as exc:  # OSError/SyntaxError/UnidentifiedImageError…
        raise SignatureImageError("Image de signature illisible.") from exc

    if getattr(img, "n_frames", 1) > 1 or getattr(img, "is_animated", False):
        raise SignatureImageError("Image animée non prise en charge.")
    if img.format not in ("PNG", "JPEG"):
        raise SignatureImageError("Format non pris en charge — PNG ou JPG attendu.")

    img = img.convert("RGBA")
    # Contenu = pixel visible ET non « quasi-blanc opaque » (une photo de
    # signature sur papier blanc ne doit pas être recadrée à plat).
    flat = Image.new("RGBA", img.size, (255, 255, 255, 255))
    flat.alpha_composite(img)
    mask = flat.convert("L").point(lambda p: 255 if p <= 244 else 0)
    bbox = mask.getbbox()
    if bbox is None:
        raise SignatureImageError("Signature vide — tracez ou importez votre signature.")
    cropped = img.crop(bbox)

    if cropped.width > _MAX_WIDTH_PX:
        ratio = _MAX_WIDTH_PX / cropped.width
        cropped = cropped.resize(
            (_MAX_WIDTH_PX, max(1, round(cropped.height * ratio))), Image.LANCZOS
        )

    out = io.BytesIO()
    cropped.save(out, format="PNG")  # sans info= → aucune métadonnée EXIF
    return out.getvalue()


def compute_stamp_placement(
    *,
    page_w: float,
    page_h: float,
    min_text_y: float,
    stamp_w: float,
    stamp_h: float,
) -> tuple[float, float, float]:
    """Position (échelle, x, y) du tampon en bas de page, sous le texte.

    La bande disponible s'étend de la marge basse (``_BOTTOM_MARGIN_PT``)
    jusqu'au texte le plus bas de la page moins ``_TEXT_GAP_PT``.

    Raises:
        SignatureStampError: la bande est trop étroite (échelle < 0.5) —
            apposer le tampon chevaucherait le texte.
    """
    band_h = min_text_y - _TEXT_GAP_PT - _BOTTOM_MARGIN_PT
    scale = min(1.0, band_h / stamp_h, page_w / stamp_w)
    if scale < _MIN_SCALE:
        raise SignatureStampError(
            "Pas assez de place en bas de la dernière page pour apposer la "
            "signature sans chevaucher le texte."
        )
    tx = (page_w - stamp_w * scale) / 2
    return scale, tx, _BOTTOM_MARGIN_PT


def stamp_last_page(pdf: bytes, signature_png: bytes, attribution_lines: list[str]) -> bytes:
    """Appose l'image de signature + attribution en bas de la dernière page.

    Le nombre de pages est inchangé (fusion pypdf) ; l'attribution est du vrai
    texte extractible (page de tampon rendue par WeasyPrint).

    Raises:
        SignatureStampError: pas assez de place sans chevaucher le texte.
    """
    from pypdf import PdfReader, PdfWriter, Transformation
    from weasyprint import HTML as WP

    writer = PdfWriter(clone_from=io.BytesIO(pdf))
    last = writer.pages[-1]
    page_w = float(last.mediabox.width)
    page_h = float(last.mediabox.height)

    text_ys: list[float] = []

    def _visitor(_text, cm, tm, _fd, _fs):
        if _text and _text.strip():
            # y de la baseline en coordonnées page (CTM × TM).
            text_ys.append(cm[1] * tm[4] + cm[3] * tm[5] + cm[5])

    last.extract_text(visitor_text=_visitor)
    min_text_y = min(text_ys) if text_ys else page_h

    scale, tx, ty = compute_stamp_placement(
        page_w=page_w,
        page_h=page_h,
        min_text_y=min_text_y,
        stamp_w=_STAMP_WIDTH_PT,
        stamp_h=_STAMP_HEIGHT_PT,
    )

    data_uri = "data:image/png;base64," + base64.b64encode(signature_png).decode("ascii")
    lines_html = "".join(f"<p>{html.escape(line)}</p>" for line in attribution_lines)
    stamp_html = f"""<!doctype html>
<html lang="fr"><head><meta charset="utf-8"><style>
@page {{ size: {_STAMP_WIDTH_PT}pt {_STAMP_HEIGHT_PT}pt; margin: 0; }}
body {{ margin: 0; font-family: sans-serif; font-size: 8.5pt; text-align: center; color: #000; }}
img {{ max-width: 230pt; max-height: 58pt; }}
p {{ margin: 1pt 0; }}
</style></head><body>
<img src="{data_uri}" alt="">
{lines_html}
</body></html>"""
    stamp_page = PdfReader(io.BytesIO(WP(string=stamp_html).write_pdf())).pages[0]

    last.merge_transformed_page(stamp_page, Transformation().scale(scale, scale).translate(tx, ty))
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()
