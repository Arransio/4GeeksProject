"""PDF → Texto plano via PyMuPDF (fitz).

Convierte PDFs a texto plano para el pipeline de RFP.
Mantiene estructura básica (párrafos) para análisis posteriores.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Optional

LOGGER = logging.getLogger("healthcore.rfp_intake.converter")


def pdf_to_text(pdf_path: str) -> str:
    """Convierte un PDF a texto plano usando PyMuPDF.

    Args:
        pdf_path: Ruta absoluta o relativa al archivo PDF.

    Returns:
        Texto plano extraído del PDF.

    Raises:
        FileNotFoundError: Si el PDF no existe.
        ValueError: Si el PDF está vacío o no se pudo extraer texto.
    """
    import fitz  # PyMuPDF

    path = Path(pdf_path)
    if not path.exists():
        raise FileNotFoundError(f"PDF no encontrado: {pdf_path}")

    doc = fitz.open(str(path))
    if doc.page_count == 0:
        doc.close()
        raise ValueError(f"El PDF no tiene páginas: {pdf_path}")

    pages = []
    for page_num in range(doc.page_count):
        page = doc[page_num]
        text = page.get_text()
        if text.strip():
            pages.append(text.strip())

    page_count = doc.page_count
    doc.close()

    if not pages:
        raise ValueError(f"No se pudo extraer texto del PDF: {pdf_path}")

    full_text = "\n\n".join(pages)
    LOGGER.info(
        "PDF convertido: %s (%d páginas, %d caracteres)",
        path.name, page_count, len(full_text),
    )
    return full_text


def count_words(text: str) -> int:
    """Cuenta palabras en un texto."""
    return len(text.split())