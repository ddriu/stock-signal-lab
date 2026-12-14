"""Presentation of independent persisted method results, never a new signal."""
from __future__ import annotations

from collections.abc import Mapping
from html import escape
from math import isfinite
import re

from src.signal_engine import LABEL_BUY, LABEL_STRONG, LABEL_WATCH

METHODS = (
    ("technical", "Técnico · días o semanas"),
    ("growth", "Crecimiento + momentum"),
    ("thesis", "Largo plazo · tesis y valoración"),
)
FOLLOWUP_READINGS = {
    "technical": frozenset({LABEL_BUY, LABEL_WATCH}),
    "growth": frozenset({"Entrada candidata", "Vigilancia activa"}),
}


def _note(value):
    return value if type(value) in {int, float} and isfinite(value) and 0 <= value <= 100 else None


def _line(value, limit=132):
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[:limit - 1].rsplit(" ", 1)[0] + "…"


def _quantity(number, singular, plural):
    return f"{number} {singular if number == 1 else plural}"


def method_readings(policy, observed, *, session, price_bound, quality):
    if not policy:
        return {}
    technical = policy.get("technical_entry")
    attestation = policy.get("closed_price_validation")
    currency = policy.get("currency")
    checked_price = (bool(price_bound) and isinstance(currency, str)
        and re.fullmatch(r"[A-Z]{3}", currency) is not None
        and currency not in {"XXX", "ZZZ", "NAN"}
        and isinstance(attestation, Mapping) and attestation.get("contract") == "completed-daily-v1"
        and attestation.get("session") == session)
    if not isinstance(technical, Mapping):
        technical = {"score": observed.get("entry_score"), "reading": observed.get("entry_label")}
    tech_score = _note(technical.get("score"))
    tech_label = _line(technical.get("reading"))
    tech_confirmed = (checked_price and tech_score is not None and bool(tech_label)
                      and observed.get("entry_score") == tech_score
                      and observed.get("entry_label") == tech_label)
    primary = policy["primary"]
    score = _note(primary.get("score"))
    growth_confirmed = (checked_price and score is not None
        and primary.get("data_status") == "complete" and quality.get("block_entry") is False)
    traits = policy["comparative"]
    scores = [_note(traits.get(key)) for key in ("quality_score", "valuation_score", "risk_score")]
    major_reason = next((str(value) for value in (primary.get("positive_factors") or [])
                         if isinstance(value, str) and value.strip()), "")
    return {
        "technical": {"score": tech_score, "reading": tech_label,
            "strong": tech_score is not None and tech_label == LABEL_STRONG,
            "verified": bool(tech_confirmed), "reason": _line(technical.get("reason") or
                ("Cierre y nota contrastados con el análisis guardado." if tech_confirmed
                 else "Falta acreditar el cierre o la nota técnica."))},
        "growth": {"score": score, "reading": _line(primary.get("status")),
            "strong": score is not None and primary.get("status") == LABEL_STRONG,
            "verified": bool(growth_confirmed),
            "reason": _line((major_reason or primary.get("entry_reading")) if growth_confirmed
                            else next(iter(quality.get("reasons") or []), "Cierre o fundamentales pendientes."))},
        "thesis": {"scores": scores, "reading": "Lectura de tesis",
            "strong": False, "verified": bool(checked_price and traits.get("data_status") == "complete"
                                             and all(value is not None for value in scores)),
            "reason": _line(traits.get("reading") or "Sin evidencia suficiente para la tesis.")},
    }


def method_sections(rows):
    universe = [row for row in rows if isinstance(row, Mapping)]
    sections = []
    for key, title in METHODS:
        candidates, positions = [], []
        for row in universe:
            reading = (row.get("methods") or {}).get(key)
            item = {"ticker": row.get("ticker"), "session": row.get("session"), **(reading or {})}
            (positions if row.get("held") else candidates).append(item)

        def rank(item):
            return (-(item.get("score") or 0), item.get("ticker") or "")

        verified = [item for item in candidates if item.get("verified")]
        unverified = [item for item in candidates if not item.get("verified")]
        missing = len(unverified)
        pending = sorted([item for item in unverified if item.get("strong")], key=rank)
        strong = sorted([item for item in verified if item.get("strong")], key=rank)
        followup = sorted([
            item for item in verified if not item.get("strong")
            and item.get("reading") in FOLLOWUP_READINGS.get(key, ())
        ], key=rank)
        gap = f"; {'falta' if missing == 1 else 'faltan'} {missing}" if missing else ""
        if key == "thesis":
            featured = sorted(verified, key=lambda item: item["ticker"] or "")
            count = _quantity(len(verified), "lectura de tesis verificada", "lecturas de tesis verificadas")
            coverage = f"{count}{gap}. No es una señal de entrada."
        else:
            featured = strong
            count = _quantity(len(strong), "entrada fuerte verificada", "entradas fuertes verificadas")
            checked = _quantity(len(verified), "valor evaluado", "valores evaluados")
            coverage = f"{count} entre {checked}{gap}."
        held = sorted([item for item in positions if item.get("strong") or
                       (key == "thesis" and item.get("verified"))], key=rank)
        sections.append({"key": key, "title": title, "coverage": coverage,
            "featured": featured, "followup": followup, "pending": pending,
            "missing": missing, "held": held})
    return sections


def method_display_score(item):
    if "scores" in item:
        return " / ".join(f"{n:g}" if n is not None else "N/D" for n in item["scores"])
    score = item.get("score")
    return f"{score:g}/100" if score is not None else "N/D"


def methods_coverage_partial(rows):
    """Evaluate the archived evidence, without changing method results."""
    return any(((row.get("methods") or {}).get(key) or {}).get("verified") is not True
               for row in rows for key, _title in METHODS)


def methods_email(rows):
    """Put verified entries first; incomplete data and holdings are not entries."""
    blocks, lines = [], []
    sections = method_sections(rows)
    entries = [section for section in sections if section["key"] != "thesis"]
    thesis = next(section for section in sections if section["key"] == "thesis")

    def heading(value, level=2):
        if lines:
            lines.append("")
        lines.append(value)
        blocks.append(f"<h{level} style='font-size:{18 if level == 2 else 15}px'>"
                      f"{escape(value)}</h{level}>")

    def paragraph(value):
        lines.append(value)
        blocks.append(f"<p>{escape(value)}</p>")

    def readings(items, *, limit, show_reading=False, long_term=False):
        items_html = []
        for item in items[:limit]:
            score = method_display_score(item)
            if long_term:
                score = "Calidad / valoración / riesgo: " + score
            reading = f" · {item['reading']}" if show_reading else ""
            reason = _line(item.get("reason"))
            ticker = str(item["ticker"])
            detail = f" · {score} · {item.get('session') or 'N/D'}{reading}"
            if reason:
                detail += f" — {reason}"
            lines.append(f"- {ticker}{detail}")
            items_html.append(f"<li style='margin:5px 0'><strong>{escape(ticker)}</strong>"
                              f"{escape(detail)}</li>")
        if items_html:
            blocks.append("<ul style='padding-left:22px'>" + "".join(items_html) + "</ul>")
        if len(items) > limit:
            paragraph(_quantity(len(items) - limit, "lectura más", "lecturas más") + " en el informe completo.")

    heading("Entradas fuertes verificadas")
    for section in entries:
        heading(section["title"], 3)
        paragraph(section["coverage"])
        readings(section["featured"], limit=3)

    heading("Seguimiento · no son entradas fuertes")
    for section in entries:
        items = section["followup"]
        if items:
            heading(section["title"], 3)
            readings(items, limit=2, show_reading=True)
    if not any(section["followup"] for section in entries):
        paragraph("Sin candidatas de seguimiento verificadas entre los valores evaluados.")

    if any(section["missing"] for section in sections):
        heading("Datos pendientes de verificar")
        for section in sections:
            if section["missing"]:
                sample = ", ".join(str(item["ticker"]) for item in section["pending"][:2])
                paragraph(f"{section['title']}: {section['missing']} sin verificar."
                          + (f" Por comprobar: {sample}." if sample else ""))

    heading(thesis["title"])
    paragraph(thesis["coverage"])
    readings(thesis["featured"], limit=2, long_term=True)
    lines.append("")
    return lines, blocks
