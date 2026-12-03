"""Diario persistente alojado en Supabase mediante su API REST."""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import date, datetime, timedelta, timezone
from typing import Any

import pandas as pd
import requests

from src.daily_digest_storage import (
    digest_identifier, digest_market_date, digest_terminal_state,
    normalized_digest_report,
)
from src.arena_universe_policy import (
    normalize_arena_universe_policy, prepare_arena_universe_policy_change,
    validate_arena_policy_owner,
)

from src.alerts import (
    ALERT_PREFERENCE_COLUMNS,
    ALERT_STATE_COLUMNS,
    AlertPreferences,
    AlertState,
    normalize_alert_preferences,
    preferences_from_mapping,
)
from src.journal import (
    ANALYSIS_SNAPSHOT_COLUMNS,
    FAVORITE_COLUMNS,
    MAX_FAVORITES,
    OPERATION_COLUMNS,
    PAPER_DAILY_RUN_COLUMNS,
    PAPER_DAILY_RUN_JSON_COLUMNS,
    PAPER_SIMULATION_COLUMNS,
    PAPER_SIMULATION_JSON_COLUMNS,
    PAPER_SIMULATION_STATUSES,
    PRIVATE_INVESTMENT_COLUMNS,
    PRIVATE_INVESTMENT_STATUSES,
    PORTFOLIO_ACCOUNT_COLUMNS,
    PORTFOLIO_SNAPSHOT_COLUMNS,
    RADAR_CHECKPOINT_MAX_REVISION,
    calculate_open_positions,
    historical_closure_operations,
    normalize_analysis_lookup_tickers,
    normalize_analysis_snapshot,
    normalize_analysis_sessions,
    normalize_favorite,
    normalize_operation,
    normalize_paper_daily_run,
    normalize_paper_simulation,
    normalize_private_investment,
    normalize_portfolio_account,
    normalize_portfolio_snapshot_position,
    radar_checkpoint_json,
    serialize_stable_json,
    validate_radar_checkpoint_owner,
    validate_radar_checkpoint_revision,
)


# Earlier consumers imported this exception directly. Preserve its identity
# on a targeted backend reload so existing except clauses keep working.
if "JournalStorageError" not in globals():
    class JournalStorageError(RuntimeError):
        """Error recuperable al leer o escribir el diario remoto."""

        def __init__(
            self,
            message: str,
            *,
            status_code: int | None = None,
            response_body: str = "",
        ) -> None:
            super().__init__(message)
            self.status_code = status_code
            self.response_body = response_body


LEGACY_OPERATION_COLUMNS = [
    column
    for column in OPERATION_COLUMNS
    if column
    not in {
        "account_name",
        "settlement_amount_eur",
        "settlement_amount_local",
        "source_event_id",
        "fee_eur",
        "fx_rate_to_eur",
    }
]
LEGACY_ALERT_STATE_COLUMNS = ALERT_STATE_COLUMNS[:9]
RECONCILIATION_COLUMNS = {
    "account_name",
    "settlement_amount_eur",
    "fee_eur",
    "fx_rate_to_eur",
    "settlement_amount_local",
    "source_event_id",
}
EXTENDED_ALERT_STATE_COLUMNS = set(ALERT_STATE_COLUMNS[9:])
LEGACY_ANALYSIS_SNAPSHOT_COLUMNS = [
    column for column in ANALYSIS_SNAPSHOT_COLUMNS if column != "confidence_pct"
]
PAPER_COMPARATOR_COVERAGE_COLUMNS = {"hold_coverage_pct", "benchmark_coverage_pct"}


def _paper_jsonb_payload(
    values: dict[str, object],
    json_columns: tuple[str, ...],
) -> dict[str, object]:
    """Convierte el JSON canónico de la API Python en JSONB para PostgREST."""

    payload = dict(values)
    for column in json_columns:
        payload[column] = json.loads(str(payload[column]))
    return payload


def _canonicalize_paper_json_columns(
    frame: pd.DataFrame,
    *,
    object_columns: set[str],
    array_columns: set[str],
) -> pd.DataFrame:
    """Mantiene el mismo contrato de cadenas JSON en SQLite y Supabase."""

    result = frame.copy()
    for column in object_columns:
        if column in result:
            result[column] = result[column].map(
                lambda value: serialize_stable_json(value, expected="object")
            )
    for column in array_columns:
        if column in result:
            result[column] = result[column].map(
                lambda value: serialize_stable_json(value, expected="array")
            )
    return result


class SupabaseTradingJournal:
    """Implementa el mismo contrato del diario SQLite sobre PostgREST."""

    backend_name = "Supabase (persistente)"

    def __init__(
        self,
        url: str,
        secret_key: str,
        owner: str,
        *,
        table: str = "operations",
        favorites_table: str = "favorites",
        analysis_table: str = "analysis_snapshots",
        private_investments_table: str = "private_investments",
        portfolio_accounts_table: str = "portfolio_accounts",
        portfolio_snapshots_table: str = "portfolio_snapshots",
        paper_simulations_table: str = "paper_simulations",
        paper_daily_runs_table: str = "paper_daily_runs",
        timeout: float = 20.0,
    ) -> None:
        normalized_url = url.strip().rstrip("/")
        if not normalized_url.startswith("https://"):
            raise JournalStorageError("La URL de Supabase debe comenzar por https://.")
        if not secret_key.strip():
            raise JournalStorageError("Falta la clave secreta de Supabase.")
        if not owner.strip():
            raise JournalStorageError("Falta el usuario propietario del diario.")
        if not table.replace("_", "").isalnum():
            raise JournalStorageError("El nombre de tabla de Supabase no es válido.")
        if not favorites_table.replace("_", "").isalnum():
            raise JournalStorageError("El nombre de tabla de favoritos no es válido.")
        if not analysis_table.replace("_", "").isalnum():
            raise JournalStorageError("El nombre de tabla de análisis no es válido.")
        if not private_investments_table.replace("_", "").isalnum():
            raise JournalStorageError("El nombre de tabla de inversión privada no es válido.")
        if not portfolio_accounts_table.replace("_", "").isalnum():
            raise JournalStorageError("El nombre de tabla de cuentas no es válido.")
        if not portfolio_snapshots_table.replace("_", "").isalnum():
            raise JournalStorageError("El nombre de tabla de fotografías no es válido.")
        if not paper_simulations_table.replace("_", "").isalnum():
            raise JournalStorageError("El nombre de tabla de simulaciones paper no es válido.")
        if not paper_daily_runs_table.replace("_", "").isalnum():
            raise JournalStorageError("El nombre de tabla del diario paper no es válido.")
        self.url = normalized_url
        self.secret_key = secret_key.strip()
        self._arena_policy_owner = owner
        self.owner = owner.strip()
        self.table = table
        self.favorites_table = favorites_table
        self.analysis_table = analysis_table
        self.private_investments_table = private_investments_table
        self.portfolio_accounts_table = portfolio_accounts_table
        self.portfolio_snapshots_table = portfolio_snapshots_table
        self.paper_simulations_table = paper_simulations_table
        self.paper_daily_runs_table = paper_daily_runs_table
        self.timeout = timeout

    @property
    def endpoint(self) -> str:
        return f"{self.url}/rest/v1/{self.table}"

    @property
    def favorites_endpoint(self) -> str:
        return f"{self.url}/rest/v1/{self.favorites_table}"

    @property
    def analysis_endpoint(self) -> str:
        return f"{self.url}/rest/v1/{self.analysis_table}"

    @property
    def private_investments_endpoint(self) -> str:
        return f"{self.url}/rest/v1/{self.private_investments_table}"

    @property
    def portfolio_accounts_endpoint(self) -> str:
        return f"{self.url}/rest/v1/{self.portfolio_accounts_table}"

    @property
    def portfolio_snapshots_endpoint(self) -> str:
        return f"{self.url}/rest/v1/{self.portfolio_snapshots_table}"

    @property
    def paper_simulations_endpoint(self) -> str:
        return f"{self.url}/rest/v1/{self.paper_simulations_table}"

    @property
    def paper_daily_runs_endpoint(self) -> str:
        return f"{self.url}/rest/v1/{self.paper_daily_runs_table}"

    @property
    def alert_preferences_endpoint(self) -> str:
        return f"{self.url}/rest/v1/email_alert_preferences"

    @property
    def alert_states_endpoint(self) -> str:
        return f"{self.url}/rest/v1/email_alert_states"

    @property
    def headers(self) -> dict[str, str]:
        headers = {
            "apikey": self.secret_key,
            "Content-Type": "application/json",
        }
        # Las claves legacy son JWT. Las nuevas sb_secret_* se envían sólo
        # mediante apikey, tal como recomienda Supabase.
        if not self.secret_key.startswith("sb_secret_"):
            headers["Authorization"] = f"Bearer {self.secret_key}"
        return headers

    def _request(
        self,
        method: str,
        *,
        endpoint: str | None = None,
        **kwargs: Any,
    ) -> requests.Response:
        headers = kwargs.pop("headers", self.headers)
        try:
            response = requests.request(
                method,
                endpoint or self.endpoint,
                headers=headers,
                timeout=self.timeout,
                **kwargs,
            )
            response.raise_for_status()
            return response
        except requests.RequestException as exc:
            error_response = getattr(exc, "response", None)
            status = getattr(error_response, "status_code", None)
            response_body = str(getattr(error_response, "text", "") or "")[:2_000]
            suffix = f" (HTTP {status})" if status else ""
            raise JournalStorageError(
                f"Supabase no pudo completar la operación{suffix}. "
                "Revisa la tabla y los secretos del despliegue.",
                status_code=status,
                response_body=response_body,
            ) from exc

    def _list_rows(
        self,
        *,
        endpoint: str | None = None,
        params: dict[str, str],
    ) -> list[dict[str, object]]:
        """Lee todas las páginas, incluso si el servidor impone un cupo menor.

        PostgREST limita las filas por respuesta. El recuento exacto permite
        distinguir una última página de una respuesta recortada por ese límite.
        Cada llamada conserva el filtro de propietario y el orden de la lista.
        """

        rows: list[dict[str, object]] = []
        page_size = 1_000
        while True:
            response = self._request(
                "GET",
                endpoint=endpoint,
                params={**params, "offset": str(len(rows)), "limit": str(page_size)},
                headers={**self.headers, "Prefer": "count=exact"},
            )
            page = response.json()
            if not isinstance(page, list) or any(not isinstance(row, dict) for row in page):
                raise JournalStorageError("Supabase devolvió una página de datos inválida.")
            content_range = str(getattr(response, "headers", {}).get("Content-Range", ""))
            total_text = content_range.rsplit("/", 1)[-1]
            total = int(total_text) if total_text.isdigit() else None
            rows.extend(page)
            if total is not None:
                if len(rows) >= total:
                    return rows
                if not page:
                    raise JournalStorageError("El historial de Supabase llegó incompleto.")
            elif len(page) < page_size:
                return rows

    @staticmethod
    def _is_missing_columns_error(
        error: JournalStorageError,
        columns: set[str],
    ) -> bool:
        if error.status_code not in {400, 404}:
            return False
        body = error.response_body.lower()
        return any(column.lower() in body for column in columns) and any(
            marker in body
            for marker in (
                "does not exist",
                "could not find",
                "schema cache",
                "pgrst",
            )
        )

    def healthcheck(self) -> None:
        self._request(
            "GET",
            params={
                "owner": f"eq.{self.owner}",
                "select": "id",
                "limit": "1",
            },
        )

    def create_paper_simulation(
        self,
        *,
        name: str,
        start_date: date | datetime | str,
        initial_nav_eur: float,
        initial_positions: object,
        assumptions: object | None = None,
        initial_cash_eur: float = 0.0,
        source_snapshot_date: date | datetime | str | None = None,
        status: str = "active",
        base_currency: str = "EUR",
        benchmark_ticker: str = "SPY",
        strategy_key: str = "strict_rotation_v1",
        engine_version: str = "paper-v1",
        recorded_by: str = "",
    ) -> int:
        """Crea una simulación paper aislada de las operaciones reales."""

        simulation = normalize_paper_simulation(
            name=name,
            start_date=start_date,
            initial_nav_eur=initial_nav_eur,
            initial_positions=initial_positions,
            assumptions=assumptions,
            initial_cash_eur=initial_cash_eur,
            source_snapshot_date=source_snapshot_date,
            status=status,
            base_currency=base_currency,
            benchmark_ticker=benchmark_ticker,
            strategy_key=strategy_key,
            engine_version=engine_version,
        )
        payload = _paper_jsonb_payload(
            {
                "owner": self.owner,
                **simulation,
                "recorded_by": recorded_by.strip().lower(),
            },
            PAPER_SIMULATION_JSON_COLUMNS,
        )
        response = self._request(
            "POST",
            endpoint=self.paper_simulations_endpoint,
            json=payload,
            headers={**self.headers, "Prefer": "return=representation"},
        )
        rows = response.json()
        if not isinstance(rows, list) or not rows or "id" not in rows[0]:
            raise JournalStorageError("Supabase guardó una simulación paper inesperada.")
        return int(rows[0]["id"])

    def list_paper_simulations(self, status: str | None = None) -> pd.DataFrame:
        """Lista simulaciones paper del propietario autenticado."""

        params: dict[str, str] = {
            "owner": f"eq.{self.owner}",
            "select": ",".join(PAPER_SIMULATION_COLUMNS),
            "order": "start_date.desc,id.desc",
        }
        if status is not None:
            normalized_status = str(status).strip().lower()
            if normalized_status not in PAPER_SIMULATION_STATUSES:
                raise ValueError("El estado de la simulación paper no es válido.")
            params["status"] = f"eq.{normalized_status}"
        rows = self._list_rows(
            endpoint=self.paper_simulations_endpoint,
            params=params,
        )
        if not isinstance(rows, list):
            raise JournalStorageError("Supabase devolvió simulaciones paper inválidas.")
        if not rows:
            return pd.DataFrame(columns=PAPER_SIMULATION_COLUMNS)
        frame = pd.DataFrame(rows)
        for column in PAPER_SIMULATION_COLUMNS:
            if column not in frame:
                frame[column] = None
        frame = _canonicalize_paper_json_columns(
            frame,
            object_columns={"assumptions_json"},
            array_columns={"initial_positions_json"},
        )
        return frame.loc[:, PAPER_SIMULATION_COLUMNS]

    def set_paper_simulation_status(self, simulation_id: int, status: str) -> None:
        """Cambia el estado de una temporada paper sin tocar su historial."""

        normalized_status = str(status or "").strip().lower()
        if normalized_status not in PAPER_SIMULATION_STATUSES:
            raise ValueError("El estado de la simulación paper no es válido.")
        response = self._request(
            "PATCH",
            endpoint=self.paper_simulations_endpoint,
            params={
                "owner": f"eq.{self.owner}",
                "id": f"eq.{int(simulation_id)}",
            },
            json={
                "status": normalized_status,
                "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            },
            headers={**self.headers, "Prefer": "return=representation"},
        )
        rows = response.json()
        if not isinstance(rows, list) or len(rows) != 1:
            raise ValueError("La simulación paper indicada no existe.")

    def upsert_paper_daily_run(
        self,
        *,
        simulation_id: int,
        market_date: date | datetime | str,
        signal_as_of: date | datetime | str | None,
        input_hash: str,
        positions_after: object,
        proposed_actions: object | None = None,
        executed_actions: object | None = None,
        warnings: object | None = None,
        rejected: object | None = None,
        cash_eur: float,
        net_nav_eur: float,
        hold_nav_eur: float,
        benchmark_nav_eur: float,
        realized_pnl_eur: float = 0.0,
        unrealized_pnl_eur: float = 0.0,
        cumulative_costs_eur: float = 0.0,
        tax_reserve_eur: float = 0.0,
        coverage_pct: float = 0.0,
        hold_coverage_pct: float | None = None,
        benchmark_coverage_pct: float | None = None,
        status: str = "complete",
        engine_version: str = "paper-v1",
    ) -> int:
        """Guarda una única ejecución por simulación y fecha de mercado."""

        run = normalize_paper_daily_run(
            simulation_id=simulation_id,
            market_date=market_date,
            signal_as_of=signal_as_of,
            input_hash=input_hash,
            positions_after=positions_after,
            proposed_actions=proposed_actions,
            executed_actions=executed_actions,
            warnings=warnings,
            rejected=rejected,
            cash_eur=cash_eur,
            net_nav_eur=net_nav_eur,
            hold_nav_eur=hold_nav_eur,
            benchmark_nav_eur=benchmark_nav_eur,
            realized_pnl_eur=realized_pnl_eur,
            unrealized_pnl_eur=unrealized_pnl_eur,
            cumulative_costs_eur=cumulative_costs_eur,
            tax_reserve_eur=tax_reserve_eur,
            coverage_pct=coverage_pct,
            hold_coverage_pct=hold_coverage_pct,
            benchmark_coverage_pct=benchmark_coverage_pct,
            status=status,
            engine_version=engine_version,
        )
        simulation_response = self._request(
            "GET",
            endpoint=self.paper_simulations_endpoint,
            params={
                "owner": f"eq.{self.owner}",
                "id": f"eq.{int(run['simulation_id'])}",
                "select": "id",
                "limit": "1",
            },
        )
        simulation_rows = simulation_response.json()
        if not isinstance(simulation_rows, list) or not simulation_rows:
            raise ValueError("La simulación paper indicada no existe.")
        # PostgreSQL asigna ``created_at`` al insertar. Al omitirlo del upsert,
        # PostgREST tampoco lo reemplaza cuando ya existe la fecha, de modo que
        # la reejecución sigue siendo idempotente sin una lectura previa.
        run.pop("created_at", None)
        payload = _paper_jsonb_payload(
            {"owner": self.owner, **run},
            PAPER_DAILY_RUN_JSON_COLUMNS,
        )
        try:
            response = self._request(
                "POST",
                endpoint=self.paper_daily_runs_endpoint,
                params={"on_conflict": "owner,simulation_id,market_date"},
                json=payload,
                headers={
                    **self.headers,
                    "Prefer": "resolution=merge-duplicates,return=representation",
                },
            )
        except JournalStorageError as exc:
            if not self._is_missing_columns_error(exc, PAPER_COMPARATOR_COVERAGE_COLUMNS):
                raise
            raise JournalStorageError(
                "Falta instalar supabase/migration_paper_comparator_coverage.sql. "
                "La ejecución no se ha guardado sin su cobertura comparativa.",
                status_code=exc.status_code,
                response_body=exc.response_body,
            ) from exc
        rows = response.json()
        if not isinstance(rows, list) or not rows or "id" not in rows[0]:
            raise JournalStorageError("Supabase guardó una ejecución paper inesperada.")
        return int(rows[0]["id"])

    def list_paper_daily_runs(
        self,
        simulation_id: int | None = None,
    ) -> pd.DataFrame:
        """Devuelve el diario paper privado, nunca el diario de operaciones."""

        params: dict[str, str] = {
            "owner": f"eq.{self.owner}",
            "select": ",".join(PAPER_DAILY_RUN_COLUMNS),
            "order": "market_date.desc,id.desc",
        }
        if simulation_id is not None:
            normalized_id = int(simulation_id)
            if normalized_id <= 0:
                raise ValueError("La simulación paper indicada no es válida.")
            params["simulation_id"] = f"eq.{normalized_id}"
        try:
            rows = self._list_rows(
                endpoint=self.paper_daily_runs_endpoint,
                params=params,
            )
        except JournalStorageError as exc:
            if not self._is_missing_columns_error(exc, PAPER_COMPARATOR_COVERAGE_COLUMNS):
                raise
            rows = self._list_rows(
                endpoint=self.paper_daily_runs_endpoint,
                params={
                    **params,
                    "select": ",".join(
                        column for column in PAPER_DAILY_RUN_COLUMNS
                        if column not in PAPER_COMPARATOR_COVERAGE_COLUMNS
                    ),
                },
            )
        if not isinstance(rows, list):
            raise JournalStorageError("Supabase devolvió un diario paper inválido.")
        if not rows:
            return pd.DataFrame(columns=PAPER_DAILY_RUN_COLUMNS)
        frame = pd.DataFrame(rows)
        for column in PAPER_DAILY_RUN_COLUMNS:
            if column not in frame:
                frame[column] = None
        frame = _canonicalize_paper_json_columns(
            frame,
            object_columns=set(),
            array_columns=set(PAPER_DAILY_RUN_JSON_COLUMNS),
        )
        return frame.loc[:, PAPER_DAILY_RUN_COLUMNS]

    def add_operation(
        self,
        ticker: str,
        side: str,
        quantity: float,
        price: float,
        fees: float,
        executed_at: date | datetime | str,
        notes: str = "",
        currency: str = "EUR",
        recorded_by: str = "",
        account_name: str = "",
        settlement_amount_eur: float | None = None,
        fee_eur: float | None = None,
        fx_rate_to_eur: float | None = None,
        settlement_amount_local: float | None = None,
        source_event_id: str | None = None,
    ) -> int:
        operation = normalize_operation(
            ticker,
            side,
            quantity,
            price,
            fees,
            executed_at,
            notes,
            currency,
            account_name,
            settlement_amount_eur,
            fee_eur,
            fx_rate_to_eur,
            settlement_amount_local,
            source_event_id,
        )
        if side == "Venta":
            positions = self.open_positions()
            available = positions.loc[
                (positions["ticker"] == operation["ticker"])
                & (positions["currency"] == operation["currency"])
                & (positions["account_name"] == operation["account_name"]),
                "quantity",
            ]
            if available.empty or float(available.iloc[0]) + 1e-9 < quantity:
                raise ValueError("La venta supera la cantidad registrada en cartera.")
        payload = {
            "owner": self.owner,
            **operation,
            "recorded_by": recorded_by.strip().lower(),
        }
        for optional in ("settlement_amount_local", "source_event_id"):
            if payload[optional] is None:
                payload.pop(optional)
        try:
            response = self._request(
                "POST",
                json=payload,
                headers={
                    **self.headers,
                    "Prefer": "return=representation",
                },
            )
        except JournalStorageError as exc:
            if not self._is_missing_columns_error(exc, RECONCILIATION_COLUMNS):
                raise
            raise JournalStorageError(
                "La base de datos todavía no admite cuenta de bróker ni "
                "liquidación exacta en euros. Ejecuta primero "
                "supabase/migration_operation_reconciliation.sql; no se ha "
                "guardado la operación.",
                status_code=exc.status_code,
                response_body=exc.response_body,
            ) from exc
        rows = response.json()
        if not isinstance(rows, list) or not rows or "id" not in rows[0]:
            raise JournalStorageError("Supabase guardó una respuesta inesperada.")
        return int(rows[0]["id"])

    def add_historical_closure(
        self,
        *,
        ticker: str,
        account_name: str,
        quantity: float,
        cost_basis_eur: float,
        net_proceeds_eur: float,
        sold_at: date | datetime | str,
        sale_fee_eur: float = 0.0,
        quality: str = "Documentado",
        notes: str = "",
        recorded_by: str = "",
    ) -> tuple[int, int]:
        """Inserta el par contable de un cierre antiguo de forma atómica."""

        closure_id, purchase, sale = historical_closure_operations(
            ticker=ticker,
            account_name=account_name,
            quantity=quantity,
            cost_basis_eur=cost_basis_eur,
            net_proceeds_eur=net_proceeds_eur,
            sold_at=sold_at,
            sale_fee_eur=sale_fee_eur,
            quality=quality,
            notes=notes,
        )
        existing = self._request(
            "GET",
            params={
                "owner": f"eq.{self.owner}",
                "notes": f"like.*:{closure_id}]*",
                "select": "id",
                "limit": "1",
            },
        ).json()
        if isinstance(existing, list) and existing:
            raise ValueError("Este cierre histórico ya está registrado.")
        actor = recorded_by.strip().lower()
        payload = [
            {"owner": self.owner, **operation, "recorded_by": actor}
            for operation in (purchase, sale)
        ]
        try:
            response = self._request(
                "POST",
                json=payload,
                headers={**self.headers, "Prefer": "return=representation"},
            )
        except JournalStorageError as exc:
            if not self._is_missing_columns_error(exc, RECONCILIATION_COLUMNS):
                raise
            raise JournalStorageError(
                "La base de datos todavía no admite el cuadre de cierres en euros. "
                "Ejecuta primero supabase/migration_operation_reconciliation.sql; "
                "no se ha guardado ninguna parte del cierre.",
                status_code=exc.status_code,
                response_body=exc.response_body,
            ) from exc
        rows = response.json()
        if not isinstance(rows, list) or len(rows) != 2:
            raise JournalStorageError("Supabase guardó un cierre histórico inesperado.")
        identifiers = [int(row["id"]) for row in rows if "id" in row]
        if len(identifiers) != 2:
            raise JournalStorageError("Supabase no devolvió los dos movimientos del cierre.")
        return identifiers[0], identifiers[1]

    def list_operations(self) -> pd.DataFrame:
        params = {
            "owner": f"eq.{self.owner}",
            "select": ",".join(OPERATION_COLUMNS),
            "order": "executed_at.desc,id.desc",
        }
        try:
            rows = self._list_rows(params=params)
        except JournalStorageError as exc:
            if self._is_missing_columns_error(exc, {"settlement_amount_local", "source_event_id"}):
                previous_columns = [column for column in OPERATION_COLUMNS if column not in {"settlement_amount_local", "source_event_id"}]
                try:
                    rows = self._list_rows(params={**params, "select": ",".join(previous_columns)})
                except JournalStorageError as older:
                    if not self._is_missing_columns_error(older, RECONCILIATION_COLUMNS):
                        raise
                    rows = self._list_rows(params={**params, "select": ",".join(LEGACY_OPERATION_COLUMNS)})
            elif not self._is_missing_columns_error(exc, RECONCILIATION_COLUMNS):
                raise
            else:
                rows = self._list_rows(params={**params, "select": ",".join(LEGACY_OPERATION_COLUMNS)})
        if not isinstance(rows, list):
            raise JournalStorageError("Supabase devolvió un histórico inválido.")
        if not rows:
            return pd.DataFrame(columns=OPERATION_COLUMNS)
        frame = pd.DataFrame(rows)
        for column in OPERATION_COLUMNS:
            if column not in frame.columns:
                frame[column] = None
        return frame.loc[:, OPERATION_COLUMNS]

    def import_reconciled_portfolio(self, bundle: dict[str, object], *, recorded_by: str = "") -> dict[str, object]:
        from src.reconciled_workbook_store import normalize_reconciled_bundle

        data = normalize_reconciled_bundle(bundle)
        if (self.table, self.portfolio_snapshots_table, self.portfolio_accounts_table, self.private_investments_table) != ("operations", "portfolio_snapshots", "portfolio_accounts", "private_investments"):
            raise JournalStorageError("La importación atómica requiere las tablas contables estándar.")
        try:
            response = self._request("POST", endpoint=f"{self.url}/rest/v1/rpc/import_reconciled_portfolio", json={"p_owner": self.owner, "p_bundle": data, "p_recorded_by": recorded_by.strip().lower()})
        except JournalStorageError as exc:
            if exc.status_code == 404 or self._is_missing_columns_error(exc, {"import_reconciled_portfolio", "portfolio_import_batches", "source_event_id", "settlement_amount_local"}):
                raise JournalStorageError("Falta la migración de importación reconciliada. No se ha importado ninguna fila ni sustituido la fotografía anterior.", status_code=exc.status_code, response_body=exc.response_body) from exc
            raise
        summary = response.json()
        if not isinstance(summary, dict) or summary.get("source_sha256") != data["source_sha256"]:
            raise JournalStorageError("Supabase devolvió un resumen de importación inesperado.")
        return summary

    def list_portfolio_imports(self, *, include_backup: bool = False) -> pd.DataFrame:
        from src.reconciled_workbook_store import IMPORT_BATCH_COLUMNS

        columns = [column for column in IMPORT_BATCH_COLUMNS if include_backup or column != "backup"]
        rows = self._list_rows(endpoint=f"{self.url}/rest/v1/portfolio_import_batches", params={"owner": f"eq.{self.owner}", "select": ",".join(columns), "order": "created_at.desc,id.desc"})
        frame = pd.DataFrame(rows, columns=columns)
        return _canonicalize_paper_json_columns(frame, object_columns={column for column in ("metadata", "backup", "summary") if column in columns}, array_columns=set())

    def delete_operation(self, operation_id: int) -> None:
        self._request(
            "DELETE",
            params={
                "id": f"eq.{int(operation_id)}",
                "owner": f"eq.{self.owner}",
            },
        )

    def add_private_investment(
        self,
        *,
        platform: str,
        project_name: str,
        invested_amount: float,
        current_value: float,
        expected_return_pct: float,
        start_date: date | datetime | str,
        maturity_date: date | datetime | str | None = None,
        status: str = "Activa",
        notes: str = "",
        recorded_by: str = "",
    ) -> int:
        investment = normalize_private_investment(
            platform=platform,
            project_name=project_name,
            invested_amount=invested_amount,
            current_value=current_value,
            expected_return_pct=expected_return_pct,
            start_date=start_date,
            maturity_date=maturity_date,
            status=status,
            notes=notes,
        )
        response = self._request(
            "POST",
            endpoint=self.private_investments_endpoint,
            json={
                "owner": self.owner,
                **investment,
                "recorded_by": recorded_by.strip().lower(),
            },
            headers={**self.headers, "Prefer": "return=representation"},
        )
        rows = response.json()
        if not isinstance(rows, list) or not rows or "id" not in rows[0]:
            raise JournalStorageError(
                "Supabase guardó una inversión privada con respuesta inesperada."
            )
        return int(rows[0]["id"])

    def list_private_investments(self) -> pd.DataFrame:
        rows = self._list_rows(
            endpoint=self.private_investments_endpoint,
            params={
                "owner": f"eq.{self.owner}",
                "select": ",".join(PRIVATE_INVESTMENT_COLUMNS),
                "order": "start_date.desc,id.desc",
            },
        )
        if not isinstance(rows, list):
            raise JournalStorageError("Supabase devolvió inversiones privadas inválidas.")
        if not rows:
            return pd.DataFrame(columns=PRIVATE_INVESTMENT_COLUMNS)
        frame = pd.DataFrame(rows)
        for column in PRIVATE_INVESTMENT_COLUMNS:
            if column not in frame.columns:
                frame[column] = None
        return frame.loc[:, PRIVATE_INVESTMENT_COLUMNS]

    def update_private_investment(
        self,
        investment_id: int,
        *,
        current_value: float,
        status: str,
        notes: str,
    ) -> None:
        if current_value < 0:
            raise ValueError("El valor actual no puede ser negativo.")
        if status not in PRIVATE_INVESTMENT_STATUSES:
            raise ValueError("El estado de la inversión no es válido.")
        self._request(
            "PATCH",
            endpoint=self.private_investments_endpoint,
            params={"id": f"eq.{int(investment_id)}", "owner": f"eq.{self.owner}"},
            json={
                "current_value": float(current_value),
                "status": status,
                "notes": notes.strip()[:1_000],
            },
        )

    def delete_private_investment(self, investment_id: int) -> None:
        self._request(
            "DELETE",
            endpoint=self.private_investments_endpoint,
            params={"id": f"eq.{int(investment_id)}", "owner": f"eq.{self.owner}"},
        )

    def upsert_portfolio_account(
        self,
        *,
        account_name: str,
        account_type: str,
        investments_value: float = 0.0,
        cash_balance: float = 0.0,
        currency: str = "EUR",
        status: str = "Pendiente de actualizar",
        notes: str = "",
    ) -> int:
        account = normalize_portfolio_account(
            account_name=account_name,
            account_type=account_type,
            investments_value=investments_value,
            cash_balance=cash_balance,
            currency=currency,
            status=status,
            notes=notes,
        )
        response = self._request(
            "POST",
            endpoint=self.portfolio_accounts_endpoint,
            params={"on_conflict": "owner,account_name"},
            json={"owner": self.owner, **account},
            headers={
                **self.headers,
                "Prefer": "resolution=merge-duplicates,return=representation",
            },
        )
        rows = response.json()
        if not isinstance(rows, list) or not rows or "id" not in rows[0]:
            raise JournalStorageError("Supabase guardó una cuenta con respuesta inesperada.")
        return int(rows[0]["id"])

    def list_portfolio_accounts(self) -> pd.DataFrame:
        rows = self._list_rows(
            endpoint=self.portfolio_accounts_endpoint,
            params={
                "owner": f"eq.{self.owner}",
                "select": ",".join(PORTFOLIO_ACCOUNT_COLUMNS),
                "order": "account_name.asc",
            },
        )
        if not isinstance(rows, list):
            raise JournalStorageError("Supabase devolvió una lista de cuentas inválida.")
        if not rows:
            return pd.DataFrame(columns=PORTFOLIO_ACCOUNT_COLUMNS)
        frame = pd.DataFrame(rows)
        for column in PORTFOLIO_ACCOUNT_COLUMNS:
            if column not in frame.columns:
                frame[column] = None
        order = {
            "MyInvestor": 1,
            "Trade Republic": 2,
            "Revolut": 3,
            "Segofactoring": 4,
            "Civislend": 5,
        }
        frame["_order"] = frame["account_name"].map(order).fillna(6)
        return (
            frame.sort_values(["_order", "account_name"])
            .drop(columns="_order")
            .loc[:, PORTFOLIO_ACCOUNT_COLUMNS]
            .reset_index(drop=True)
        )

    def upsert_portfolio_snapshot_positions(
        self,
        positions: pd.DataFrame,
        *,
        recorded_by: str = "",
    ) -> int:
        payload: list[dict[str, object]] = []
        for row in positions.to_dict("records"):
            normalized = normalize_portfolio_snapshot_position(
                **{
                    column: row[column]
                    for column in PORTFOLIO_SNAPSHOT_COLUMNS
                    if column in row
                    and column
                    not in {"id", "recorded_by", "created_at", "updated_at"}
                }
            )
            payload.append(
                {
                    "owner": self.owner,
                    **normalized,
                    "recorded_by": recorded_by.strip().lower(),
                }
            )
        if not payload:
            return 0
        self._request(
            "POST",
            endpoint=self.portfolio_snapshots_endpoint,
            params={"on_conflict": "owner,snapshot_date,platform,asset_name"},
            json=payload,
            headers={
                **self.headers,
                "Prefer": "resolution=merge-duplicates,return=minimal",
            },
        )
        return len(payload)

    def replace_portfolio_snapshot_positions(
        self,
        positions: pd.DataFrame,
        *,
        snapshot_date: date | datetime | str,
        recorded_by: str = "",
    ) -> int:
        """Sustituye una foto remota para que también desaparezcan las ventas."""

        target_timestamp = pd.Timestamp(snapshot_date)
        if pd.isna(target_timestamp):
            raise ValueError("La fecha de la fotografía no es válida.")
        target = target_timestamp.date().isoformat()
        replacement = positions.copy()
        if replacement.empty:
            raise ValueError("La fotografía de cartera no puede quedar vacía.")
        replacement["snapshot_date"] = target
        payload = [
            normalize_portfolio_snapshot_position(
                **{
                    column: row[column]
                    for column in PORTFOLIO_SNAPSHOT_COLUMNS
                    if column in row
                    and column not in {"id", "recorded_by", "created_at", "updated_at"}
                }
            )
            for row in replacement.to_dict("records")
        ]
        identities = {(row["platform"], row["asset_name"]) for row in payload}
        if len(identities) != len(payload):
            raise ValueError("La fotografía contiene posiciones duplicadas.")
        try:
            json.dumps(payload, allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise ValueError("La fotografía contiene valores no finitos o inválidos.") from exc
        if self.portfolio_snapshots_table != "portfolio_snapshots":
            raise JournalStorageError("La sustitución atómica requiere la tabla portfolio_snapshots.")
        try:
            response = self._request(
                "POST",
                endpoint=f"{self.url}/rest/v1/rpc/replace_portfolio_snapshot",
                json={
                    "p_owner": self.owner,
                    "p_snapshot_date": target,
                    "p_positions": payload,
                    "p_recorded_by": recorded_by.strip().lower(),
                },
            )
        except JournalStorageError as exc:
            if exc.status_code == 404 or self._is_missing_columns_error(
                exc, {"replace_portfolio_snapshot"}
            ):
                raise JournalStorageError(
                    "Falta instalar supabase/migration_atomic_portfolio_snapshot.sql. "
                    "La fotografía anterior se conserva; no se ha borrado ninguna posición.",
                    status_code=exc.status_code,
                    response_body=exc.response_body,
                ) from exc
            raise
        count = response.json()
        if not isinstance(count, int) or isinstance(count, bool) or count != len(payload):
            raise JournalStorageError("Supabase devolvió un recuento inesperado de la fotografía.")
        return count

    def list_portfolio_snapshot_positions(self) -> pd.DataFrame:
        rows = self._list_rows(
            endpoint=self.portfolio_snapshots_endpoint,
            params={
                "owner": f"eq.{self.owner}",
                "select": ",".join(PORTFOLIO_SNAPSHOT_COLUMNS),
                "order": "snapshot_date.desc,platform.asc,value_eur.desc,asset_name.asc,id.asc",
            },
        )
        if not isinstance(rows, list):
            raise JournalStorageError("Supabase devolvió fotografías de cartera inválidas.")
        if not rows:
            return pd.DataFrame(columns=PORTFOLIO_SNAPSHOT_COLUMNS)
        frame = pd.DataFrame(rows)
        for column in PORTFOLIO_SNAPSHOT_COLUMNS:
            if column not in frame.columns:
                frame[column] = None
        return frame.loc[:, PORTFOLIO_SNAPSHOT_COLUMNS]

    def add_favorite(
        self,
        ticker: str,
        name: str = "",
        exchange: str = "",
        tags: object = "",
        recorded_by: str = "",
    ) -> int:
        favorite = normalize_favorite(ticker, name, exchange, tags)
        current = self.list_favorites()
        match = current.loc[current["ticker"] == favorite["ticker"]]
        if not match.empty:
            if favorite["tags"]:
                self.update_favorite_tags(favorite["ticker"], favorite["tags"])
            return int(match.iloc[0]["id"])
        if len(current) >= MAX_FAVORITES:
            raise ValueError(f"Cada lista admite hasta {MAX_FAVORITES} favoritos.")
        response = self._request(
            "POST",
            endpoint=self.favorites_endpoint,
            params={"on_conflict": "owner,ticker"},
            json={
                "owner": self.owner,
                **favorite,
                "recorded_by": recorded_by.strip().lower(),
            },
            headers={
                **self.headers,
                "Prefer": "resolution=merge-duplicates,return=representation",
            },
        )
        rows = response.json()
        if not isinstance(rows, list) or not rows or "id" not in rows[0]:
            raise JournalStorageError("Supabase guardó un favorito con respuesta inesperada.")
        return int(rows[0]["id"])

    def list_favorites(self) -> pd.DataFrame:
        rows = self._list_rows(
            endpoint=self.favorites_endpoint,
            params={
                "owner": f"eq.{self.owner}",
                "select": ",".join(FAVORITE_COLUMNS),
                "order": "name.asc,ticker.asc",
            },
        )
        if not isinstance(rows, list):
            raise JournalStorageError("Supabase devolvió una lista de favoritos inválida.")
        if not rows:
            return pd.DataFrame(columns=FAVORITE_COLUMNS)
        frame = pd.DataFrame(rows)
        for column in FAVORITE_COLUMNS:
            if column not in frame.columns:
                frame[column] = None
        return frame.loc[:, FAVORITE_COLUMNS]

    def update_favorite_tags(self, ticker: str, tags: object) -> None:
        favorite = normalize_favorite(ticker, tags=tags)
        self._request(
            "PATCH",
            endpoint=self.favorites_endpoint,
            params={
                "ticker": f"eq.{favorite['ticker']}",
                "owner": f"eq.{self.owner}",
            },
            json={"tags": favorite["tags"]},
        )

    def delete_favorite(self, ticker: str) -> None:
        self._request(
            "DELETE",
            endpoint=self.favorites_endpoint,
            params={
                "ticker": f"eq.{ticker.strip().upper()}",
                "owner": f"eq.{self.owner}",
            },
        )

    def add_analysis_snapshot(self, **values: object) -> int:
        snapshot = normalize_analysis_snapshot(**values)  # type: ignore[arg-type]
        try:
            response = self._request(
                "POST",
                endpoint=self.analysis_endpoint,
                json={"owner": self.owner, **snapshot},
                headers={
                    **self.headers,
                    "Prefer": "return=representation",
                },
            )
        except JournalStorageError as exc:
            if not self._is_missing_columns_error(exc, {"confidence_pct"}):
                raise
            legacy_snapshot = dict(snapshot)
            legacy_snapshot.pop("confidence_pct", None)
            response = self._request(
                "POST",
                endpoint=self.analysis_endpoint,
                json={"owner": self.owner, **legacy_snapshot},
                headers={
                    **self.headers,
                    "Prefer": "return=representation",
                },
            )
        rows = response.json()
        if not isinstance(rows, list) or not rows or "id" not in rows[0]:
            raise JournalStorageError(
                "Supabase guardó un análisis con una respuesta inesperada."
            )
        return int(rows[0]["id"])

    def list_analysis_snapshots(self, ticker: str | None = None) -> pd.DataFrame:
        params = {
            "owner": f"eq.{self.owner}",
            "select": ",".join(ANALYSIS_SNAPSHOT_COLUMNS),
            "order": "analyzed_at.desc,id.desc",
        }
        if ticker:
            params["ticker"] = f"eq.{ticker.strip().upper()}"
        try:
            rows = self._list_rows(
                endpoint=self.analysis_endpoint,
                params=params,
            )
        except JournalStorageError as exc:
            if not self._is_missing_columns_error(exc, {"confidence_pct"}):
                raise
            params["select"] = ",".join(LEGACY_ANALYSIS_SNAPSHOT_COLUMNS)
            rows = self._list_rows(
                endpoint=self.analysis_endpoint,
                params=params,
            )
        if not isinstance(rows, list):
            raise JournalStorageError("Supabase devolvió un historial de análisis inválido.")
        if not rows:
            return pd.DataFrame(columns=ANALYSIS_SNAPSHOT_COLUMNS)
        frame = pd.DataFrame(rows)
        for column in ANALYSIS_SNAPSHOT_COLUMNS:
            if column not in frame.columns:
                frame[column] = None
        return frame.loc[:, ANALYSIS_SNAPSHOT_COLUMNS]

    def list_analysis_snapshots_for_sessions(
        self, sessions: Sequence[str], *, tickers: Sequence[str] | None = None,
    ) -> pd.DataFrame:
        """One bounded owner-filtered query; no pagination of the full history."""
        days = normalize_analysis_sessions(sessions)
        wanted = normalize_analysis_lookup_tickers(tickers)
        frame = pd.DataFrame(columns=ANALYSIS_SNAPSHOT_COLUMNS)
        truncated = False
        if days and wanted != ():
            try:
                ranges = [
                    f"and(analyzed_at.gte.{day}T00:00:00Z,"
                    f"analyzed_at.lt.{(date.fromisoformat(day) + timedelta(days=1)).isoformat()}T00:00:00Z)"
                    for day in days
                ]
            except OverflowError as exc:
                raise ValueError("La fecha de sesión queda fuera del rango permitido.") from exc
            params = {
                "owner": f"eq.{self.owner}",
                "select": "owner," + ",".join(ANALYSIS_SNAPSHOT_COLUMNS),
                "or": "(" + ",".join(ranges) + ")",
                "order": "analyzed_at.desc,id.desc", "limit": "1000",
            }
            request_options = {}
            if wanted is not None:
                params["ticker"] = "in.(" + ",".join(f'"{ticker}"' for ticker in wanted) + ")"
                request_options["headers"] = {**self.headers, "Prefer": "count=exact"}
            try:
                response = self._request(
                    "GET", endpoint=self.analysis_endpoint, params=params, **request_options,
                )
            except JournalStorageError as exc:
                if not self._is_missing_columns_error(exc, {"confidence_pct"}):
                    raise
                params["select"] = "owner," + ",".join(LEGACY_ANALYSIS_SNAPSHOT_COLUMNS)
                response = self._request(
                    "GET", endpoint=self.analysis_endpoint, params=params, **request_options,
                )
            rows = response.json()
            if (not isinstance(rows, list) or len(rows) > 1000
                    or any(not isinstance(row, dict) or row.get("owner") != self.owner
                           for row in rows)):
                raise JournalStorageError("El contexto de análisis guardado no tiene un propietario o formato válido.")
            if wanted is not None:
                if any(not isinstance(row.get("ticker"), str) or row["ticker"] not in wanted for row in rows):
                    raise JournalStorageError("El contexto guardado contiene símbolos no solicitados.")
                total = str(getattr(response, "headers", {}).get("Content-Range", "")).rsplit("/", 1)[-1]
                truncated = total.isdigit() and int(total) > len(rows)
            if rows:
                frame = pd.DataFrame(rows)
                if ("analyzed_at" not in frame
                        or any(not isinstance(value, str) for value in frame["analyzed_at"])):
                    raise JournalStorageError("El contexto de análisis guardado no tiene fechas válidas.")
                dates = pd.to_datetime(frame["analyzed_at"], format="ISO8601", utc=True,
                                       errors="coerce").dt.strftime("%Y-%m-%d")
                if not dates.isin(days).all():
                    raise JournalStorageError("El contexto guardado contiene sesiones no solicitadas.")
                for column in ANALYSIS_SNAPSHOT_COLUMNS:
                    if column not in frame:
                        frame[column] = None
                frame = frame.loc[:, ANALYSIS_SNAPSHOT_COLUMNS]
        frame.attrs.update(requested_sessions=list(days), bounded_limit=1000,
                           possibly_truncated=truncated or len(frame) >= 1000)
        return frame

    def delete_analysis_snapshot(self, snapshot_id: int) -> None:
        self._request(
            "DELETE",
            endpoint=self.analysis_endpoint,
            params={
                "id": f"eq.{int(snapshot_id)}",
                "owner": f"eq.{self.owner}",
            },
        )

    def get_radar_review_checkpoint(self) -> dict[str, object] | None:
        """Read only this owner's current revision, with no process cache."""
        owner = validate_radar_checkpoint_owner(self.owner)
        response = self._request(
            "GET", endpoint=f"{self.url}/rest/v1/radar_review_checkpoints",
            params={"owner": f"eq.{owner}", "select": "owner,revision,checkpoint", "limit": "2"},
        )
        try:
            rows = response.json()
            if type(rows) is not list or len(rows) > 1:
                raise ValueError("Invalid checkpoint response")
            if not rows:
                return None
            row = rows[0]
            if type(row) is not dict or row.get("owner") != owner:
                raise ValueError("Checkpoint owner did not match")
            revision = validate_radar_checkpoint_revision(row.get("revision"))
            payload = json.loads(radar_checkpoint_json(row.get("checkpoint")))
        except (TypeError, ValueError) as exc:
            raise JournalStorageError("No se pudo verificar el punto de guardado de Radar.") from exc
        return {**payload, "revision": revision}

    def _arena_policy_scope(self) -> str:
        owner = validate_arena_policy_owner(getattr(self, "_arena_policy_owner", self.owner))
        if owner != self.owner:
            raise ValueError("El propietario de la política de Arena ha cambiado.")
        return owner

    def get_arena_universe_policy(self) -> dict[str, object]:
        """Read a single backend-private owner; storage errors never mean strict."""
        owner = self._arena_policy_scope()
        response = self._request("GET", endpoint=f"{self.url}/rest/v1/arena_universe_policies",
            params={"owner": f"eq.{owner}",
                "select": "owner,mode,approved_at,version,policy_id", "limit": "2"})
        try:
            rows = response.json()
            if type(rows) is not list or len(rows) > 1:
                raise ValueError("Ambiguous policy response")
            return normalize_arena_universe_policy(rows[0] if rows else None, owner=owner)
        except (ValueError, TypeError, OverflowError) as exc:
            raise JournalStorageError("No se pudo verificar la política privada del universo de Arena.") from exc

    def set_arena_universe_policy(
        self, mode: str, *, owner_consent: bool = False, approved_at: object | None = None,
    ) -> dict[str, object]:
        """Persist only the explicitly approved owner policy, then verify it."""
        owner = self._arena_policy_scope()
        candidate = prepare_arena_universe_policy_change(owner, mode,
            owner_consent=owner_consent, approved_at=approved_at)
        previous = self.get_arena_universe_policy()
        if previous["mode"] == mode and previous["approved_at"] is not None:
            return previous
        self._request("POST", endpoint=f"{self.url}/rest/v1/arena_universe_policies",
            params={"on_conflict": "owner"},
            headers={**self.headers, "Prefer": "resolution=merge-duplicates,return=representation"},
            json=candidate)
        saved = self.get_arena_universe_policy()
        if saved != candidate:
            raise JournalStorageError("No se pudo confirmar la política exacta del universo de Arena.")
        return saved

    def save_radar_review_checkpoint(
        self, checkpoint: dict[str, object], *, expected_revision: int | None,
    ) -> bool:
        owner = validate_radar_checkpoint_owner(self.owner)
        if expected_revision is not None:
            validate_radar_checkpoint_revision(expected_revision)
            if expected_revision == RADAR_CHECKPOINT_MAX_REVISION:
                raise ValueError("Se ha agotado la revisión del punto de guardado de Radar.")
        payload = json.loads(radar_checkpoint_json(checkpoint))
        response = self._request(
            "POST", endpoint=f"{self.url}/rest/v1/rpc/save_radar_review_checkpoint",
            json={"p_owner": owner, "p_expected_revision": expected_revision, "p_checkpoint": payload},
        )
        try:
            accepted = response.json()
        except (TypeError, ValueError) as exc:
            raise JournalStorageError("No se pudo confirmar el guardado de la revisión de Radar.") from exc
        if type(accepted) is not bool:
            raise JournalStorageError("No se pudo confirmar el guardado de la revisión de Radar.")
        return accepted

    def save_daily_score_report(self, report: dict[str, object]) -> str:
        identifier, market_date, payload = normalized_digest_report(report)
        self._request(
            "POST", endpoint=f"{self.url}/rest/v1/daily_score_reports",
            params={"on_conflict": "owner,report_id"},
            headers={**self.headers, "Prefer": "resolution=ignore-duplicates,return=representation"},
            json={"owner": self.owner, "report_id": identifier,
                  "market_date": market_date, "report_json": json.loads(payload)},
        )
        stored = self.get_daily_score_report(identifier)
        if stored is None or normalized_digest_report(stored)[2] != payload:
            raise JournalStorageError("No se pudo conservar la versión exacta del informe diario.")
        return identifier

    def get_daily_score_report(self, report_id: str) -> dict[str, object] | None:
        identifier = digest_identifier(report_id)
        rows = self._request(
            "GET", endpoint=f"{self.url}/rest/v1/daily_score_reports",
            params={"owner": f"eq.{self.owner}", "report_id": f"eq.{identifier}",
                    "select": "report_json", "limit": "1"},
        ).json()
        if not isinstance(rows, list) or len(rows) > 1:
            raise JournalStorageError("El informe guardado no tiene un formato válido.")
        if not rows:
            return None
        report = rows[0].get("report_json")
        if isinstance(report, str):
            report = json.loads(report)
        normalized_digest_report(report)
        if report.get("report_id") != identifier:
            raise JournalStorageError("La versión del informe guardado no coincide.")
        return report

    def get_latest_daily_score_report(self, *, for_arena=False) -> dict[str, object] | None:
        """Fetch only this owner's latest immutable report, never raw analysis."""
        rows = self._request(
            "GET", endpoint=f"{self.url}/rest/v1/daily_score_reports",
            params={"owner": f"eq.{self.owner}",
                    "select": "owner,report_id,market_date,report_json",
                    "order": "market_date.desc,created_at.desc,report_id.desc", "limit": "1",
                    **({"or": "(report_json->>review_mode.is.null,report_json->>review_mode.neq.stock_close_digest)"}
                       if for_arena else {})},
        ).json()
        if not isinstance(rows, list) or len(rows) > 1:
            raise JournalStorageError("El informe guardado no tiene un formato válido.")
        if not rows:
            return None
        row = rows[0]
        if not isinstance(row, dict) or row.get("owner") != self.owner:
            raise JournalStorageError("No se pudo verificar el propietario del informe.")
        try:
            report = row.get("report_json")
            if isinstance(report, str):
                report = json.loads(report)
            identifier, market_date, _ = normalized_digest_report(report)
        except (TypeError, ValueError) as exc:
            raise JournalStorageError("El informe guardado no tiene un formato válido.") from exc
        if row.get("report_id") != identifier or row.get("market_date") != market_date:
            raise JournalStorageError("La versión del informe guardado no coincide.")
        return report

    def claim_daily_digest(self, delivery_key: str, market_date: str, report_id: str) -> bool:
        key = digest_identifier(delivery_key)
        session = digest_market_date(market_date)
        identifier = digest_identifier(report_id)
        rows = self._request(
            "POST", endpoint=f"{self.url}/rest/v1/daily_digest_deliveries",
            params={"on_conflict": "owner,delivery_key"},
            headers={**self.headers, "Prefer": "resolution=ignore-duplicates,return=representation"},
            json={"owner": self.owner, "delivery_key": key,
                  "market_date": session, "report_id": identifier, "status": "reserved"},
        ).json()
        if rows == []:
            return False
        if (not isinstance(rows, list) or len(rows) != 1
                or rows[0].get("owner") != self.owner
                or rows[0].get("delivery_key") != key):
            raise JournalStorageError("No se pudo confirmar la reserva del correo; no se enviará.")
        return True

    def get_daily_digest_status(self, delivery_key: str) -> str | None:
        key = digest_identifier(delivery_key)
        rows = self._request("GET", endpoint=f"{self.url}/rest/v1/daily_digest_deliveries",
            params={"owner": f"eq.{self.owner}", "delivery_key": f"eq.{key}",
                    "select": "owner,delivery_key,status", "limit": "2"}).json()
        if rows == []:
            return None
        if (not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict)
                or rows[0].get("owner") != self.owner or rows[0].get("delivery_key") != key
                or rows[0].get("status") not in {"reserved", "sent", "failed", "uncertain"}):
            raise JournalStorageError("No se pudo confirmar el estado del correo.")
        return rows[0]["status"]

    def finish_daily_digest(self, delivery_key: str, status: str, error_type: str = "") -> None:
        key = digest_identifier(delivery_key)
        terminal, kind = digest_terminal_state(status, error_type)
        self._request(
            "PATCH", endpoint=f"{self.url}/rest/v1/daily_digest_deliveries",
            params={"owner": f"eq.{self.owner}", "delivery_key": f"eq.{key}",
                    "status": "eq.reserved"},
            json={"status": terminal, "error_type": kind,
                  "finished_at": datetime.now(timezone.utc).isoformat()},
        )

    def get_alert_preferences(self) -> AlertPreferences:
        response = self._request(
            "GET",
            endpoint=self.alert_preferences_endpoint,
            params={
                "owner": f"eq.{self.owner}",
                "select": ",".join(ALERT_PREFERENCE_COLUMNS),
                "limit": "1",
            },
        )
        rows = response.json()
        if not isinstance(rows, list):
            raise JournalStorageError("Supabase devolvió preferencias de alertas inválidas.")
        return preferences_from_mapping(
            rows[0] if rows else None,
            owner=self.owner,
        )

    def save_alert_preferences(self, preferences: AlertPreferences) -> None:
        values = normalize_alert_preferences(**preferences.__dict__)
        if values.owner != self.owner.strip().lower():
            raise ValueError("No se pueden modificar las alertas de otro usuario.")
        self._request(
            "POST",
            endpoint=self.alert_preferences_endpoint,
            params={"on_conflict": "owner"},
            json=values.__dict__,
            headers={
                **self.headers,
                "Prefer": "resolution=merge-duplicates,return=minimal",
            },
        )

    def list_enabled_alert_preferences(self) -> list[AlertPreferences]:
        """Uso exclusivo del proceso servidor que prepara todos los resúmenes."""

        rows = self._list_rows(
            endpoint=self.alert_preferences_endpoint,
            params={
                "enabled": "eq.true",
                "select": ",".join(ALERT_PREFERENCE_COLUMNS),
                "order": "owner.asc",
            },
        )
        if not isinstance(rows, list):
            raise JournalStorageError("Supabase devolvió preferencias de alertas inválidas.")
        return [
            preferences_from_mapping(row, owner=str(row.get("owner") or ""))
            for row in rows
            if isinstance(row, dict) and row.get("owner")
        ]

    def list_alert_states(self) -> pd.DataFrame:
        params = {
            "owner": f"eq.{self.owner}",
            "select": ",".join(ALERT_STATE_COLUMNS),
            "order": "ticker.asc",
        }
        try:
            rows = self._list_rows(
                endpoint=self.alert_states_endpoint,
                params=params,
            )
        except JournalStorageError as exc:
            if not self._is_missing_columns_error(
                exc, EXTENDED_ALERT_STATE_COLUMNS
            ):
                raise
            rows = self._list_rows(
                endpoint=self.alert_states_endpoint,
                params={
                    **params,
                    "select": ",".join(LEGACY_ALERT_STATE_COLUMNS),
                },
            )
        if not isinstance(rows, list):
            raise JournalStorageError("Supabase devolvió estados de alertas inválidos.")
        if not rows:
            return pd.DataFrame(columns=ALERT_STATE_COLUMNS)
        frame = pd.DataFrame(rows)
        for column in ALERT_STATE_COLUMNS:
            if column not in frame.columns:
                frame[column] = None
        return frame.loc[:, ALERT_STATE_COLUMNS]

    def upsert_alert_states(self, states: list[AlertState]) -> None:
        if not states:
            return
        for state in states:
            if state.owner != self.owner.strip().lower():
                raise ValueError("No se pueden modificar estados de otro usuario.")
        request_kwargs = {
            "endpoint": self.alert_states_endpoint,
            "params": {"on_conflict": "owner,ticker"},
            "headers": {
                **self.headers,
                "Prefer": "resolution=merge-duplicates,return=minimal",
            },
        }
        try:
            self._request(
                "POST",
                json=[state.__dict__ for state in states],
                **request_kwargs,
            )
        except JournalStorageError as exc:
            if not self._is_missing_columns_error(
                exc, EXTENDED_ALERT_STATE_COLUMNS
            ):
                raise
            self._request(
                "POST",
                json=[
                    {
                        column: getattr(state, column)
                        for column in LEGACY_ALERT_STATE_COLUMNS
                    }
                    for state in states
                ],
                **request_kwargs,
            )

    def open_positions(self) -> pd.DataFrame:
        return calculate_open_positions(self.list_operations())

    def portfolio_summary(self) -> pd.DataFrame:
        return self.open_positions()
