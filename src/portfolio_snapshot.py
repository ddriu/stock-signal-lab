"""Resumen estable de fotografías de cartera para portada y exportaciones."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
import math

import pandas as pd

from src.data_sources import convert_currency
from src.instruments import resolve_analysis_ticker
from src.market_data_quality import quote_freshness


HOME_GROUPED_PLATFORMS = ("Civislend", "Segofactoring")


@dataclass(frozen=True)
class PortfolioSnapshotSummary:
    """Cifras reconciliadas de la última fotografía disponible."""

    snapshot_date: str
    line_count: int
    investment_count: int
    platform_count: int
    analyzable_count: int
    value_eur: float
    cost_estimate_eur: float | None
    gain_loss_eur: float | None
    return_pct: float | None


@dataclass(frozen=True)
class PortfolioRefreshSummary:
    """Procedencia de los valores mostrados para una fotografía de cartera."""

    market_priced_count: int
    manual_count: int
    pending_count: int
    market_as_of: str | None


def preferred_portfolio_summary(
    declared: PortfolioSnapshotSummary | None,
    market_estimate: PortfolioSnapshotSummary | None,
    refresh: PortfolioRefreshSummary | None,
) -> tuple[PortfolioSnapshotSummary | None, bool]:
    """Elige la cifra más reciente sin ocultar que es una estimación.

    La fotografía importada conserva cantidades, costes y activos manuales. Cuando
    al menos una posición cotizada se ha revalorizado, la portada debe mostrar el
    resumen mixto actualizado como cifra principal, no la fotografía antigua.
    """

    if (
        market_estimate is not None
        and refresh is not None
        and refresh.market_priced_count > 0
    ):
        return market_estimate, True
    return declared, False


def compare_portfolio_valuations(
    declared: pd.DataFrame,
    market_estimate: pd.DataFrame,
) -> pd.DataFrame:
    """Compara el valor declarado por el bróker con una estimación de mercado."""

    columns = [
        "platform", "asset_name", "analysis_ticker", "declared_value_eur",
        "market_value_eur", "difference_eur", "declared_gain_loss_eur",
        "market_gain_loss_eur", "valuation_status", "market_as_of",
    ]
    if declared.empty:
        return pd.DataFrame(columns=columns)
    if len(declared) != len(market_estimate):
        raise ValueError(
            "La estimación de mercado debe contener las mismas posiciones que la fotografía."
        )
    source = declared.reset_index(drop=True)
    estimate = market_estimate.reset_index(drop=True)
    result = pd.DataFrame(index=source.index)
    for column in ("platform", "asset_name", "analysis_ticker"):
        result[column] = source.get(column, pd.Series("", index=source.index))
    result["declared_value_eur"] = pd.to_numeric(
        source.get("value_eur", pd.Series(0.0, index=source.index)), errors="coerce"
    ).fillna(0.0)
    result["market_value_eur"] = pd.to_numeric(
        estimate.get("value_eur", result["declared_value_eur"]), errors="coerce"
    ).fillna(result["declared_value_eur"])
    result["difference_eur"] = result["market_value_eur"] - result["declared_value_eur"]
    result["declared_gain_loss_eur"] = pd.to_numeric(
        source.get("gain_loss_eur", pd.Series(index=source.index, dtype=float)),
        errors="coerce",
    )
    result["market_gain_loss_eur"] = pd.to_numeric(
        estimate.get("gain_loss_eur", result["declared_gain_loss_eur"]),
        errors="coerce",
    )
    result["valuation_status"] = estimate.get(
        "valuation_status", pd.Series("Dato manual", index=source.index)
    ).fillna("Dato manual")
    result["market_as_of"] = estimate.get(
        "market_as_of", pd.Series("", index=source.index)
    ).fillna("")
    return result.loc[:, columns]


def portfolio_platform_reconciliation(
    declared: pd.DataFrame,
    market_estimate: pd.DataFrame,
) -> pd.DataFrame:
    """Resume por plataforma el valor declarado y la estimación actualizable."""

    comparison = compare_portfolio_valuations(declared, market_estimate)
    columns = [
        "platform", "declared_value_eur", "declared_gain_loss_eur",
        "market_value_eur", "market_gain_loss_eur", "difference_eur",
        "market_priced_count", "line_count",
    ]
    if comparison.empty:
        return pd.DataFrame(columns=columns)
    comparison["market_priced"] = (
        comparison["valuation_status"].astype(str) == "Precio actualizado"
    ).astype(int)
    grouped = (
        comparison.groupby("platform", dropna=False)
        .agg(
            declared_value_eur=("declared_value_eur", "sum"),
            declared_gain_loss_eur=("declared_gain_loss_eur", "sum"),
            market_value_eur=("market_value_eur", "sum"),
            market_gain_loss_eur=("market_gain_loss_eur", "sum"),
            difference_eur=("difference_eur", "sum"),
            market_priced_count=("market_priced", "sum"),
            line_count=("asset_name", "size"),
        )
        .reset_index()
    )
    return grouped.loc[:, columns]


def refresh_portfolio_snapshot_prices(
    positions: pd.DataFrame,
    latest_prices: dict[str, float],
    rates_per_eur: dict[str, float],
    *,
    price_dates: dict[str, object] | None = None,
    reference_date: object | None = None,
) -> tuple[pd.DataFrame, PortfolioRefreshSummary]:
    """Revaloriza sólo las partidas con ticker y cantidad comprobables.

    La fotografía sigue siendo la fuente de cantidades y costes. Los activos sin
    ticker (efectivo, Civislend, Segofactoring...) conservan su último valor manual
    para no inventar una cotización. El resultado es sólo de presentación y no
    modifica la fotografía persistida.
    """

    if positions.empty:
        return positions.copy(), PortfolioRefreshSummary(0, 0, 0, None)

    refreshed = positions.copy()
    if "valuation_status" not in refreshed.columns:
        refreshed["valuation_status"] = ""
    if "market_as_of" not in refreshed.columns:
        refreshed["market_as_of"] = ""

    market_priced = 0
    manual = 0
    pending = 0
    observed_dates: list[pd.Timestamp] = []
    price_dates = price_dates or {}

    for index, row in refreshed.iterrows():
        stored_ticker = str(row.get("analysis_ticker") or "").strip().upper()
        ticker = resolve_analysis_ticker(stored_ticker) if stored_ticker else ""
        quantity = pd.to_numeric(row.get("quantity"), errors="coerce")
        currency = str(row.get("currency") or "EUR").strip().upper()
        current_price = latest_prices.get(ticker)

        if not ticker:
            refreshed.at[index, "valuation_status"] = "Dato manual"
            manual += 1
            continue
        if pd.isna(quantity) or float(quantity) <= 0:
            # Una valoración introducida por importe sigue siendo válida aunque no
            # permita recalcularla con una cotización. No debe presentarse como un
            # error ni desaparecer de los totales.
            refreshed.at[index, "valuation_status"] = "Dato manual (sin cantidad)"
            manual += 1
            continue
        if current_price is None or not math.isfinite(float(current_price)) or float(current_price) <= 0:
            refreshed.at[index, "valuation_status"] = "Precio pendiente"
            pending += 1
            continue

        freshness = quote_freshness(
            price_dates.get(ticker), reference_date=reference_date
        )
        if not freshness.fresh:
            refreshed.at[index, "valuation_status"] = freshness.status
            if freshness.market_date is not None:
                refreshed.at[index, "market_as_of"] = freshness.market_date.isoformat()
            pending += 1
            continue

        try:
            value_eur = float(
                convert_currency(
                    float(quantity) * float(current_price),
                    currency,
                    "EUR",
                    rates_per_eur,
                )
            )
        except (TypeError, ValueError):
            refreshed.at[index, "valuation_status"] = "Cambio de moneda pendiente"
            pending += 1
            continue

        refreshed.at[index, "current_price"] = float(current_price)
        refreshed.at[index, "value_eur"] = value_eur
        cost = pd.to_numeric(row.get("cost_estimate_eur"), errors="coerce")
        if pd.notna(cost):
            gain = value_eur - float(cost)
            refreshed.at[index, "gain_loss_eur"] = gain
            refreshed.at[index, "return_pct"] = (
                gain / float(cost) * 100.0 if float(cost) > 0 else None
            )
        refreshed.at[index, "valuation_status"] = "Precio actualizado"
        raw_date = price_dates.get(ticker)
        parsed_date = pd.to_datetime(raw_date, errors="coerce")
        if pd.notna(parsed_date):
            normalized_date = pd.Timestamp(parsed_date).date().isoformat()
            refreshed.at[index, "market_as_of"] = normalized_date
            observed_dates.append(pd.Timestamp(parsed_date))
        market_priced += 1

    market_as_of = (
        max(observed_dates).date().isoformat() if observed_dates else None
    )
    return refreshed, PortfolioRefreshSummary(
        market_priced_count=market_priced,
        manual_count=manual,
        pending_count=pending,
        market_as_of=market_as_of,
    )


def read_portfolio_scope(journal) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Return reconciled photo rows OR ledger-only rows, never their union.

    An empty result after a sale is authoritative. Ledger prices and costs from
    before the photo are not evidence of the cost of a new position.
    """
    from src.journal import calculate_open_positions
    from src.supabase_journal import JournalStorageError

    def read(method):
        reader = getattr(journal, method, None)
        frame = reader() if callable(reader) else pd.DataFrame()
        if (not isinstance(frame, pd.DataFrame) or frame.attrs.get("possibly_truncated")
                or ("owner" in frame and not frame["owner"].eq(journal.owner).fillna(False).all())):
            raise JournalStorageError("Cartera incompleta o propietario no verificable.")
        return frame

    latest, _ = latest_portfolio_snapshot(read("list_portfolio_snapshot_positions"))
    if latest.empty and callable(getattr(journal, "open_positions", None)):
        return latest, read("open_positions")
    operations = read("list_operations")
    if not latest.empty:
        # Undated operations cannot supersede a dated photo.
        if operations.empty or "executed_at" not in operations:
            return latest, pd.DataFrame()
        dates = pd.to_datetime(operations["executed_at"], errors="coerce", utc=True)
        if not dates.ge(pd.to_datetime(latest["snapshot_date"].iloc[0], utc=True).normalize()).any():
            return latest, pd.DataFrame()
    opened = calculate_open_positions(operations)
    if latest.empty:
        return latest, opened
    return reconcile_current_portfolio(latest, operations, opened), pd.DataFrame()


def reconcile_current_portfolio(
    snapshot: pd.DataFrame,
    operations: pd.DataFrame,
    positions_dashboard: pd.DataFrame,
) -> pd.DataFrame:
    """Construye una sola vista actual a partir de fotografía y diario.

    La fotografía conserva fondos, efectivo e inversiones alternativas. Cuando un
    ticker tiene movimientos posteriores a la foto, su posición abierta reconstruida
    pasa a ser la fuente prioritaria. Una foto completa reciente prevalece sobre
    compras antiguas del diario: así una venta declarada desde el bróker no reaparece.
    La función es sólo de presentación: no borra el histórico.
    """

    if operations.empty or "ticker" not in operations.columns:
        return snapshot.copy()

    frame = snapshot.copy()
    if frame.empty:
        frame = pd.DataFrame(
            columns=[
                "snapshot_date", "platform", "asset_name", "raw_identifier",
                "analysis_ticker", "asset_type", "portfolio_block", "quantity",
                "current_price", "currency", "value_eur", "return_pct",
                "cost_estimate_eur", "gain_loss_eur", "comments", "source",
                "notes", "valuation_status", "market_as_of",
            ]
        )

    resolved_snapshot = frame.get(
        "analysis_ticker", pd.Series("", index=frame.index)
    ).fillna("").astype(str).map(
        lambda value: resolve_analysis_ticker(value.strip().upper()) if value.strip() else ""
    )
    accounts = frame.get("platform", pd.Series("", index=frame.index)).fillna("").astype(str).str.strip()
    snapshot_dates = pd.to_datetime(
        frame.get("snapshot_date", pd.Series(index=frame.index, dtype=object)),
        errors="coerce", utc=True,
    )
    default_snapshot_date = (
        snapshot_dates.max().date().isoformat()
        if snapshot_dates.notna().any()
        else date.today().isoformat()
    )

    def effective_account(ticker: str, account: object) -> str | None:
        value = "" if account is None or pd.isna(account) else str(account).strip()
        if value and value != "Sin especificar":
            return value
        candidates = set(accounts.loc[resolved_snapshot == ticker])
        if not candidates and not positions_dashboard.empty:
            candidates = {
                str(row.get("account_name") or "").strip()
                for row in positions_dashboard.to_dict("records")
                if resolve_analysis_ticker(str(row.get("ticker") or "").strip().upper()) == ticker
            }
        # Los diarios antiguos no guardaban cuenta. Sólo podemos adjudicarlos
        # cuando existe una única cuenta; ante dos brókers conservamos la foto.
        return next(iter(candidates)) if len(candidates) == 1 else ("" if not candidates else None)

    operated_keys: set[tuple[str, str]] = set()
    operation_dates: dict[tuple[str, str], str] = {}
    for operation in operations.to_dict("records"):
        raw_ticker = str(operation.get("ticker") or "").strip().upper()
        if not raw_ticker:
            continue
        raw_account = operation.get("account_name")
        account = "" if raw_account is None or pd.isna(raw_account) else str(raw_account).strip()
        notes = str(operation.get("notes") or "")
        if account.endswith(" · cierre histórico") or "[CIERRE_HISTORICO:" in notes.upper():
            continue
        ticker = resolve_analysis_ticker(raw_ticker)
        account = effective_account(ticker, account)
        if account is None:
            continue
        key = (ticker, account)
        matching_mask = (resolved_snapshot == ticker) & (accounts == account)
        baseline_mask = matching_mask if matching_mask.any() else accounts == account
        baseline_dates = snapshot_dates.loc[baseline_mask]
        baseline = baseline_dates.max() if baseline_dates.notna().any() else snapshot_dates.max()
        executed = pd.to_datetime(operation.get("executed_at"), errors="coerce", utc=True)
        if pd.notna(baseline) and "executed_at" in operations:
            if pd.isna(executed) or executed.normalize() < baseline.normalize():
                continue
            if executed.normalize() == baseline.normalize():
                updates = pd.to_datetime(
                    frame.loc[baseline_mask].get("updated_at", pd.Series(dtype=object)),
                    errors="coerce", utc=True,
                )
                created = pd.to_datetime(operation.get("created_at"), errors="coerce", utc=True)
                if not updates.notna().any() or pd.isna(created) or created <= updates.max():
                    continue
        operated_keys.add(key)
        if pd.notna(executed):
            operation_dates[key] = max(operation_dates.get(key, ""), executed.date().isoformat())
    if not operated_keys:
        return frame

    replacement_mask = pd.Series(
        [(ticker, account) in operated_keys for ticker, account in zip(resolved_snapshot, accounts)],
        index=frame.index, dtype=bool,
    )
    templates = frame.loc[replacement_mask].copy()
    reconciled = frame.loc[~replacement_mask].copy()

    replacement_rows: list[dict[str, object]] = []
    if not positions_dashboard.empty:
        for position in positions_dashboard.to_dict("records"):
            raw_ticker = str(position.get("ticker") or "").strip().upper()
            ticker = resolve_analysis_ticker(raw_ticker) if raw_ticker else ""
            if not ticker:
                continue
            account_name = effective_account(ticker, position.get("account_name"))
            if account_name is None or (ticker, account_name) not in operated_keys:
                continue

            matching = templates.loc[
                templates.get(
                    "analysis_ticker", pd.Series("", index=templates.index)
                ).fillna("").astype(str).map(
                    lambda value: (
                        resolve_analysis_ticker(value.strip().upper())
                        if value.strip()
                        else ""
                    )
                )
                == ticker
            ]
            if not matching.empty and "platform" in matching:
                matching = matching.loc[
                    matching["platform"].fillna("").astype(str).str.strip()
                    == account_name
                ]
            row = matching.iloc[0].to_dict() if not matching.empty else {}
            if len(matching) > 1:
                row["platform"] = "Varias cuentas"
            if account_name:
                row["platform"] = account_name
            else:
                row.setdefault("platform", "Diario de operaciones")
            row.setdefault("asset_name", raw_ticker or ticker)
            row.setdefault("asset_type", "Acción / ETF")
            row.setdefault("portfolio_block", "Cartera actual")
            # Esta sigue siendo una vista de la misma fotografía completa. Una
            # fecha nueva sólo en esta fila haría que Inicio descartase las demás.
            row.setdefault("snapshot_date", default_snapshot_date)
            row["operation_as_of"] = operation_dates.get((ticker, account_name), "")
            row["raw_identifier"] = raw_ticker or ticker
            row["analysis_ticker"] = ticker
            row["quantity"] = position.get("quantity")
            row["current_price"] = position.get("current_price")
            row["currency"] = str(position.get("currency") or "EUR").upper()

            cost = pd.to_numeric(position.get("cost_basis_eur"), errors="coerce")
            value = pd.to_numeric(position.get("net_value_eur"), errors="coerce")
            gain = pd.to_numeric(position.get("net_pnl_eur"), errors="coerce")
            return_pct = pd.to_numeric(position.get("net_return_pct"), errors="coerce")
            if pd.notna(cost):
                row["cost_estimate_eur"] = float(cost)
            if pd.notna(value):
                row["value_eur"] = float(value)
                row["gain_loss_eur"] = float(gain) if pd.notna(gain) else None
                row["return_pct"] = (
                    float(return_pct) if pd.notna(return_pct) else None
                )
                row["valuation_status"] = "Precio actualizado desde el diario"
                row["source"] = "Diario de operaciones + último precio"
            else:
                # Si hoy no hay precio, mantenemos el último valor manual visible,
                # pero la cantidad y el coste proceden ya del diario.
                fallback_values = pd.to_numeric(
                    matching.get("value_eur", pd.Series(dtype=float)), errors="coerce"
                )
                fallback_value = (
                    float(fallback_values.sum()) if fallback_values.notna().any() else None
                )
                previous_quantities = pd.to_numeric(
                    matching.get("quantity", pd.Series(dtype=float)), errors="coerce"
                )
                previous_quantity = (
                    float(previous_quantities.sum())
                    if not previous_quantities.empty and previous_quantities.notna().all()
                    else None
                )
                new_quantity = pd.to_numeric(position.get("quantity"), errors="coerce")
                can_scale = (
                    fallback_value is not None and previous_quantity is not None
                    and previous_quantity > 0 and pd.notna(new_quantity)
                )
                if can_scale:
                    fallback_value *= float(new_quantity) / previous_quantity
                row["value_eur"] = fallback_value
                row["gain_loss_eur"] = row["return_pct"] = None
                if can_scale and pd.notna(cost):
                    row["gain_loss_eur"] = fallback_value - float(cost)
                    row["return_pct"] = (
                        (fallback_value - float(cost)) / float(cost) * 100.0
                        if float(cost) > 0
                        else None
                    )
                row["valuation_status"] = "Último valor manual; precio pendiente"
                row["source"] = "Diario de operaciones + último valor manual"
            row["notes"] = (
                "Vista reconciliada: cantidades y coste del diario; la fotografía "
                "histórica original no se ha modificado."
            )
            replacement_rows.append(row)

    if replacement_rows:
        replacements = pd.DataFrame(replacement_rows)
        all_columns = list(dict.fromkeys([*frame.columns, *replacements.columns]))
        reconciled = reconciled.reindex(columns=all_columns)
        replacements = replacements.reindex(columns=all_columns)
        reconciled = (
            replacements.copy()
            if reconciled.empty
            else pd.concat([reconciled, replacements], ignore_index=True)
        )
    return reconciled.reset_index(drop=True)


def group_portfolio_snapshot_for_home(positions: pd.DataFrame) -> pd.DataFrame:
    """Agrupa inversiones alternativas en Inicio sin alterar su detalle guardado.

    Civislend y Segofactoring pueden contener muchos proyectos. En la portada interesa
    ver cuánto capital representan en conjunto; la pestaña de cartera conserva cada
    proyecto por separado.
    """

    if positions.empty or "platform" not in positions.columns:
        return positions.copy()

    frame = positions.copy()
    frame["platform"] = frame["platform"].fillna("").astype(str)
    regular = frame.loc[~frame["platform"].isin(HOME_GROUPED_PLATFORMS)].copy()
    grouped_rows: list[pd.Series] = []

    for platform in HOME_GROUPED_PLATFORMS:
        platform_rows = frame.loc[frame["platform"] == platform].copy()
        if platform_rows.empty:
            continue

        grouped = platform_rows.iloc[0].copy()
        project_count = len(platform_rows)
        grouped["asset_name"] = (
            f"{platform} · total invertido"
            + (f" ({project_count} proyectos)" if project_count > 1 else "")
        )
        grouped["asset_type"] = "Inversión alternativa"
        for column in ("analysis_ticker", "raw_identifier"):
            if column in grouped.index:
                grouped[column] = ""
        for column in ("quantity", "current_price"):
            if column in grouped.index:
                grouped[column] = None

        values = pd.to_numeric(platform_rows.get("value_eur"), errors="coerce")
        grouped["value_eur"] = float(values.fillna(0.0).sum())

        cost_values = pd.to_numeric(
            platform_rows.get("cost_estimate_eur", pd.Series(dtype=float)),
            errors="coerce",
        )
        gain_values = pd.to_numeric(
            platform_rows.get("gain_loss_eur", pd.Series(dtype=float)),
            errors="coerce",
        )
        cost = float(cost_values.sum()) if cost_values.notna().any() else None
        gain = float(gain_values.sum()) if gain_values.notna().any() else None
        if "cost_estimate_eur" in grouped.index:
            grouped["cost_estimate_eur"] = cost
        if "gain_loss_eur" in grouped.index:
            grouped["gain_loss_eur"] = gain
        if "return_pct" in grouped.index:
            grouped["return_pct"] = (
                gain / cost * 100.0
                if cost is not None and cost > 0 and gain is not None
                else None
            )
        grouped_rows.append(grouped)

    if not grouped_rows:
        return regular.reset_index(drop=True)
    rows = regular.to_dict("records") + [row.to_dict() for row in grouped_rows]
    return pd.DataFrame(rows, columns=frame.columns)


def latest_portfolio_snapshot(
    positions: pd.DataFrame,
) -> tuple[pd.DataFrame, PortfolioSnapshotSummary | None]:
    """Selecciona la fecha más reciente y calcula cifras sin mezclar fotografías."""

    if positions.empty:
        return positions.copy(), None

    required = {"snapshot_date", "platform", "asset_name", "asset_type", "value_eur"}
    missing = sorted(required.difference(positions.columns))
    if missing:
        raise ValueError(
            "La fotografía de cartera no contiene: " + ", ".join(missing)
        )

    frame = positions.copy()
    frame["_parsed_snapshot_date"] = pd.to_datetime(
        frame["snapshot_date"], errors="coerce"
    )
    frame = frame.dropna(subset=["_parsed_snapshot_date"])
    if frame.empty:
        raise ValueError("Las fotografías guardadas no contienen una fecha válida.")

    latest_date = frame["_parsed_snapshot_date"].max().normalize()
    latest = frame.loc[
        frame["_parsed_snapshot_date"].dt.normalize() == latest_date
    ].copy()
    latest["value_eur"] = pd.to_numeric(latest["value_eur"], errors="coerce").fillna(0.0)

    cost_values = pd.to_numeric(
        latest.get("cost_estimate_eur", pd.Series(index=latest.index, dtype=float)),
        errors="coerce",
    )
    gain_values = pd.to_numeric(
        latest.get("gain_loss_eur", pd.Series(index=latest.index, dtype=float)),
        errors="coerce",
    )
    asset_types = latest["asset_type"].fillna("").astype(str).str.casefold()
    investment_mask = asset_types != "efectivo"
    # Una suma parcial parece un resultado total y conduce a decisiones falsas.
    # El efectivo no necesita coste, pero todas las inversiones sí deben tener
    # coste y resultado antes de publicar un porcentaje agregado.
    required_costs = cost_values.loc[investment_mask]
    required_gains = gain_values.loc[investment_mask]
    complete_result = bool(
        investment_mask.any()
        and required_costs.notna().all()
        and required_gains.notna().all()
    )
    cost = float(cost_values.sum()) if complete_result else None
    gain = float(gain_values.sum()) if complete_result else None
    return_pct = (
        gain / cost * 100.0
        if cost is not None and cost > 0 and gain is not None
        else None
    )
    analyzable = latest.get(
        "analysis_ticker", pd.Series("", index=latest.index)
    ).fillna("").astype(str).str.strip()

    latest = latest.drop(columns=["_parsed_snapshot_date"])
    return latest, PortfolioSnapshotSummary(
        snapshot_date=latest_date.date().isoformat(),
        line_count=len(latest),
        investment_count=int((asset_types != "efectivo").sum()),
        platform_count=int(latest["platform"].fillna("").astype(str).nunique()),
        analyzable_count=int((analyzable != "").sum()),
        value_eur=float(latest["value_eur"].sum()),
        cost_estimate_eur=cost,
        gain_loss_eur=gain,
        return_pct=return_pct,
    )
