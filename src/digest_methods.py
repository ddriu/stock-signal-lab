"""Presentation of independent persisted method results, never a new signal."""
from __future__ import annotations

from collections.abc import Mapping
from html import escape
from math import isfinite
import re

from src.signal_engine import LABEL_STRONG

METHODS = (
    ("technical", "Técnico · días o semanas"),
    ("growth", "Crecimiento + momentum"),
    ("thesis", "Largo plazo · tesis y valoración"),
)


def _note(value):
    return value if type(value) in {int, float} and isfinite(value) and 0 <= value <= 100 else None


def _line(value, limit=132):
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[:limit - 1].rsplit(" ", 1)[0] + "…"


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
        missing = len(candidates) - len(verified)
        pending = sorted([item for item in candidates if item.get("strong") and not item.get("verified")], key=rank)
        strong = sorted([item for item in verified if item.get("strong")], key=rank)
        if key == "thesis":
            featured = sorted(verified, key=lambda item: item["ticker"] or "")
            coverage = f"{len(verified)} lecturas de tesis verificadas; faltan {missing}. No es una señal de entrada."
        else:
            featured = strong
            coverage = (f"{len(strong)} entradas fuertes verificadas entre {len(verified)} valores evaluados; "
                        f"faltan {missing}.")
        held = sorted([item for item in positions if item.get("strong") or
                       (key == "thesis" and item.get("verified"))], key=rank)
        sections.append({"key": key, "title": title, "coverage": coverage,
            "featured": featured, "pending": pending, "held": held})
    return sections


def method_display_score(item):
    if "scores" in item:
        return " / ".join(f"{n:g}" if n is not None else "N/D" for n in item["scores"])
    score = item.get("score")
    return f"{score:g}/100" if score is not None else "N/D"


def methods_email(rows):
    """Two narrow mobile columns, three excerpts per method, full list in app."""
    blocks, lines = [], []
    for section in method_sections(rows):
        title, coverage = section["title"], section["coverage"]
        lines.extend([title, coverage])
        blocks.extend([f"<h2 style='font-size:17px'>{escape(title)}</h2>",
                       f"<p style='font-size:14px'>{escape(coverage)}</p>"])
        cells = []
        for item in section["featured"][:3]:
            ticker, session, reason = str(item["ticker"]), str(item["session"]), item["reason"]
            score = method_display_score(item)
            if section["key"] == "thesis":
                score = f"Calidad / valoración / riesgo: {score}"
            lines.append(f"{ticker} · {score} · {session} — {reason}")
            cells.append(f"<tr><td style='padding:5px 8px;vertical-align:top'><strong>{escape(ticker)}</strong>"
                         f"<br>{escape(score)}<br><small>{escape(session)}</small></td>"
                         f"<td style='padding:5px 8px'>{escape(reason)}</td></tr>")
        if cells:
            blocks.append("<table style='width:100%;font-size:13px;border-collapse:collapse'><tbody>"
                          + "".join(cells) + "</tbody></table>")
        for key, label in (("pending", "Señales fuertes pendientes de verificar"),
                           ("held", "En cartera · revisar, no es una entrada nueva")):
            items = section[key]
            if items:
                sample = ", ".join(f"{item['ticker']} {method_display_score(item)} ({item.get('session') or 'N/D'})"
                                   + (" · sin verificar" if key == "held" and not item.get("verified") else "")
                                   for item in items[:2])
                text = f"{label} ({len(items)}): {sample}."
                lines.append(text)
                blocks.append(f"<p style='font-size:13px'>{escape(text)}</p>")
        lines.append("")
    return lines, blocks
