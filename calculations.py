"""All application and snapshot calculations, in ordinary Python.

Review this file for post-database numeric transformations. The dashboards
fetch authenticated inputs and render returned results; this module performs
no database/API calls, UI operations, or writes. Database-provided aggregates
are documented alongside this file in DATABASE_AGGREGATIONS.md.

Sections: shared settings; contribution room; live portfolio/holding metrics;
public legacy read-model variants; historical snapshot calculations; chart and
page-specific calculations. Keep business filters, units and assumptions near
the function that implements them. No formula interpreter or JSON rule layer.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from html import escape
import math
import re
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd

# Shared calculation settings and classification labels.
DEFAULT_SYMBOL = "VFV.TO"
DEFAULT_TARGET_CAGR = 0.10
COMFORT_ZONE_MULTIPLIER = 0.10
EMA_PERIODS = [8, 20, 50, 100, 200]
VANCOUVER_TZ = ZoneInfo("America/Vancouver")
ACCOUNT_TYPE_LABELS = {
    "tfsa": "TFSA",
    "rrsp": "RRSP",
    "fhsa": "FHSA",
    "taxable": "Taxable",
    "non_registered": "Non-registered",
    "chequing": "Chequing",
    "savings": "Savings",
    "brokerage": "Brokerage",
    "cash": "Cash",
    "other": "Other",
}
REGISTERED_ACCOUNT_TYPES = ["tfsa", "rrsp", "fhsa"]
AMOUNT_ONLY_BUY_ASSET_TYPES = {"gic", "redeemable_gic"}
TERM_HOLDING_ASSET_TYPES = {"gic", "redeemable_gic"}
PORTFOLIO_ASSET_TYPES = {
    "cash": "Cash",
    "savings_account": "Savings account",
    "money_market": "Money market",
    "gic": "GIC",
    "redeemable_gic": "Flexible / Redeemable GIC",
    "equity_index": "Equity index",
    "equity": "Equity",
    "short_bond": "Short bond",
    "intermediate_bond": "Intermediate bond",
    "long_bond": "Long bond",
    "real_estate": "Real estate",
    "gold": "Gold",
    "commodity": "Commodity",
    "crypto": "Crypto",
    "alternative": "Alternative",
    "other": "Other",
}
PREFERRED_HOLDING_SYMBOLS = [DEFAULT_SYMBOL, "XEQT.TO", "QQC.TO", "CASH.TO", "QQQ"]
ASSET_PLAN_COLUMNS = list(PORTFOLIO_ASSET_TYPES)


@dataclass(frozen=True)
class SnapshotInputs:
    portfolios: pd.DataFrame
    holdings: pd.DataFrame
    transactions: pd.DataFrame
    price_history_by_symbol: dict[str, pd.DataFrame]
    accounts: pd.DataFrame


# Contribution room: per registered wrapper; never mix TFSA/RRSP/FHSA pools.

def number(value):
    if value is None or pd.isna(value):
        return None
    result = Decimal(str(value))
    if not result.is_finite():
        raise InvalidOperation('Non-finite amount')
    return result


def transaction_amount(row, priority):
    values = {key: number(row.get(key)) for key in
              ['cash_amount', 'quantity', 'price', 'principal_amount', 'interest_amount']}
    values['quantity_times_price'] = (values['quantity'] * values['price']
        if values['quantity'] is not None and values['price'] is not None else None)
    values['principal_plus_interest'] = ((values['principal_amount'] or Decimal(0)) +
        (values['interest_amount'] or Decimal(0)) if values['principal_amount'] is not None or
        values['interest_amount'] is not None else None)
    for key in priority:
        if values[key] is not None:
            return values[key], key
    raise ValueError('Missing transaction amount')


def registered_room_transaction_audit(accounts, transactions, as_of=None):
    """One row per candidate input, with the exact contribution and exclusion reason."""
    today = pd.Timestamp(as_of or date.today()).date()
    account_map = {row['id']: row for row in accounts.to_dict('records')}
    tx_map = {row['id']: row for row in transactions.to_dict('records')}
    rows = []
    for tx in transactions.to_dict('records'):
        account = account_map.get(tx.get('account_id'), {})
        wrapper = account.get('account_type')
        kind = tx.get('transaction_type')
        reason, warning, amount, field = 'Transaction type does not consume contribution room', '', Decimal(0), ''
        contribution = Decimal(0)
        if not account:
            reason, warning = 'Review required: account not found', 'Transaction account could not be resolved; not included'
        elif wrapper not in REGISTERED_ACCOUNT_TYPES:
            reason = f'Excluded: account type {wrapper} is outside registered contribution-room scope'
        elif kind in {'deposit', 'transfer_in'}:
            reason = 'Included: external contribution'
            source = tx_map.get(tx.get('source_transaction_id'))
            source_account = account_map.get(source.get('account_id'), {}) if source else {}
            tx_date = pd.to_datetime(tx.get('transaction_date'), errors='coerce')
            if account.get('is_paper_trading', False):
                reason = 'Excluded: paper account'
            elif pd.isna(tx_date):
                reason, warning = 'Review required: missing date', 'Missing date; not included'
            elif tx_date.date() > today:
                reason = 'Excluded: future transaction'
            elif kind == 'transfer_in' and source and source['account_id'] == tx['account_id']:
                reason = 'Excluded: same-account internal reclassification'
            elif (kind == 'transfer_in' and source and source['transaction_type'] == 'transfer_out'
                  and source_account.get('account_type') == wrapper
                  and not source_account.get('is_paper_trading', False)):
                reason = 'Excluded: linked same-wrapper transfer (confirm direct transfer)'
                warning = 'Confirm the linked transfer was direct, rather than a withdrawal followed by a new contribution'
            else:
                try:
                    amount, field = transaction_amount(tx, ('cash_amount', 'quantity_times_price', 'price', 'quantity', 'principal_plus_interest'))
                    if (tx.get('currency') or account.get('currency')) != 'CAD':
                        raise ValueError('Non-CAD amount; contribution-date CAD conversion required')
                    if amount < 0:
                        raise ValueError('Negative contribution amount')
                    contribution = amount
                    if kind == 'transfer_in':
                        warning = 'Transfer included; review whether a direct-transfer source link is missing'
                except (ValueError, InvalidOperation) as error:
                    reason, warning = 'Review required: invalid amount', str(error)
        rows.append(dict(transaction_id=tx['id'], transaction_date=tx.get('transaction_date'),
            account=account.get('account_name'), wrapper_type=wrapper, transaction_type=kind,
            source_transaction_id=tx.get('source_transaction_id'), amount_field=field,
            used_room_delta=contribution, reason=reason, warning=warning))
    return pd.DataFrame(rows, columns=['transaction_id', 'transaction_date', 'account', 'wrapper_type',
        'transaction_type', 'source_transaction_id', 'amount_field', 'used_room_delta', 'reason', 'warning'])


def calculate_registered_room_status(status, accounts, transactions, as_of=None):
    """Recompute contribution room separately for TFSA, RRSP and FHSA.

    The manual total is a cumulative pool matching the transaction history,
    not an already-net remaining-room figure. This is not an annual tax engine.
    Missing/invalid inputs and assumed direct transfers remain visible in audit.
    """
    audit = registered_room_transaction_audit(accounts, transactions, as_of)
    result = status.copy()
    for index, row in result.iterrows():
        matched = audit[audit['wrapper_type'] == row['wrapper_type']]
        used = float(sum(matched['used_room_delta'], Decimal(0)))
        total = 0.0 if pd.isna(row.get('total_room')) else float(row['total_room'])
        result.loc[index, 'database_used_room'] = row.get('used_room')
        result.loc[index, 'used_room'] = used
        result.loc[index, 'remaining_room'] = max(total - used, 0.0)
        result.loc[index, 'overused_room'] = max(used - total, 0.0)
        result.loc[index, 'used_pct'] = used / total if total > 0 else None
        result.loc[index, 'remaining_pct'] = max(total - used, 0.0) / total if total > 0 else None
    return result, audit


# ========================================================================
# Live dashboard calculations
# ========================================================================


def accounts_included_in_global_aggregates(accounts: pd.DataFrame) -> pd.DataFrame:
    """Exclude simulated accounts from cross-account and tax summaries."""
    if accounts.empty:
        return accounts.copy()
    is_paper_trading = accounts.get(
        "is_paper_trading", pd.Series(False, index=accounts.index)
    )
    return accounts[~is_paper_trading.fillna(False).astype(bool)].copy()


def portfolio_page_options(portfolios: pd.DataFrame) -> list[str]:
    if portfolios.empty or "name" not in portfolios:
        return []
    return [str(name) for name in portfolios["name"].dropna()]


def portfolio_metadata_by_name(portfolios: pd.DataFrame, name: str) -> pd.Series | None:
    if portfolios.empty or "name" not in portfolios:
        return None
    matching = portfolios[portfolios["name"] == name]
    if matching.empty:
        return None
    return matching.iloc[0]


def portfolios_included_in_total_assets(portfolios: pd.DataFrame) -> pd.DataFrame:
    """Return real portfolios whose values belong in cross-portfolio totals."""
    if portfolios.empty:
        return portfolios.copy()

    result = portfolios.copy()
    is_paper_trading = result.get("is_paper_trading", pd.Series(False, index=result.index))
    return result[~is_paper_trading.fillna(False).astype(bool)].copy()


def aggregate_total_assets_snapshots(
    portfolio_snapshots: pd.DataFrame,
    portfolios: pd.DataFrame,
) -> pd.DataFrame:
    """Rebuild total-assets history from only portfolios included in the total."""
    if portfolio_snapshots.empty:
        return pd.DataFrame()

    included_ids = pd.to_numeric(
        portfolios_included_in_total_assets(portfolios).get("id"), errors="coerce"
    ).dropna().astype(int)
    rows = portfolio_snapshots.copy()
    rows["portfolio_id"] = pd.to_numeric(rows.get("portfolio_id"), errors="coerce")
    rows = rows[rows["portfolio_id"].isin(set(included_ids))].copy()
    if rows.empty:
        return pd.DataFrame()

    rows["snapshot_month"] = pd.to_datetime(rows["snapshot_month"], errors="coerce")
    rows["month_end_date"] = pd.to_datetime(rows["month_end_date"], errors="coerce")
    rows["net_worth"] = pd.to_numeric(rows["net_worth"], errors="coerce").fillna(0)
    rows["principal_value"] = pd.to_numeric(
        rows.get("principal_value", pd.Series(0.0, index=rows.index)),
        errors="coerce",
    )
    rows["weighted_expected_return_rate"] = pd.to_numeric(
        rows.get("weighted_expected_return_rate"), errors="coerce"
    )
    rows = rows.dropna(subset=["snapshot_month"]).copy()
    if rows.empty:
        return pd.DataFrame()

    def weighted_return(group: pd.DataFrame) -> float | None:
        weighted = group[group["weighted_expected_return_rate"].notna() & (group["net_worth"] > 0)]
        total_weight = float(weighted["net_worth"].sum())
        if total_weight <= 0:
            return None
        return float((weighted["net_worth"] * weighted["weighted_expected_return_rate"]).sum() / total_weight)

    result = (
        rows.groupby("snapshot_month", as_index=False)
        .agg(
            month_end_date=("month_end_date", "max"),
            net_worth=("net_worth", "sum"),
            principal_value=(
                "principal_value",
                lambda values: values.sum(min_count=1),
            ),
        )
    )
    weighted_returns = rows.groupby("snapshot_month").apply(weighted_return).rename(
        "weighted_expected_return_rate"
    ).reset_index()
    return result.merge(weighted_returns, on="snapshot_month", how="left")


def default_income_amount(
    transaction_type: str,
    cash_amount: float | None,
    interest_amount: float | None,
    income_amount: float | None,
) -> float | None:
    if income_amount is not None:
        return income_amount
    if transaction_type in {"interest", "dividend"}:
        return cash_amount
    if transaction_type == "maturity":
        return interest_amount
    return None


def holding_detail_options(holdings: pd.DataFrame) -> list[tuple[str, int]]:
    if holdings.empty or "id" not in holdings:
        return []

    active_holdings = holdings.copy()
    if "active" in active_holdings:
        active_holdings = active_holdings[active_holdings["active"].fillna(False)]
    if "archived" in active_holdings:
        active_holdings = active_holdings[~active_holdings["archived"].fillna(False)]
    value_columns = [
        column
        for column in [
            "net_quantity",
            "current_value",
            "expected_maturity_value",
            "maturity_value",
            "principal_amount",
            "principal_value",
            "book_value",
        ]
        if column in active_holdings
    ]
    if value_columns:
        numeric_values = active_holdings[value_columns].apply(
            pd.to_numeric,
            errors="coerce",
        ).fillna(0)
        active_holdings = active_holdings[numeric_values.abs().sum(axis=1) != 0]

    options: list[tuple[str, int]] = []
    sorted_holdings = sort_by_available_columns(
        active_holdings,
        ["portfolio_name", "display_order", "asset_name", "holding_name", "id"],
    )
    for row in sorted_holdings.itertuples():
        holding_name = getattr(row, "holding_name", None)
        has_holding_name = (
            holding_name is not None
            and not pd.isna(holding_name)
            and str(holding_name).strip()
        )
        suffix = f" ({str(holding_name).strip()})" if has_holding_name else ""
        label = f"{row.portfolio_name} - {row.asset_name}{suffix}"
        options.append((label, int(row.id)))
    return options


def active_detail_rows(frame: pd.DataFrame) -> pd.DataFrame:
    if frame.empty:
        return frame

    active_rows = frame.copy()
    if "active" in active_rows:
        active_rows = active_rows[active_rows["active"].fillna(False)]
    if "archived" in active_rows:
        active_rows = active_rows[~active_rows["archived"].fillna(False)]

    value_columns = [
        column
        for column in [
            "net_quantity",
            "current_value",
            "expected_maturity_value",
            "maturity_value",
            "principal_amount",
            "principal_value",
            "book_value",
            "accrued_interest",
        ]
        if column in active_rows
    ]
    if value_columns:
        numeric_values = active_rows[value_columns].apply(
            pd.to_numeric,
            errors="coerce",
        ).fillna(0)
        active_rows = active_rows[numeric_values.abs().sum(axis=1) != 0]
    return active_rows


def sort_by_available_columns(
    frame: pd.DataFrame,
    columns: list[str],
    ascending: list[bool] | None = None,
) -> pd.DataFrame:
    if frame.empty:
        return frame

    available_columns = [column for column in columns if column in frame.columns]
    if not available_columns:
        return frame

    if ascending is None:
        available_ascending = [True] * len(available_columns)
    else:
        ascending_map = {column: ascending[index] for index, column in enumerate(columns)}
        available_ascending = [
            ascending_map.get(column, True) for column in available_columns
        ]

    return frame.sort_values(
        available_columns,
        ascending=available_ascending,
        na_position="last",
    )


def ensure_principal_value_column(frame: pd.DataFrame) -> pd.DataFrame:
    if frame.empty:
        return frame.copy()

    normalized = frame.copy()
    book_values = (
        pd.to_numeric(normalized.get("book_value"), errors="coerce")
        if "book_value" in normalized
        else pd.Series([pd.NA] * len(normalized), index=normalized.index, dtype="object")
    )
    if "principal_value" not in normalized:
        normalized["principal_value"] = book_values
    else:
        normalized["principal_value"] = pd.to_numeric(
            normalized["principal_value"],
            errors="coerce",
        ).where(
            pd.to_numeric(normalized["principal_value"], errors="coerce").notna(),
            book_values,
        )
    return normalized


def asset_type_label(asset_type: Any) -> str:
    if asset_type is None or pd.isna(asset_type):
        return "Unknown"
    return PORTFOLIO_ASSET_TYPES.get(str(asset_type), str(asset_type))


def holding_detail_identifier(row: pd.Series | dict[str, Any]) -> str:
    asset_type = asset_type_label(row.get("asset_type"))
    asset_name = str(row.get("asset_name") or f"Asset {int(row.get('asset_id', 0))}")
    base_label = f"{asset_type} - {asset_name}"
    holding_name = row.get("holding_name")
    if holding_name is None or pd.isna(holding_name) or not str(holding_name).strip():
        return base_label
    return f"{base_label} ({str(holding_name).strip()})"


def holding_detail_portfolio_options(holdings: pd.DataFrame) -> dict[str, pd.DataFrame]:
    active_holdings = active_detail_rows(holdings)
    if active_holdings.empty:
        return {}

    grouped_options: dict[str, pd.DataFrame] = {}
    for portfolio_name, group in active_holdings.groupby("portfolio_name", dropna=False):
        label = (
            str(portfolio_name).strip()
            if portfolio_name is not None and not pd.isna(portfolio_name) and str(portfolio_name).strip()
            else "Unknown portfolio"
        )
        grouped_options[label] = sort_by_available_columns(
            group,
            ["display_order", "asset_name", "holding_name", "id"],
        )
    return dict(sorted(grouped_options.items(), key=lambda item: item[0]))


def holding_detail_labels(rows: pd.DataFrame) -> dict[str, int]:
    options: dict[str, int] = {}
    duplicate_counts = (
        rows.apply(holding_detail_identifier, axis=1).value_counts().to_dict()
        if not rows.empty
        else {}
    )
    for row in rows.to_dict("records"):
        label = holding_detail_identifier(row)
        if duplicate_counts.get(label, 0) > 1:
            label = f"{label} [#{int(row['id'])}]"
        options[label] = int(row["id"])
    return options


def holding_summary(holdings: pd.DataFrame) -> tuple[float | None, float | None]:
    if holdings.empty:
        return None, None

    active_holdings = holdings[holdings["net_quantity"].fillna(0) != 0].copy()
    if active_holdings.empty:
        return None, None

    total_quantity = active_holdings["net_quantity"].sum()
    if not total_quantity:
        return None, None

    cost_rows = active_holdings.dropna(subset=["weighted_average_cost"])
    if cost_rows.empty:
        return None, float(total_quantity)

    weighted_cost = (
        cost_rows["weighted_average_cost"] * cost_rows["net_quantity"]
    ).sum()
    cost_quantity = cost_rows["net_quantity"].sum()
    if not cost_quantity:
        return None, float(total_quantity)

    return float(weighted_cost / cost_quantity), float(total_quantity)


def transaction_cash_amounts(transactions: pd.DataFrame) -> pd.Series:
    """Return the cash amount represented by each transaction row."""
    if transactions.empty:
        return pd.Series(dtype="float64")

    cash_amount = pd.to_numeric(transactions.get("cash_amount"), errors="coerce")
    price = pd.to_numeric(transactions.get("price"), errors="coerce")
    quantity = pd.to_numeric(transactions.get("quantity"), errors="coerce")
    unit_value = price * quantity
    return cash_amount.fillna(unit_value).fillna(price).fillna(0.0)


def market_position_return_summary(
    current_value: Any,
    average_cost: Any,
    total_quantity: Any,
    transactions: pd.DataFrame,
) -> dict[str, float | None]:
    """Calculate market-position return including cash dividends already paid."""
    market_value = pd.to_numeric(current_value, errors="coerce")
    average_cost_value = pd.to_numeric(average_cost, errors="coerce")
    quantity_value = pd.to_numeric(total_quantity, errors="coerce")
    position_cost_basis = (
        float(average_cost_value * quantity_value)
        if pd.notna(average_cost_value) and pd.notna(quantity_value)
        else None
    )
    if transactions.empty:
        return {
            "position_cost_basis": position_cost_basis,
            "cash_distributions": 0.0,
            "sale_proceeds": 0.0,
            "total_return": (
                float(market_value) - position_cost_basis
                if pd.notna(market_value) and position_cost_basis is not None
                else None
            ),
            "total_return_rate": None,
        }

    transaction_types = transactions["transaction_type"].astype(str)
    cash_amounts = transaction_cash_amounts(transactions)
    fees = pd.to_numeric(transactions.get("fees"), errors="coerce").fillna(0.0)
    income_amounts = pd.to_numeric(transactions.get("income_amount"), errors="coerce")
    dividend_cash = income_amounts.where(income_amounts.notna(), cash_amounts)
    cash_distributions = float(
        dividend_cash[transaction_types.isin(["dividend", "interest"])]
        .fillna(0.0)
        .sum()
    )
    purchase_cost = float(
        (cash_amounts[transaction_types == "buy"] + fees[transaction_types == "buy"])
        .fillna(0.0)
        .sum()
    )
    sale_proceeds = float(
        (cash_amounts[transaction_types == "sell"] - fees[transaction_types == "sell"])
        .fillna(0.0)
        .sum()
    )
    total_return = (
        float(market_value) + cash_distributions + sale_proceeds - purchase_cost
        if pd.notna(market_value) and purchase_cost > 0
        else None
    )
    return {
        "position_cost_basis": position_cost_basis,
        "cash_distributions": cash_distributions,
        "sale_proceeds": sale_proceeds,
        "total_return": total_return,
        "total_return_rate": (
            total_return / purchase_cost
            if total_return is not None and purchase_cost > 0
            else None
        ),
    }


def position_value_data(
    prices: pd.DataFrame,
    transactions: pd.DataFrame,
    target_cagr: float,
) -> pd.DataFrame:
    if prices.empty or transactions.empty:
        return pd.DataFrame()

    share_flows = transactions[
        transactions["transaction_type"].isin(["buy", "sell"])
        & transactions["transaction_date"].notna()
        & transactions["quantity"].notna()
    ].copy()
    contributions = transactions[
        (transactions["transaction_type"] == "buy")
        & transactions["transaction_date"].notna()
        & transactions["quantity"].notna()
        & transactions["price"].notna()
    ].copy()
    if share_flows.empty or contributions.empty:
        return pd.DataFrame()

    income_flows = transactions[
        transactions["transaction_type"].isin(["dividend", "interest"])
        & transactions["transaction_date"].notna()
    ].copy()
    if not income_flows.empty:
        income_flows["Distribution"] = pd.to_numeric(
            income_flows.get("income_amount"), errors="coerce"
        ).where(
            pd.to_numeric(income_flows.get("income_amount"), errors="coerce").notna(),
            transaction_cash_amounts(income_flows),
        ).fillna(0.0)

    share_flows = share_flows.sort_values("transaction_date")
    contributions = contributions.sort_values("transaction_date")
    first_transaction_date = contributions["transaction_date"].min().normalize()
    value_prices = prices[prices["price_date"] >= first_transaction_date].copy()
    if value_prices.empty:
        return pd.DataFrame()

    rows: list[dict[str, Any]] = []
    for price_row in value_prices.itertuples():
        price_date = price_row.price_date.normalize()
        active_share_flows = share_flows[share_flows["transaction_date"] <= price_date]
        active_contributions = contributions[
            contributions["transaction_date"] <= price_date
        ]
        if active_share_flows.empty or active_contributions.empty:
            continue

        signed_quantities = active_share_flows["quantity"].where(
            active_share_flows["transaction_type"] == "buy",
            -active_share_flows["quantity"],
        )
        quantity = signed_quantities.sum()
        market_value = float(price_row.close) * float(quantity)
        distributions = float(
            income_flows.loc[
                income_flows["transaction_date"] <= price_date,
                "Distribution",
            ].sum()
        ) if not income_flows.empty else 0.0

        cost_basis = 0.0
        target_value = 0.0
        for flow in active_contributions.itertuples():
            fees = 0 if pd.isna(flow.fees) else float(flow.fees)
            contribution = float(flow.quantity) * float(flow.price) + fees
            cost_basis += contribution
            elapsed_days = (price_date - flow.transaction_date.normalize()).days
            annualized_growth = (1 + target_cagr) ** (elapsed_days / 365)
            target_value += contribution * annualized_growth

        rows.append(
            {
                "Date": price_date,
                "Market Value": market_value,
                "Cash Distributions": distributions,
                "Total Return Value": market_value + distributions,
                "Cost Basis": cost_basis,
                "Target Value": target_value,
                "Comfort Zone Low": target_value * (1 - COMFORT_ZONE_MULTIPLIER),
                "Comfort Zone High": target_value * (1 + COMFORT_ZONE_MULTIPLIER),
                "Actual Growth": market_value + distributions - cost_basis,
                "Target Growth": target_value - cost_basis,
                "Comfort Zone Low Growth": (
                    target_value * (1 - COMFORT_ZONE_MULTIPLIER)
                )
                - cost_basis,
                "Comfort Zone High Growth": (
                    target_value * (1 + COMFORT_ZONE_MULTIPLIER)
                )
                - cost_basis,
            }
        )

    return pd.DataFrame(rows)


def latest_ema_data(prices: pd.DataFrame) -> pd.DataFrame:
    if prices.empty:
        return pd.DataFrame()

    close_prices = prices[["price_date", "close"]].dropna().sort_values("price_date")
    rows: list[dict[str, Any]] = []
    latest_date = close_prices["price_date"].max()
    for period in EMA_PERIODS:
        if len(close_prices) < period:
            continue
        ema_value = float(
            close_prices["close"].ewm(span=period, adjust=False).mean().iloc[-1]
        )
        rows.append(
            {
                "Date": latest_date,
                "Indicator": f"EMA{period}",
                "Value": ema_value,
                "Label": f"EMA{period} {ema_value:,.2f}",
            }
        )

    return pd.DataFrame(rows)


def format_optional_percent_value(value: Any) -> str:
    if value is None or pd.isna(value):
        return "Not available"
    return f"{float(value):,.2f}%"


def parse_optional_float(value: str, label: str) -> float | None:
    cleaned = value.strip()
    if not cleaned:
        return None
    try:
        return float(cleaned)
    except ValueError as error:
        raise ValueError(f"{label} must be a number.") from error


def parse_optional_int(value: str, label: str) -> int | None:
    cleaned = value.strip()
    if not cleaned:
        return None
    try:
        return int(cleaned)
    except ValueError as error:
        raise ValueError(f"{label} must be an integer.") from error


def parse_optional_date(value: str, label: str) -> date | None:
    cleaned = value.strip()
    if not cleaned:
        return None
    try:
        return date.fromisoformat(cleaned)
    except ValueError as error:
        raise ValueError(f"{label} must use YYYY-MM-DD format.") from error


def optional_date_value(value: Any) -> date | None:
    if value is None or pd.isna(value):
        return None
    if isinstance(value, pd.Timestamp):
        return value.date()
    if isinstance(value, date):
        return value
    return pd.to_datetime(value).date()


def optional_number_value(value: Any) -> float | None:
    if value is None or pd.isna(value):
        return None
    return float(value)


def svg_triangle_radar(
    weighted_scores: pd.DataFrame,
    target_scores: pd.DataFrame | None = None,
) -> str:
    """Render current and/or preset target scores; absent current data draws no current series."""
    axis_order = ["Risk", "Liquidity", "Return"]
    values = {
        row["axis"]: float(row["score"])
        for row in weighted_scores.to_dict("records")
    }
    target_values = (
        {
            row["axis"]: float(row["score"])
            for row in target_scores.to_dict("records")
        }
        if target_scores is not None and not target_scores.empty
        else {}
    )
    width = 420
    height = 380
    cx = width / 2
    cy = height / 2 + 8
    radius = 130
    angles = {
        "Risk": -90,
        "Liquidity": 30,
        "Return": 150,
    }
    def point(axis: str, scale: float) -> tuple[float, float]:
        angle = angles[axis] * 3.141592653589793 / 180.0
        return (
            cx + radius * scale * math.cos(angle),
            cy + radius * scale * math.sin(angle),
        )

    grid_levels = [0.25, 0.5, 0.75, 1.0]
    grid_polygons = []
    for level in grid_levels:
        coords = [point(axis, level) for axis in axis_order]
        grid_polygons.append(
            " ".join(f"{x:.1f},{y:.1f}" for x, y in coords)
        )

    data_coords = [
        point(axis, max(0.0, min(10.0, values.get(axis, 0.0))) / 10.0)
        for axis in axis_order
    ]
    data_polygon = " ".join(f"{x:.1f},{y:.1f}" for x, y in data_coords)
    target_polygon = ""
    if target_values:
        target_coords = [
            point(axis, max(0.0, min(10.0, target_values.get(axis, 0.0))) / 10.0)
            for axis in axis_order
        ]
        target_polygon = " ".join(f"{x:.1f},{y:.1f}" for x, y in target_coords)

    axis_lines = []
    axis_labels = []
    tick_labels = []
    for axis in axis_order:
        x, y = point(axis, 1.0)
        axis_lines.append(
            f'<line class="triangle-axis" x1="{cx:.1f}" y1="{cy:.1f}" x2="{x:.1f}" y2="{y:.1f}" stroke-width="1.5" />'
        )
        lx, ly = point(axis, 1.16)
        axis_labels.append(
            f'<text class="triangle-axis-label" x="{lx:.1f}" y="{ly:.1f}" font-size="15" font-weight="600" text-anchor="middle">{axis}</text>'
        )

    for level, label in zip(grid_levels, ["2.5", "5", "7.5", "10"]):
        tx, ty = point("Risk", level)
        tick_labels.append(
            f'<text class="triangle-tick-label" x="{tx + 10:.1f}" y="{ty + 4:.1f}" font-size="11">{label}</text>'
        )

    value_badges = []
    for axis in axis_order:
        if axis not in values:
            continue
        vx, vy = point(axis, max(0.0, min(10.0, values.get(axis, 0.0))) / 10.0)
        value_badges.append(
            f'<circle class="triangle-point" cx="{vx:.1f}" cy="{vy:.1f}" r="4.5" />'
            f'<text class="triangle-value-label" x="{vx:.1f}" y="{vy - 10:.1f}" font-size="12" text-anchor="middle">{values.get(axis, 0.0):.1f}</text>'
        )

    return f"""
    <style>
      .triangle-radar {{
        --triangle-bg: var(--background-color, #ffffff);
        --triangle-grid: color-mix(in srgb, var(--text-color, #0f172a) 18%, transparent);
        --triangle-axis: color-mix(in srgb, var(--text-color, #0f172a) 55%, transparent);
        --triangle-axis-text: var(--text-color, #0f172a);
        --triangle-tick-text: color-mix(in srgb, var(--text-color, #0f172a) 72%, transparent);
        --triangle-fill: rgba(59, 130, 246, 0.22);
        --triangle-stroke: #2563eb;
        --triangle-point: #1d4ed8;
        --triangle-value-text: #1e3a8a;
        --triangle-target-fill: rgba(245, 158, 11, 0.12);
        --triangle-target-stroke: #d97706;
        --triangle-target-point: #b45309;
        --triangle-target-value-text: #92400e;
      }}
      @media (prefers-color-scheme: dark) {{
        .triangle-radar {{
          --triangle-fill: rgba(125, 183, 255, 0.28);
          --triangle-stroke: #ffffff;
          --triangle-point: #ffffff;
          --triangle-value-text: #ffffff;
          --triangle-target-fill: rgba(251, 191, 36, 0.12);
          --triangle-target-stroke: #fbbf24;
          --triangle-target-point: #fde68a;
          --triangle-target-value-text: #fde68a;
        }}
      }}
      [data-theme-base="dark"] .triangle-radar,
      [data-base-theme="dark"] .triangle-radar,
      [data-testid="stAppViewContainer"][data-theme="dark"] .triangle-radar,
      .stApp[data-theme="dark"] .triangle-radar,
      .stApp[class*="dark"] .triangle-radar {{
        --triangle-bg: #000000;
        --triangle-fill: rgba(125, 183, 255, 0.28);
        --triangle-stroke: #ffffff;
        --triangle-point: #ffffff;
        --triangle-value-text: #ffffff;
        --triangle-target-fill: rgba(251, 191, 36, 0.12);
        --triangle-target-stroke: #fbbf24;
        --triangle-target-point: #fde68a;
        --triangle-target-value-text: #fde68a;
      }}
      .triangle-radar .triangle-bg {{ fill: var(--triangle-bg); }}
      .triangle-radar .triangle-grid {{ fill: none; stroke: var(--triangle-grid); stroke-width: 1; }}
      .triangle-radar .triangle-axis {{ stroke: var(--triangle-axis); }}
      .triangle-radar .triangle-shape {{ fill: var(--triangle-fill); stroke: var(--triangle-stroke); stroke-width: 3; }}
      .triangle-radar .triangle-point {{ fill: var(--triangle-point); }}
      .triangle-radar .triangle-target-shape {{ fill: var(--triangle-target-fill); stroke: var(--triangle-target-stroke); stroke-width: 2.5; stroke-dasharray: 8 6; }}
      .triangle-radar .triangle-target-point {{ fill: var(--triangle-target-point); }}
      .triangle-radar .triangle-axis-label {{ fill: var(--triangle-axis-text); }}
      .triangle-radar .triangle-tick-label {{ fill: var(--triangle-tick-text); }}
      .triangle-radar .triangle-value-label {{ fill: var(--triangle-value-text); }}
      .triangle-radar .triangle-target-value-label {{ fill: var(--triangle-target-value-text); }}
      .triangle-radar .triangle-legend-current {{ fill: var(--triangle-stroke); }}
      .triangle-radar .triangle-legend-target {{ fill: var(--triangle-target-stroke); }}
      .triangle-radar .triangle-legend-text {{ fill: var(--triangle-axis-text); }}
    </style>
    <div class="triangle-radar" style="display:flex; justify-content:center; padding: 8px 0 22px 0;">
      <svg width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img" aria-label="Investment triangle radar chart">
        <rect class="triangle-bg" x="0" y="0" width="{width}" height="{height}" rx="14" ry="14" />
        {' '.join(f'<polygon class="triangle-grid" points="{poly}" />' for poly in grid_polygons)}
        {''.join(axis_lines)}
        {f'<polygon class="triangle-shape" points="{data_polygon}" />' if values else ''}
        {f'<polygon class="triangle-target-shape" points="{target_polygon}" />' if target_polygon else ''}
        {''.join(value_badges)}
        {''.join(
            f'<circle class="triangle-target-point" cx="{point(axis, max(0.0, min(10.0, target_values.get(axis, 0.0))) / 10.0)[0]:.1f}" cy="{point(axis, max(0.0, min(10.0, target_values.get(axis, 0.0))) / 10.0)[1]:.1f}" r="4.2" />'
            f'<text class="triangle-target-value-label" x="{point(axis, max(0.0, min(10.0, target_values.get(axis, 0.0))) / 10.0)[0]:.1f}" y="{point(axis, max(0.0, min(10.0, target_values.get(axis, 0.0))) / 10.0)[1] + 18:.1f}" font-size="11" text-anchor="middle">{target_values.get(axis, 0.0):.1f}</text>'
            for axis in axis_order
        ) if target_values else ''}
        {''.join(axis_labels)}
        {''.join(tick_labels)}
        {'<rect x="18" y="16" width="10" height="10" rx="2" class="triangle-legend-current" /><text x="34" y="25" font-size="12" class="triangle-legend-text">Current</text>' if values else ''}
        {f'<rect x="92" y="16" width="10" height="10" rx="2" class="triangle-legend-target" /><text x="108" y="25" font-size="12" class="triangle-legend-text">Target</text>' if target_values else ''}
      </svg>
    </div>
    """


def compact_horizon_label(min_years: Any, max_years: Any) -> str:
    if min_years is None or pd.isna(min_years):
        return "Not set"
    min_value = float(min_years)
    if max_years is None or pd.isna(max_years) or float(max_years) == min_value:
        return f"{min_value:g} yr"
    return f"{min_value:g}-{float(max_years):g} yrs"


def current_local_datetime() -> datetime:
    return datetime.now(VANCOUVER_TZ)


def holding_supports_amount_only_buy(holding_meta: dict[str, Any]) -> bool:
    asset_type = str(holding_meta.get("asset_type") or "").strip().lower()
    return asset_type in AMOUNT_ONLY_BUY_ASSET_TYPES


def holding_supports_term_details(asset_type: Any) -> bool:
    return str(asset_type or "").strip().lower() in TERM_HOLDING_ASSET_TYPES


def amount_only_buy_effective_amount(
    entered_amount: float | None,
    cash_amount: float | None,
) -> float | None:
    if entered_amount is not None and entered_amount > 0:
        return entered_amount
    if cash_amount is not None and cash_amount > 0:
        return cash_amount
    return None


def current_calendar_year() -> int:
    return current_local_datetime().year


def years_elapsed_since_start(start_year: Any) -> float | None:
    if start_year is None or pd.isna(start_year):
        return None
    return max(float(current_calendar_year()) - float(start_year), 0.0)


def remaining_horizon_years(portfolio: pd.Series) -> tuple[float | None, float | None]:
    elapsed_years = years_elapsed_since_start(portfolio.get("start_year"))
    if elapsed_years is None:
        return (None, None)

    min_years = portfolio.get("target_horizon_years_min")
    max_years = portfolio.get("target_horizon_years_max")
    remaining_min = None
    remaining_max = None
    if min_years is not None and not pd.isna(min_years):
        remaining_min = max(float(min_years) - elapsed_years, 0.0)
    if max_years is not None and not pd.isna(max_years):
        remaining_max = max(float(max_years) - elapsed_years, 0.0)
    return (remaining_min, remaining_max)


def format_remaining_years_label(portfolio: pd.Series) -> str:
    remaining_min, remaining_max = remaining_horizon_years(portfolio)
    if remaining_min is None and remaining_max is None:
        return "Not set"

    if remaining_max is None:
        remaining_max = remaining_min
    if remaining_min is None:
        remaining_min = remaining_max

    if remaining_min is None or remaining_max is None:
        return "Not set"

    if abs(remaining_min - remaining_max) < 1e-9:
        if remaining_max <= 0:
            return "0 yr"
        if remaining_max == 1:
            return "1 yr"
        return f"{remaining_max:g} yrs"

    lower_bound = min(remaining_min, remaining_max)
    upper_bound = max(remaining_min, remaining_max)
    if upper_bound <= 0:
        return "0 yr"
    return f"{lower_bound:g}-{upper_bound:g} yrs"


def time_progress_against_max_horizon(portfolio: pd.Series) -> float | None:
    start_year = portfolio.get("start_year")
    max_horizon_years = pd.to_numeric(
        portfolio.get("target_horizon_years_max"),
        errors="coerce",
    )
    if (
        start_year is None
        or pd.isna(start_year)
        or max_horizon_years is None
        or pd.isna(max_horizon_years)
        or float(max_horizon_years) <= 0
    ):
        return None

    start_datetime = datetime(int(float(start_year)), 1, 1, tzinfo=VANCOUVER_TZ)
    current_datetime = current_local_datetime()
    total_duration_seconds = float(max_horizon_years) * 365.2425 * 24 * 60 * 60
    if total_duration_seconds <= 0:
        return None

    elapsed_seconds = max((current_datetime - start_datetime).total_seconds(), 0.0)
    return elapsed_seconds / total_duration_seconds


def portfolio_status_label(portfolio: pd.Series) -> str:
    labels = []
    if bool(portfolio.get("active", False)):
        labels.append("Active")
    else:
        labels.append("Inactive")
    if bool(portfolio.get("archived", False)):
        labels.append("Archived")
    if bool(portfolio.get("is_paper_trading", False)):
        labels.append("Paper trading")
    return " / ".join(labels)


def latest_comparison_metrics(
    tracked: pd.DataFrame,
    quote_snapshots: pd.DataFrame,
    symbols: list[str],
    mode: str,
) -> pd.DataFrame:
    rows = []
    for symbol in symbols:
        metadata_match = tracked[tracked["symbol"] == symbol]
        quote_match = quote_snapshots[quote_snapshots["symbol"] == symbol]
        metadata = metadata_match.iloc[0] if not metadata_match.empty else None
        quote_row = quote_match.iloc[0] if not quote_match.empty else None

        if mode == "PE":
            manual_value = metadata.get("manual_pe_ratio") if metadata is not None else None
            fallback_value = quote_row["pe_ratio"] if quote_row is not None else None
        elif mode == "Beta":
            manual_value = metadata.get("manual_beta") if metadata is not None else None
            fallback_value = quote_row["beta"] if quote_row is not None else None
        else:
            manual_value = None
            fallback_value = quote_row["average_volume"] if quote_row is not None else None

        value = manual_value if manual_value is not None and not pd.isna(manual_value) else fallback_value
        if value is None or pd.isna(value):
            continue
        rows.append({"Symbol": symbol, "Value": float(value)})

    return pd.DataFrame(rows)


def transaction_cash_amount(row: Any) -> float:
    quantity = 0 if pd.isna(row.quantity) else float(row.quantity or 0)
    price = 0 if pd.isna(row.price) else float(row.price or 0)
    if quantity and price:
        return quantity * price
    if price:
        return price
    return quantity


def cash_position_summary(
    transactions: pd.DataFrame,
    prices: pd.DataFrame,
) -> dict[str, float | None]:
    if transactions.empty:
        return {
            "principal": None,
            "quantity": None,
            "latest_close": None,
            "market_value": None,
            "dividends": None,
            "total_value": None,
            "total_gain": None,
            "gain_rate": None,
        }

    principal = 0.0
    quantity = 0.0
    dividends = 0.0
    for row in transactions.itertuples():
        amount = transaction_cash_amount(row)
        fees = 0 if pd.isna(row.fees) else float(row.fees or 0)
        row_quantity = 0 if pd.isna(row.quantity) else float(row.quantity or 0)
        if row.transaction_type == "buy":
            principal += amount + fees
            quantity += row_quantity
        elif row.transaction_type == "sell":
            principal -= amount - fees
            quantity -= row_quantity
        elif row.transaction_type == "dividend":
            dividends += amount

    latest_close = None
    market_value = None
    if not prices.empty and quantity:
        latest_close = float(prices.iloc[-1]["close"])
        market_value = latest_close * quantity

    total_value = market_value + dividends if market_value is not None else None
    total_gain = total_value - principal if total_value is not None else None
    gain_rate = total_gain / principal if total_gain is not None and principal else None
    return {
        "principal": principal,
        "quantity": quantity,
        "latest_close": latest_close,
        "market_value": market_value,
        "dividends": dividends,
        "total_value": total_value,
        "total_gain": total_gain,
        "gain_rate": gain_rate,
    }


def last_business_day_next_month(value: date) -> date:
    year = value.year + (1 if value.month == 12 else 0)
    month = 1 if value.month == 12 else value.month + 1
    next_month = 1 if month == 12 else month + 1
    next_year = year + (1 if month == 12 else 0)
    current = date(next_year, next_month, 1) - timedelta(days=1)
    while current.weekday() >= 5:
        current -= timedelta(days=1)
    return current


def expected_distribution_dates(distributions: pd.DataFrame) -> tuple[str, str]:
    if distributions.empty:
        return "Not available", "Not available"

    today = pd.Timestamp(pd.Timestamp.now(tz=VANCOUVER_TZ).date())
    future_ex = distributions[distributions["ex_dividend_date"] >= today]
    future_payment = distributions[distributions["payment_date"] >= today]

    if not future_ex.empty:
        ex_date = future_ex.sort_values("ex_dividend_date").iloc[0]["ex_dividend_date"]
        ex_label = ex_date.date().isoformat()
    else:
        latest_ex = distributions["ex_dividend_date"].max().date()
        ex_label = last_business_day_next_month(latest_ex).isoformat()

    if not future_payment.empty:
        payment_date = future_payment.sort_values("payment_date").iloc[0]["payment_date"]
        payment_label = payment_date.date().isoformat()
    else:
        latest_payment = distributions["payment_date"].max().date()
        payment_label = (
            last_business_day_next_month(latest_payment) + timedelta(days=7)
        ).isoformat()

    return ex_label, payment_label


def latest_metric_row(frame: pd.DataFrame) -> pd.Series | None:
    if frame.empty:
        return None
    preferred = frame[frame["source"] == "globalx_product_page"]
    if not preferred.empty:
        return preferred.sort_values("metric_date").iloc[-1]
    return frame.sort_values("metric_date").iloc[-1]


def metric_percent_label(row: pd.Series | None, column: str) -> str:
    if row is None or pd.isna(row[column]):
        return "Not set"
    return f"{row[column]:.2%}"


def metric_date_label(row: pd.Series | None) -> str:
    if row is None:
        return "Not set"
    return row["metric_date"].date().isoformat()


def yield_chart_data(yields: pd.DataFrame) -> pd.DataFrame:
    if yields.empty:
        return yields

    source_rank = {"derived_distribution_ttm": 0, "globalx_product_page": 1}
    chart_data = yields.copy()
    chart_data["source_rank"] = chart_data["source"].map(source_rank).fillna(0)
    chart_data = chart_data.sort_values(["metric_date", "source_rank"])
    chart_data = chart_data.drop_duplicates("metric_date", keep="last")
    chart_data["12-Month Trailing Yield"] = (
        chart_data["twelve_month_trailing_yield"] * 100
    )
    return chart_data


def cash_dividend_data(transactions: pd.DataFrame) -> pd.DataFrame:
    if transactions.empty:
        return pd.DataFrame()

    dividends = transactions[transactions["transaction_type"] == "dividend"].copy()
    if dividends.empty:
        return pd.DataFrame()

    dividends["Amount"] = [
        transaction_cash_amount(row) for row in dividends.itertuples()
    ]
    dividends = dividends[dividends["Amount"] > 0]
    if dividends.empty:
        return pd.DataFrame()

    dividends["Payment Month"] = dividends["transaction_date"].dt.to_period("M").dt.to_timestamp()
    return (
        dividends.groupby("Payment Month", as_index=False)["Amount"]
        .sum()
        .sort_values("Payment Month")
    )


def account_type_label(account_type: Any) -> str:
    if account_type is None or pd.isna(account_type):
        return "Unknown"
    return ACCOUNT_TYPE_LABELS.get(str(account_type), str(account_type))


def normalize_month_start(value: date) -> date:
    return value.replace(day=1)


def portfolio_horizon_bucket(midpoint_years: Any) -> str:
    midpoint = pd.to_numeric(midpoint_years, errors="coerce")
    if pd.isna(midpoint):
        return "Unspecified"
    if float(midpoint) <= 3:
        return "Short term"
    if float(midpoint) <= 10:
        return "Medium term"
    return "Long term"


def add_portfolio_overview_targets(
    overview: pd.DataFrame, allocation_plans: pd.DataFrame,
) -> pd.DataFrame:
    """Attach allocation-plan totals and their shares to existing overview rows.

    Target value sums the stored asset amounts per portfolio, independent of
    holdings. Missing plans remain null; explicit zero plans remain zero.
    Target share uses positive target values in the supplied overview only,
    preserving its portfolio eligibility and order. Amounts are not FX converted.
    """
    result = overview.copy()
    if result.empty:
        return result
    totals = pd.Series(dtype=float)
    if not allocation_plans.empty:
        amounts = allocation_plans.reindex(columns=ASSET_PLAN_COLUMNS).apply(pd.to_numeric, errors="coerce")
        totals = amounts.sum(axis=1, min_count=1)
        totals.index = pd.to_numeric(allocation_plans["portfolio_id"], errors="coerce")
    result["target_value"] = pd.to_numeric(result["id"], errors="coerce").map(totals)
    positive = result["target_value"].clip(lower=0).fillna(0)
    total = float(positive.sum())
    result["target_allocation_pct"] = positive / total if total > 0 else 0.0
    return result


def portfolio_overview_allocation_rows(overview: pd.DataFrame, value_column: str) -> pd.DataFrame:
    """Return positive chart slices and their total for target or actual values."""
    rows = overview[overview[value_column] > 0].copy()
    rows["chart_total"] = float(rows[value_column].sum())
    return rows


def build_global_portfolio_overview(
    portfolios: pd.DataFrame,
    holding_values: pd.DataFrame,
) -> pd.DataFrame:
    real_portfolios = portfolios_included_in_total_assets(portfolios)
    if real_portfolios.empty:
        return pd.DataFrame()

    active_holdings = active_detail_rows(holding_values)
    if active_holdings.empty:
        grouped_values = pd.DataFrame(columns=["portfolio_id", "market_value"])
    else:
        active_holdings = active_holdings.copy()
        active_holdings["current_value"] = pd.to_numeric(
            active_holdings.get("current_value"),
            errors="coerce",
        ).fillna(0)
        grouped_values = (
            active_holdings.groupby("portfolio_id", dropna=False, as_index=False)[
                "current_value"
            ]
            .sum()
            .rename(columns={"current_value": "market_value"})
        )

    overview = real_portfolios.copy()
    overview = overview.merge(
        grouped_values,
        how="left",
        left_on="id",
        right_on="portfolio_id",
    )
    overview["market_value"] = pd.to_numeric(
        overview.get("market_value"),
        errors="coerce",
    ).fillna(0)
    overview["target_horizon_years_min"] = pd.to_numeric(
        overview.get("target_horizon_years_min"),
        errors="coerce",
    )
    overview["target_horizon_years_max"] = pd.to_numeric(
        overview.get("target_horizon_years_max"),
        errors="coerce",
    )
    overview["horizon_midpoint_years"] = (
        overview["target_horizon_years_min"].fillna(overview["target_horizon_years_max"])
        + overview["target_horizon_years_max"].fillna(overview["target_horizon_years_min"])
    ) / 2
    overview["horizon_bucket"] = overview["horizon_midpoint_years"].apply(
        portfolio_horizon_bucket
    )
    overview["horizon_range_label"] = overview.apply(
        lambda row: compact_horizon_label(
            row.get("target_horizon_years_min"),
            row.get("target_horizon_years_max"),
        ),
        axis=1,
    )
    overview["included_in_total_assets"] = True
    total_market_value = float(
        overview.loc[overview["included_in_total_assets"], "market_value"].sum()
    )
    overview["allocation_pct"] = (
        overview["market_value"].where(overview["included_in_total_assets"], 0) / total_market_value
        if total_market_value > 0 else 0.0
    )
    overview["allocation_pct_display"] = overview["allocation_pct"] * 100
    return sort_by_available_columns(
        overview,
        ["display_order", "name", "market_value"],
    ).reset_index(drop=True)


def holdings_included_in_total_assets(
    holdings: pd.DataFrame, portfolios: pd.DataFrame,
) -> pd.DataFrame:
    """Select holdings belonging to real portfolios, including inactive portfolios."""
    if holdings.empty:
        return holdings.copy()
    if portfolios.empty or "id" not in portfolios or "portfolio_id" not in holdings:
        return holdings.iloc[0:0].copy()
    included_ids = calculate_holdings_included_in_total_assets_included_portfolio_ids(portfolios)
    portfolio_ids = calculate_holdings_included_in_total_assets_portfolio_ids(holdings)
    return select_holdings_included_in_total_assets_value(holdings, included_ids, portfolio_ids)


def current_expected_return_rate(holdings: pd.DataFrame) -> float | None:
    """Value-weight today's active holdings, returning percentage points.

    Simple redeemable GICs use outstanding principal (no accrued interest);
    other holdings use current value. Exclude closed, inactive, archived,
    non-positive values and non-finite/missing rates. A genuine zero rate
    remains in the denominator. Callers select portfolio/paper-account scope.
    This is an expected annual rate, not realized or annualized performance.
    """
    frame = active_detail_rows(holdings)
    if frame.empty or "expected_return_rate" not in frame:
        return None
    if "closed_on" in frame:
        closed = pd.to_datetime(frame["closed_on"], errors="coerce")
        frame = frame[closed.isna() | (closed > pd.Timestamp(current_local_datetime().date()))].copy()
    rates = pd.to_numeric(frame["expected_return_rate"], errors="coerce")
    missing_values = pd.Series(index=frame.index, dtype=float)
    weights = pd.to_numeric(frame.get("current_value", missing_values), errors="coerce")
    asset_types = frame.get("asset_type", pd.Series("", index=frame.index))
    interest_types = frame.get("interest_rate_type", pd.Series("simple", index=frame.index))
    simple_gic = asset_types.eq("redeemable_gic") & interest_types.fillna("simple").eq("simple")
    principal = frame.get(
        "principal_value", frame.get("principal_amount", frame.get("book_value", missing_values))
    )
    weights = weights.where(~simple_gic, pd.to_numeric(principal, errors="coerce"))
    valid = (
        rates.map(lambda value: pd.notna(value) and math.isfinite(value))
        & weights.map(lambda value: pd.notna(value) and math.isfinite(value) and value > 0)
    )
    if not valid.any():
        return None
    return float((rates[valid] * weights[valid]).sum() / weights[valid].sum())


def build_return_vs_inflation_rows(
    holdings: pd.DataFrame,
    inflation: pd.DataFrame,
    transactions: pd.DataFrame | None = None,
    price_history_by_symbol: dict[str, pd.DataFrame] | None = None,
) -> pd.DataFrame:
    if holdings.empty:
        return pd.DataFrame()

    frame = holdings.copy()
    frame = add_allocation_value(frame)
    if "expected_return_rate" not in frame:
        frame["expected_return_rate"] = pd.NA
    frame["expected_return_rate"] = pd.to_numeric(
        frame["expected_return_rate"],
        errors="coerce",
    )
    frame["allocation_weight"] = pd.to_numeric(
        frame["allocation_value"],
        errors="coerce",
    ).abs()
    for column in ["start_date", "closed_on"]:
        if column in frame:
            frame[column] = pd.to_datetime(frame[column], errors="coerce")

    normalized_transactions = (
        transactions.copy() if transactions is not None else pd.DataFrame()
    )
    if not normalized_transactions.empty:
        if "transaction_date" in normalized_transactions:
            normalized_transactions["transaction_date"] = pd.to_datetime(
                normalized_transactions["transaction_date"],
                errors="coerce",
            )
        if "holding_id" in normalized_transactions:
            normalized_transactions["holding_id"] = pd.to_numeric(
                normalized_transactions["holding_id"],
                errors="coerce",
            )
    all_transaction_holding_ids = (
        set(
            normalized_transactions["holding_id"]
            .dropna()
            .astype(int)
            .tolist()
        )
        if "holding_id" in normalized_transactions
        else set()
    )
    if price_history_by_symbol is None:
        price_history_by_symbol = {}

    inflation_frame = inflation.copy()
    if not inflation_frame.empty:
        inflation_frame["observation_month"] = pd.to_datetime(
            inflation_frame["observation_month"],
            errors="coerce",
        ).dt.to_period("M").dt.to_timestamp()
        inflation_frame["inflation_rate"] = pd.to_numeric(
            inflation_frame["inflation_rate"],
            errors="coerce",
        )
        inflation_frame = (
            inflation_frame.sort_values(["observation_month", "updated_at", "created_at"])
            .dropna(subset=["observation_month"])
            .drop_duplicates(subset=["observation_month"], keep="last")
        )

    start_candidates: list[pd.Timestamp] = []
    if "start_date" in frame:
        start_candidates.extend(
            [
                pd.to_datetime(value).to_period("M").to_timestamp()
                for value in frame["start_date"].dropna().tolist()
            ]
        )
    if not inflation_frame.empty:
        start_candidates.append(inflation_frame["observation_month"].min())
    if not start_candidates:
        return pd.DataFrame()

    start_month = min(start_candidates)
    end_month = pd.Timestamp(current_local_datetime().date()).to_period("M").to_timestamp()
    month_range = pd.date_range(start=start_month, end=end_month, freq="MS")
    inflation_lookup = (
        inflation_frame.set_index("observation_month")["inflation_rate"].to_dict()
        if not inflation_frame.empty
        else {}
    )

    rows: list[dict[str, Any]] = []
    principal_lookup_by_holding = (
        pd.to_numeric(frame.get("principal_amount"), errors="coerce")
        if "principal_amount" in frame
        else pd.Series(dtype="float64")
    )
    if not principal_lookup_by_holding.empty and "id" in frame:
        principal_lookup_by_holding.index = pd.to_numeric(frame["id"], errors="coerce")
        principal_lookup_by_holding = principal_lookup_by_holding.dropna()
    for observation_month in month_range:
        month_end = observation_month + pd.offsets.MonthEnd(0)
        eligible = frame[frame["expected_return_rate"].notna()].copy()
        if "start_date" in eligible:
            eligible = eligible[
                eligible["start_date"].isna() | (eligible["start_date"] <= month_end)
            ]
        if "closed_on" in eligible:
            eligible = eligible[
                eligible["closed_on"].isna() | (eligible["closed_on"] >= month_end)
            ]
        if normalized_transactions.empty:
            eligible = eligible[eligible["allocation_weight"] > 0].copy()
        else:
            transactions_to_month = normalized_transactions[
                normalized_transactions["transaction_date"] <= month_end
            ].copy()
            active_holding_ids = (
                set(
                    transactions_to_month["holding_id"]
                    .dropna()
                    .astype(int)
                    .tolist()
                )
                if "holding_id" in transactions_to_month
                else set()
            )
            if "id" in eligible:
                eligible["holding_id_int"] = pd.to_numeric(
                    eligible["id"],
                    errors="coerce",
                ).astype("Int64")
                eligible["has_transaction_history"] = eligible["holding_id_int"].apply(
                    lambda value: pd.notna(value) and int(value) in all_transaction_holding_ids
                )
                eligible["is_active_by_month_end"] = eligible["holding_id_int"].apply(
                    lambda value: pd.notna(value) and int(value) in active_holding_ids
                )
                eligible = eligible[
                    eligible["is_active_by_month_end"]
                    | ~eligible["has_transaction_history"]
                ].copy()
            book_value_by_holding = holding_book_values(
                transactions_to_month,
                principal_lookup_by_holding,
            )
            quantity_by_holding = signed_holding_quantities(transactions_to_month)
            matured_principal_by_holding = matured_principal_values(
                transactions_to_month,
                principal_lookup_by_holding,
            )
            eligible["allocation_weight"] = eligible.apply(
                lambda row: month_end_weight_from_row(
                    row,
                    month_end,
                    book_value_by_holding,
                    principal_lookup_by_holding,
                    quantity_by_holding,
                    matured_principal_by_holding,
                    price_history_by_symbol,
                ),
                axis=1,
            )
            eligible = eligible[eligible["allocation_weight"] > 0].copy()
        if eligible.empty:
            weighted_return_rate = pd.NA
        else:
            total_weight = float(eligible["allocation_weight"].sum())
            weighted_return_rate = (
                float(
                    (
                        eligible["allocation_weight"]
                        * eligible["expected_return_rate"]
                    ).sum()
                )
                / total_weight
                if total_weight > 0
                else pd.NA
            )

        inflation_rate = inflation_lookup.get(observation_month, pd.NA)
        spread_rate = (
            float(weighted_return_rate) - float(inflation_rate)
            if pd.notna(weighted_return_rate) and pd.notna(inflation_rate)
            else pd.NA
        )
        rows.append(
            {
                "observation_month": observation_month,
                "month_end": month_end,
                "month_label": month_end.strftime("%Y %b"),
                "inflation_rate": inflation_rate,
                "weighted_return_rate": weighted_return_rate,
                "spread_rate": spread_rate,
            }
        )

    return pd.DataFrame(rows)


def filter_return_vs_inflation_rows(
    rows: pd.DataFrame,
    window_label: str,
) -> pd.DataFrame:
    if rows.empty or window_label == "All Time":
        return rows

    days_lookup = {
        "6 Months": 183,
        "1 Year": 365,
        "2 Years": 730,
        "3 Years": 1095,
    }
    lookback_days = days_lookup.get(window_label)
    if lookback_days is None:
        return rows

    cutoff = pd.Timestamp(current_local_datetime().date()) - pd.Timedelta(days=lookback_days)
    return rows[rows["month_end"] >= cutoff].copy()


def build_return_vs_inflation_rows_from_snapshots(
    snapshots: pd.DataFrame,
    inflation: pd.DataFrame,
) -> pd.DataFrame:
    if snapshots.empty:
        return pd.DataFrame()

    snapshot_rows = snapshots.copy()
    snapshot_rows["snapshot_month"] = pd.to_datetime(
        snapshot_rows["snapshot_month"],
        errors="coerce",
    ).dt.to_period("M").dt.to_timestamp()
    snapshot_rows["month_end"] = pd.to_datetime(
        snapshot_rows.get("month_end_date"),
        errors="coerce",
    )
    snapshot_rows["weighted_expected_return_rate"] = pd.to_numeric(
        snapshot_rows.get("weighted_expected_return_rate"),
        errors="coerce",
    )
    snapshot_rows = snapshot_rows.dropna(subset=["snapshot_month"]).copy()
    if snapshot_rows.empty:
        return pd.DataFrame()

    inflation_frame = inflation.copy()
    if not inflation_frame.empty:
        inflation_frame["observation_month"] = pd.to_datetime(
            inflation_frame["observation_month"],
            errors="coerce",
        ).dt.to_period("M").dt.to_timestamp()
        inflation_frame["inflation_rate"] = pd.to_numeric(
            inflation_frame["inflation_rate"],
            errors="coerce",
        )
        inflation_frame = (
            inflation_frame.sort_values(["observation_month", "updated_at", "created_at"])
            .dropna(subset=["observation_month"])
            .drop_duplicates(subset=["observation_month"], keep="last")
        )
    inflation_lookup = (
        inflation_frame.set_index("observation_month")["inflation_rate"].to_dict()
        if not inflation_frame.empty
        else {}
    )

    rows: list[dict[str, Any]] = []
    for row in snapshot_rows.sort_values("snapshot_month").itertuples():
        inflation_rate = inflation_lookup.get(row.snapshot_month, pd.NA)
        weighted_return_rate = row.weighted_expected_return_rate
        spread_rate = (
            float(weighted_return_rate) - float(inflation_rate)
            if pd.notna(weighted_return_rate) and pd.notna(inflation_rate)
            else pd.NA
        )
        month_end_value = (
            row.month_end
            if row.month_end is not None and not pd.isna(row.month_end)
            else row.snapshot_month + pd.offsets.MonthEnd(0)
        )
        rows.append(
            {
                "observation_month": row.snapshot_month,
                "month_end": month_end_value,
                "month_label": month_end_value.strftime("%Y %b"),
                "inflation_rate": inflation_rate,
                "weighted_return_rate": weighted_return_rate,
                "spread_rate": spread_rate,
            }
        )
    return pd.DataFrame(rows)


def month_range_for_history(
    holdings: pd.DataFrame,
    transactions: pd.DataFrame,
) -> pd.DatetimeIndex:
    start_candidates: list[pd.Timestamp] = []
    if "start_date" in holdings:
        start_candidates.extend(
            [
                pd.to_datetime(value).to_period("M").to_timestamp()
                for value in holdings["start_date"].dropna().tolist()
            ]
        )
    if not transactions.empty and "transaction_date" in transactions:
        normalized_dates = pd.to_datetime(
            transactions["transaction_date"],
            errors="coerce",
        ).dropna()
        if not normalized_dates.empty:
            start_candidates.append(normalized_dates.min().to_period("M").to_timestamp())
    if not start_candidates:
        return pd.DatetimeIndex([])

    start_month = min(start_candidates)
    end_month = pd.Timestamp(current_local_datetime().date()).to_period("M").to_timestamp()
    return pd.date_range(start=start_month, end=end_month, freq="MS")


def trend_line_values(values: list[float]) -> tuple[list[float], float, float] | None:
    if len(values) < 2:
        return None

    x_values = list(range(len(values)))
    count = float(len(values))
    x_mean = sum(x_values) / count
    y_mean = sum(values) / count
    denominator = sum((x - x_mean) ** 2 for x in x_values)
    if denominator == 0:
        return None

    numerator = sum(
        (x - x_mean) * (y - y_mean)
        for x, y in zip(x_values, values)
    )
    slope = numerator / denominator
    intercept = y_mean - slope * x_mean
    trend_values = [slope * x + intercept for x in x_values]
    return trend_values, slope, intercept


def build_net_worth_rows(
    holdings: pd.DataFrame,
    transactions: pd.DataFrame,
    price_history_by_symbol: dict[str, pd.DataFrame],
) -> pd.DataFrame:
    if holdings.empty:
        return pd.DataFrame()

    month_range = month_range_for_history(holdings, transactions)
    if month_range.empty:
        return pd.DataFrame()

    frame = holdings.copy()
    for column in ["start_date", "closed_on", "maturity_date", "principal_amount"]:
        if column in frame:
            frame[column] = pd.to_datetime(frame[column], errors="coerce") if column in {"start_date", "closed_on", "maturity_date"} else pd.to_numeric(frame[column], errors="coerce")

    principal_lookup_by_holding = (
        pd.to_numeric(frame.get("principal_amount"), errors="coerce")
        if "principal_amount" in frame
        else pd.Series(dtype="float64")
    )
    if not principal_lookup_by_holding.empty and "id" in frame:
        principal_lookup_by_holding.index = pd.to_numeric(frame["id"], errors="coerce")
        principal_lookup_by_holding = principal_lookup_by_holding.dropna()

    normalized_transactions = transactions.copy()
    if not normalized_transactions.empty and "transaction_date" in normalized_transactions:
        normalized_transactions["transaction_date"] = pd.to_datetime(
            normalized_transactions["transaction_date"],
            errors="coerce",
        )
    all_transaction_holding_ids = (
        set(
            pd.to_numeric(
                normalized_transactions.get("holding_id"),
                errors="coerce",
            ).dropna().astype(int).tolist()
        )
        if "holding_id" in normalized_transactions
        else set()
    )

    rows: list[dict[str, Any]] = []
    for observation_month in month_range:
        month_end = observation_month + pd.offsets.MonthEnd(0)
        eligible = frame.copy()
        if "start_date" in eligible:
            eligible = eligible[
                eligible["start_date"].isna() | (eligible["start_date"] <= month_end)
            ]
        if "closed_on" in eligible:
            eligible = eligible[
                eligible["closed_on"].isna() | (eligible["closed_on"] >= month_end)
            ]

        transactions_to_month = normalized_transactions[
            normalized_transactions["transaction_date"] <= month_end
        ].copy() if not normalized_transactions.empty else pd.DataFrame()
        active_holding_ids = (
            set(
                pd.to_numeric(
                    transactions_to_month.get("holding_id"),
                    errors="coerce",
                ).dropna().astype(int).tolist()
            )
            if "holding_id" in transactions_to_month
            else set()
        )
        if "id" in eligible:
            eligible["holding_id_int"] = pd.to_numeric(
                eligible["id"],
                errors="coerce",
            ).astype("Int64")
            eligible["has_transaction_history"] = eligible["holding_id_int"].apply(
                lambda value: pd.notna(value) and int(value) in all_transaction_holding_ids
            )
            eligible["is_active_by_month_end"] = eligible["holding_id_int"].apply(
                lambda value: pd.notna(value) and int(value) in active_holding_ids
            )
            eligible = eligible[
                eligible["is_active_by_month_end"]
                | ~eligible["has_transaction_history"]
            ].copy()

        book_value_by_holding = holding_book_values(
            transactions_to_month,
            principal_lookup_by_holding,
        )
        quantity_by_holding = signed_holding_quantities(transactions_to_month)
        matured_principal_by_holding = matured_principal_values(
            transactions_to_month,
            principal_lookup_by_holding,
        )
        eligible["month_end_value"] = eligible.apply(
            lambda row: month_end_holding_value_from_row(
                row,
                month_end,
                book_value_by_holding,
                principal_lookup_by_holding,
                quantity_by_holding,
                matured_principal_by_holding,
                price_history_by_symbol,
            ),
            axis=1,
        )
        total_value = float(pd.to_numeric(eligible["month_end_value"], errors="coerce").fillna(0).sum())
        rows.append(
            {
                "observation_month": observation_month,
                "month_end": month_end,
                "month_label": month_end.strftime("%Y %b"),
                "net_worth": total_value,
            }
        )

    result = pd.DataFrame(rows)
    if result.empty:
        return result
    trend_result = trend_line_values(result["net_worth"].tolist())
    if trend_result is not None:
        trend_values, slope, intercept = trend_result
        result["trend_value"] = trend_values
        result.attrs["trend_equation"] = f"y = {slope:,.1f}x + {intercept:,.1f}"
    return result


def build_live_net_worth_row(accounts: pd.DataFrame) -> pd.DataFrame:
    if accounts.empty or "current_balance" not in accounts:
        return pd.DataFrame()

    live_date = pd.Timestamp(current_local_datetime().date())
    live_value = float(
        pd.to_numeric(accounts_included_in_global_aggregates(accounts).get("current_balance"), errors="coerce").fillna(0).sum()
    )
    return pd.DataFrame(
        [
            {
                "observation_month": live_date.to_period("M").to_timestamp(),
                "month_end": live_date,
                "month_label": f"{live_date.strftime('%Y-%m-%d')} Live",
                "net_worth": live_value,
                "is_live": True,
            }
        ]
    )


def build_live_investment_income_row(
    holdings: pd.DataFrame,
    transactions: pd.DataFrame,
) -> pd.DataFrame:
    """Create the current-month counterpart to a monthly income snapshot."""
    eligible = ensure_principal_value_column(active_detail_rows(holdings))
    if eligible.empty:
        return pd.DataFrame()

    eligible["current_value"] = pd.to_numeric(
        eligible.get("current_value"), errors="coerce"
    ).fillna(0)
    fallback_principal = pd.to_numeric(
        eligible.get("principal_value"), errors="coerce"
    ).fillna(0)
    principal_adjustments = holding_principal_adjustments(transactions)
    principal_values = eligible["id"].map(principal_adjustments)
    principal_values = pd.to_numeric(principal_values, errors="coerce").where(
        principal_values.notna(), fallback_principal
    )
    current_date = pd.Timestamp(current_local_datetime().date())
    net_worth = float(eligible["current_value"].sum())
    principal_value = float(principal_values.fillna(0).sum())
    return pd.DataFrame(
        [
            {
                "month_end": current_date,
                "month_label": f"{current_date.strftime('%Y-%m-%d')} Live",
                "net_worth": net_worth,
                "principal_value": principal_value,
                "is_live": True,
            }
        ]
    )


def investment_income_rows_from_snapshots(snapshots: pd.DataFrame) -> pd.DataFrame:
    """Calculate cumulative investment income solely from stored snapshots."""
    if snapshots.empty:
        return pd.DataFrame()

    rows = snapshots.copy()
    rows["month_end"] = pd.to_datetime(rows.get("month_end_date"), errors="coerce")
    rows["net_worth"] = pd.to_numeric(rows.get("net_worth"), errors="coerce")
    rows["principal_value"] = pd.to_numeric(
        rows.get("principal_value"), errors="coerce"
    )
    rows = rows.dropna(subset=["month_end", "net_worth", "principal_value"])
    if rows.empty:
        return rows

    rows = rows.sort_values("month_end").drop_duplicates("month_end", keep="last")
    rows["investment_income"] = rows["net_worth"] - rows["principal_value"]
    rows["monthly_income_change"] = rows["investment_income"].diff()
    rows["month_label"] = rows["month_end"].dt.strftime("%Y %b")
    rows["is_live"] = False
    return rows.reset_index(drop=True)


def build_account_income_row(accounts: pd.DataFrame, transactions: pd.DataFrame) -> pd.DataFrame:
    """Account wealth less external net funding; trades are internal movements."""
    real = accounts[~accounts.get("is_paper_trading", pd.Series(False, index=accounts.index)).fillna(False)].copy()
    if real.empty:
        return pd.DataFrame()
    tx = transactions.copy()
    principal = 0.0
    if not tx.empty:
        amount = pd.to_numeric(tx["cash_amount"], errors="coerce")
        quantity = pd.to_numeric(tx["quantity"], errors="coerce")
        price = pd.to_numeric(tx["price"], errors="coerce")
        amount = amount.fillna(quantity * price).fillna(price).fillna(quantity)
        amount = amount.fillna(pd.to_numeric(tx["principal_amount"], errors="coerce").fillna(0) + pd.to_numeric(tx["interest_amount"], errors="coerce").fillna(0))
        tx["amount"] = amount
        by_id = tx.set_index("id")
        children, sources = set(), set()
        for row in tx.itertuples():
            source_id = row.source_transaction_id
            if pd.notna(source_id) and source_id in by_id.index and by_id.loc[source_id, "account_id"] == row.account_id:
                children.add(row.id)
                sources.add(source_id)
        for row in tx[tx["account_id"].isin(real["id"])].itertuples():
            if row.transaction_type == "deposit" or (row.transaction_type == "transfer_in" and row.id not in children):
                principal += row.amount
            elif row.transaction_type == "withdrawal" or (row.transaction_type == "transfer_out" and row.id not in sources):
                principal -= row.amount
    today = pd.Timestamp(datetime.now(VANCOUVER_TZ).date())
    return pd.DataFrame([{
        "month_end": today, "month_label": f"{today.strftime('%Y-%m-%d')} Live",
        "net_worth": float(pd.to_numeric(real["current_balance"], errors="coerce").fillna(0).sum()),
        "principal_value": principal, "is_live": True,
    }])


def holdings_overview_label(row: pd.Series | dict[str, Any]) -> str:
    portfolio_name = row.get("portfolio_name")
    asset_name = row.get("asset_name")
    portfolio_label = (
        str(portfolio_name).strip()
        if portfolio_name is not None and not pd.isna(portfolio_name) and str(portfolio_name).strip()
        else "Unknown portfolio"
    )
    asset_label = (
        str(asset_name).strip()
        if asset_name is not None and not pd.isna(asset_name) and str(asset_name).strip()
        else f"Holding {int(row.get('id', 0))}"
    )
    holding_name = row.get("holding_name")
    if holding_name is None or pd.isna(holding_name) or not str(holding_name).strip():
        return f"{portfolio_label} - {asset_label}"
    return f"{portfolio_label} - {asset_label} ({str(holding_name).strip()})"


def holdings_display_name(row: pd.Series | dict[str, Any]) -> str:
    holding_name = row.get("holding_name")
    if holding_name is not None and not pd.isna(holding_name) and str(holding_name).strip():
        return str(holding_name).strip()
    asset_name = row.get("asset_name")
    if asset_name is not None and not pd.isna(asset_name) and str(asset_name).strip():
        return str(asset_name).strip()
    return f"Holding {int(row.get('id', 0))}"


def portfolio_initials(name: Any) -> str:
    if name is None or pd.isna(name) or not str(name).strip():
        return "UP"
    parts = [part for part in str(name).strip().split() if part]
    if not parts:
        return "UP"
    return "".join(part[0].upper() for part in parts)


def principal_growth_axis_name(row: pd.Series | dict[str, Any], view_mode: str) -> str:
    del view_mode
    return holdings_display_name(row)


def holding_principal_adjustments(
    transactions: pd.DataFrame,
) -> pd.Series:
    if transactions.empty:
        return pd.Series(dtype="float64")

    normalized = transactions.copy()
    for column in [
        "holding_id",
        "quantity",
        "price",
        "fees",
        "cash_amount",
        "principal_amount",
        "interest_amount",
    ]:
        if column not in normalized:
            normalized[column] = pd.Series(dtype="float64")
        normalized[column] = pd.to_numeric(normalized[column], errors="coerce")

    normalized["fees"] = normalized["fees"].fillna(0)
    normalized["transaction_amount"] = normalized["cash_amount"]
    no_cash_mask = normalized["transaction_amount"].isna()
    normalized.loc[no_cash_mask, "transaction_amount"] = (
        normalized.loc[no_cash_mask, "quantity"].fillna(0)
        * normalized.loc[no_cash_mask, "price"].fillna(0)
    )
    remaining_mask = normalized["transaction_amount"].isna() | (
        normalized["transaction_amount"] == 0
    )
    normalized.loc[remaining_mask, "transaction_amount"] = normalized.loc[
        remaining_mask, "price"
    ]
    remaining_mask = normalized["transaction_amount"].isna() | (
        normalized["transaction_amount"] == 0
    )
    normalized.loc[remaining_mask, "transaction_amount"] = normalized.loc[
        remaining_mask, "quantity"
    ]
    remaining_mask = normalized["transaction_amount"].isna() | (
        normalized["transaction_amount"] == 0
    )
    normalized.loc[remaining_mask, "transaction_amount"] = (
        normalized.loc[remaining_mask, "principal_amount"].fillna(0)
        + normalized.loc[remaining_mask, "interest_amount"].fillna(0)
    )
    normalized["transaction_amount"] = normalized["transaction_amount"].fillna(0)

    normalized["principal_component"] = 0.0
    buy_mask = normalized["transaction_type"] == "buy"
    sell_mask = normalized["transaction_type"] == "sell"
    deposit_mask = normalized["transaction_type"].isin(["deposit", "transfer_in"])
    withdrawal_mask = normalized["transaction_type"].isin(["withdrawal", "transfer_out"])
    maturity_mask = normalized["transaction_type"] == "maturity"

    normalized.loc[buy_mask, "principal_component"] = (
        normalized.loc[buy_mask, "transaction_amount"] + normalized.loc[buy_mask, "fees"]
    )
    normalized.loc[sell_mask, "principal_component"] = -(
        normalized.loc[sell_mask, "transaction_amount"] + normalized.loc[sell_mask, "fees"]
    )
    normalized.loc[deposit_mask, "principal_component"] = normalized.loc[
        deposit_mask, "transaction_amount"
    ]
    normalized.loc[withdrawal_mask, "principal_component"] = -normalized.loc[
        withdrawal_mask, "transaction_amount"
    ]
    normalized.loc[maturity_mask, "principal_component"] = -normalized.loc[
        maturity_mask, "principal_amount"
    ].fillna(
        normalized.loc[maturity_mask, "transaction_amount"]
        - normalized.loc[maturity_mask, "interest_amount"].fillna(0)
    )

    return normalized.groupby("holding_id")["principal_component"].sum()


def holding_income_adjustments(
    transactions: pd.DataFrame,
) -> pd.Series:
    if transactions.empty:
        return pd.Series(dtype="float64")

    normalized = transactions.copy()
    for column in [
        "holding_id",
        "cash_amount",
        "interest_amount",
        "income_amount",
    ]:
        if column not in normalized:
            normalized[column] = pd.Series(dtype="float64")
        normalized[column] = pd.to_numeric(normalized[column], errors="coerce")

    normalized["income_component"] = normalized["income_amount"]

    dividend_interest_mask = normalized["transaction_type"].isin(["dividend", "interest"])
    normalized.loc[
        dividend_interest_mask & normalized["income_component"].isna(),
        "income_component",
    ] = normalized.loc[
        dividend_interest_mask & normalized["income_component"].isna(),
        "cash_amount",
    ]

    maturity_mask = normalized["transaction_type"] == "maturity"
    normalized.loc[
        maturity_mask & normalized["income_component"].isna(),
        "income_component",
    ] = normalized.loc[
        maturity_mask & normalized["income_component"].isna(),
        "interest_amount",
    ]

    normalized["income_component"] = normalized["income_component"].fillna(0)
    return normalized.groupby("holding_id")["income_component"].sum()


def savings_return_summary(
    current_value: Any,
    transactions: pd.DataFrame,
    holding_id: int | None = None,
) -> dict[str, float | None]:
    """Summarize a savings holding without counting an interest row twice."""
    relevant_transactions = transactions.copy()
    if holding_id is not None and "holding_id" in relevant_transactions:
        relevant_transactions = relevant_transactions[
            pd.to_numeric(relevant_transactions["holding_id"], errors="coerce")
            == holding_id
        ].copy()

    principal_adjustments = holding_principal_adjustments(relevant_transactions)
    income_adjustments = holding_income_adjustments(relevant_transactions)
    principal_value = (
        float(principal_adjustments.sum()) if not principal_adjustments.empty else None
    )
    interest_earned = (
        float(income_adjustments.sum()) if not income_adjustments.empty else 0.0
    )
    balance = pd.to_numeric(current_value, errors="coerce")
    balance_value = float(balance) if pd.notna(balance) else None
    total_return = (
        balance_value - principal_value
        if balance_value is not None and principal_value is not None
        else interest_earned
    )
    return {
        "principal_value": principal_value,
        "current_balance": balance_value,
        "interest_earned": interest_earned,
        "total_return": total_return,
        "total_return_rate": (
            total_return / principal_value
            if total_return is not None and principal_value not in (None, 0)
            else None
        ),
    }


def active_holdings_overview_rows(
    holding_values: pd.DataFrame,
    transactions: pd.DataFrame | None = None,
) -> pd.DataFrame:
    active_holdings = ensure_principal_value_column(active_detail_rows(holding_values))
    if active_holdings.empty:
        return active_holdings

    for column in ["principal_value", "current_value", "expected_return_rate"]:
        if column not in active_holdings:
            active_holdings[column] = 0
        active_holdings[column] = pd.to_numeric(
            active_holdings[column],
            errors="coerce",
        )
    active_holdings["principal_value"] = active_holdings["principal_value"].fillna(0)
    active_holdings["accumulated_income_amount"] = 0.0
    if transactions is not None and not transactions.empty:
        adjusted_principal = holding_principal_adjustments(transactions)
        adjusted_income = holding_income_adjustments(transactions)
        active_holdings["principal_value"] = (
            active_holdings["id"]
            .map(adjusted_principal)
            .fillna(active_holdings["principal_value"])
        )
        active_holdings["accumulated_income_amount"] = (
            active_holdings["id"].map(adjusted_income).fillna(0)
        )
    active_holdings["current_value"] = active_holdings["current_value"].fillna(0)
    active_holdings["growth_value"] = (
        active_holdings["current_value"]
        - active_holdings["principal_value"]
    )
    # Savings and other book-value holdings already contain posted interest in
    # current_value. Market-price holdings do not, so only those need their
    # paid distributions added for a total-return growth display.
    market_price_holdings = active_holdings.get(
        "valuation_method", pd.Series("", index=active_holdings.index)
    ).eq("market_price")
    active_holdings.loc[market_price_holdings, "growth_value"] += (
        active_holdings.loc[market_price_holdings, "accumulated_income_amount"]
    )
    active_holdings["holding_label"] = active_holdings.apply(
        holdings_overview_label,
        axis=1,
    )
    return sort_by_available_columns(
        active_holdings,
        ["portfolio_name", "display_order", "asset_name", "holding_name", "id"],
    ).reset_index(drop=True)


def add_allocation_value(holdings: pd.DataFrame) -> pd.DataFrame:
    frame = ensure_principal_value_column(holdings)
    value_columns = [
        "current_value",
        "expected_maturity_value",
        "maturity_value",
        "principal_amount",
        "principal_value",
        "book_value",
    ]
    for column in value_columns:
        if column not in frame:
            frame[column] = 0
        frame[column] = pd.to_numeric(frame[column], errors="coerce").fillna(0)

    frame["allocation_value"] = 0.0
    for column in value_columns:
        frame["allocation_value"] = frame["allocation_value"].where(
            frame["allocation_value"] > 0,
            frame[column],
        )
    return frame


def signed_holding_quantities(
    transactions: pd.DataFrame,
) -> pd.Series:
    if transactions.empty:
        return pd.Series(dtype="float64")

    normalized = transactions.copy()
    if "holding_id" not in normalized:
        normalized["holding_id"] = pd.Series(dtype="float64")
    if "quantity" not in normalized:
        normalized["quantity"] = pd.Series(dtype="float64")
    normalized["holding_id"] = pd.to_numeric(normalized["holding_id"], errors="coerce")
    normalized["quantity"] = pd.to_numeric(normalized["quantity"], errors="coerce").fillna(0)
    normalized = normalized[normalized["holding_id"].notna()].copy()
    if normalized.empty:
        return pd.Series(dtype="float64")

    normalized = normalized[normalized["transaction_type"].isin(["buy", "sell"])].copy()
    if normalized.empty:
        return pd.Series(dtype="float64")

    normalized["signed_quantity"] = normalized["quantity"].where(
        normalized["transaction_type"] == "buy",
        -normalized["quantity"],
    )
    return normalized.groupby("holding_id")["signed_quantity"].sum()


def normalize_transaction_amounts(
    transactions: pd.DataFrame,
    holding_principal_lookup: pd.Series | None = None,
) -> pd.DataFrame:
    if transactions.empty:
        return transactions.copy()

    normalized = transactions.copy()
    for column in [
        "holding_id",
        "account_id",
        "quantity",
        "price",
        "fees",
        "cash_amount",
        "principal_amount",
        "interest_amount",
        "income_amount",
    ]:
        if column not in normalized:
            normalized[column] = pd.Series(dtype="float64")
        normalized[column] = pd.to_numeric(normalized[column], errors="coerce")
    if "transaction_date" in normalized:
        normalized["transaction_date"] = pd.to_datetime(
            normalized["transaction_date"],
            errors="coerce",
        )

    normalized["fees"] = normalized["fees"].fillna(0)
    normalized["transaction_amount"] = normalized["cash_amount"]
    no_cash_mask = normalized["transaction_amount"].isna()
    normalized.loc[no_cash_mask, "transaction_amount"] = (
        normalized.loc[no_cash_mask, "quantity"].fillna(0)
        * normalized.loc[no_cash_mask, "price"].fillna(0)
    )
    remaining_mask = normalized["transaction_amount"].isna() | (
        normalized["transaction_amount"] == 0
    )
    normalized.loc[remaining_mask, "transaction_amount"] = normalized.loc[
        remaining_mask, "price"
    ]
    remaining_mask = normalized["transaction_amount"].isna() | (
        normalized["transaction_amount"] == 0
    )
    normalized.loc[remaining_mask, "transaction_amount"] = normalized.loc[
        remaining_mask, "quantity"
    ]
    remaining_mask = normalized["transaction_amount"].isna() | (
        normalized["transaction_amount"] == 0
    )
    normalized.loc[remaining_mask, "transaction_amount"] = (
        normalized.loc[remaining_mask, "principal_amount"].fillna(0)
        + normalized.loc[remaining_mask, "interest_amount"].fillna(0)
    )
    normalized["transaction_amount"] = normalized["transaction_amount"].fillna(0)

    if holding_principal_lookup is None:
        holding_principal_lookup = pd.Series(dtype="float64")
    normalized["holding_principal_value"] = normalized["holding_id"].map(
        holding_principal_lookup
    )
    normalized["holding_principal_value"] = pd.to_numeric(
        normalized["holding_principal_value"],
        errors="coerce",
    )
    return normalized


def holding_book_values(
    transactions: pd.DataFrame,
    holding_principal_lookup: pd.Series | None = None,
) -> pd.Series:
    if transactions.empty:
        return pd.Series(dtype="float64")

    normalized = normalize_transaction_amounts(transactions, holding_principal_lookup)
    normalized["book_value_component"] = 0.0

    normalized.loc[normalized["transaction_type"] == "buy", "book_value_component"] = (
        normalized.loc[normalized["transaction_type"] == "buy", "transaction_amount"]
        + normalized.loc[normalized["transaction_type"] == "buy", "fees"]
    )
    normalized.loc[normalized["transaction_type"] == "sell", "book_value_component"] = -(
        normalized.loc[normalized["transaction_type"] == "sell", "transaction_amount"]
        + normalized.loc[normalized["transaction_type"] == "sell", "fees"]
    )

    positive_cash_types = ["deposit", "transfer_in", "interest", "dividend"]
    normalized.loc[
        normalized["transaction_type"].isin(positive_cash_types),
        "book_value_component",
    ] = normalized.loc[
        normalized["transaction_type"].isin(positive_cash_types),
        "transaction_amount",
    ]

    negative_cash_types = ["withdrawal", "transfer_out"]
    normalized.loc[
        normalized["transaction_type"].isin(negative_cash_types),
        "book_value_component",
    ] = -normalized.loc[
        normalized["transaction_type"].isin(negative_cash_types),
        "transaction_amount",
    ]

    maturity_mask = normalized["transaction_type"] == "maturity"
    normalized.loc[maturity_mask, "maturity_principal_component"] = normalized.loc[
        maturity_mask, "principal_amount"
    ]
    missing_maturity_principal_mask = (
        maturity_mask
        & normalized["maturity_principal_component"].isna()
    )
    normalized.loc[
        missing_maturity_principal_mask,
        "maturity_principal_component",
    ] = normalized.loc[
        missing_maturity_principal_mask,
        "holding_principal_value",
    ]
    missing_maturity_principal_mask = (
        maturity_mask
        & normalized["maturity_principal_component"].isna()
    )
    normalized.loc[
        missing_maturity_principal_mask,
        "maturity_principal_component",
    ] = (
        normalized.loc[missing_maturity_principal_mask, "transaction_amount"]
        - normalized.loc[missing_maturity_principal_mask, "interest_amount"].fillna(0)
    )
    missing_maturity_principal_mask = (
        maturity_mask
        & normalized["maturity_principal_component"].isna()
    )
    normalized.loc[
        missing_maturity_principal_mask,
        "maturity_principal_component",
    ] = normalized.loc[
        missing_maturity_principal_mask,
        "transaction_amount",
    ]
    normalized.loc[maturity_mask, "book_value_component"] = -normalized.loc[
        maturity_mask, "maturity_principal_component"
    ].fillna(0)

    normalized = normalized[normalized["holding_id"].notna()].copy()
    if normalized.empty:
        return pd.Series(dtype="float64")
    return normalized.groupby("holding_id")["book_value_component"].sum()


def matured_principal_values(
    transactions: pd.DataFrame,
    holding_principal_lookup: pd.Series | None = None,
) -> pd.Series:
    if transactions.empty:
        return pd.Series(dtype="float64")

    normalized = normalize_transaction_amounts(transactions, holding_principal_lookup)
    maturity_rows = normalized[normalized["transaction_type"] == "maturity"].copy()
    if maturity_rows.empty:
        return pd.Series(dtype="float64")

    maturity_rows["maturity_principal_component"] = maturity_rows["principal_amount"]
    missing_mask = maturity_rows["maturity_principal_component"].isna()
    maturity_rows.loc[missing_mask, "maturity_principal_component"] = maturity_rows.loc[
        missing_mask,
        "holding_principal_value",
    ]
    missing_mask = maturity_rows["maturity_principal_component"].isna()
    maturity_rows.loc[missing_mask, "maturity_principal_component"] = (
        maturity_rows.loc[missing_mask, "transaction_amount"]
        - maturity_rows.loc[missing_mask, "interest_amount"].fillna(0)
    )
    missing_mask = maturity_rows["maturity_principal_component"].isna()
    maturity_rows.loc[missing_mask, "maturity_principal_component"] = maturity_rows.loc[
        missing_mask,
        "transaction_amount",
    ]
    maturity_rows = maturity_rows[maturity_rows["holding_id"].notna()].copy()
    if maturity_rows.empty:
        return pd.Series(dtype="float64")
    return maturity_rows.groupby("holding_id")["maturity_principal_component"].sum()


def holding_accrued_interest_by_month_end(
    row: pd.Series,
    month_end: pd.Timestamp,
    principal_value: float,
    matured_principal: float,
) -> float:
    if not bool(row.get("auto_accrue_interest", False)):
        return 0.0
    interest_rate = row.get("interest_rate")
    start_date = row.get("start_date")
    if (
        interest_rate is None
        or pd.isna(interest_rate)
        or start_date is None
        or pd.isna(start_date)
        or principal_value <= 0
        or matured_principal > 0
    ):
        return 0.0

    start_timestamp = pd.Timestamp(start_date)
    closed_on = row.get("closed_on")
    maturity_date = row.get("maturity_date")
    end_candidates = [month_end]
    if closed_on is not None and not pd.isna(closed_on):
        end_candidates.append(pd.Timestamp(closed_on))
    if maturity_date is not None and not pd.isna(maturity_date):
        end_candidates.append(pd.Timestamp(maturity_date))
    accrual_end = min(end_candidates)
    accrued_days = max((accrual_end.normalize() - start_timestamp.normalize()).days, 0)
    if accrued_days <= 0:
        return 0.0

    if str(row.get("interest_rate_type") or "simple") == "compound":
        frequency = str(row.get("compounding_frequency") or "annual")
        periods_per_year = {
            "daily": 365.0,
            "monthly": 12.0,
            "quarterly": 4.0,
            "semiannual": 2.0,
            "annual": 1.0,
        }.get(frequency, 1.0)
        return float(
            principal_value
            * (
                (
                    1 + (float(interest_rate) / 100.0) / periods_per_year
                ) ** (periods_per_year * (accrued_days / 365.0))
                - 1
            )
        )

    return float(
        principal_value
        * (float(interest_rate) / 100.0)
        * (accrued_days / 365.0)
    )


def latest_price_on_or_before(
    symbol: str,
    month_end: pd.Timestamp,
    price_history_by_symbol: dict[str, pd.DataFrame],
) -> float | None:
    symbol_prices = price_history_by_symbol.get(symbol)
    if symbol_prices is None or symbol_prices.empty:
        return None
    eligible_prices = symbol_prices[symbol_prices["price_date"] <= month_end]
    if eligible_prices.empty:
        return None
    latest_close = eligible_prices.iloc[-1].get("close")
    if latest_close is None or pd.isna(latest_close):
        return None
    return float(latest_close)


def month_end_holding_value_from_row(
    row: pd.Series,
    month_end: pd.Timestamp,
    book_value_by_holding: pd.Series,
    principal_lookup_by_holding: pd.Series,
    quantity_by_holding: pd.Series,
    matured_principal_by_holding: pd.Series,
    price_history_by_symbol: dict[str, pd.DataFrame],
) -> float:
    holding_id = row.get("id")
    holding_key = (
        float(holding_id)
        if holding_id is not None and not pd.isna(holding_id)
        else None
    )
    book_value = (
        float(book_value_by_holding.get(holding_key, 0.0))
        if holding_key is not None
        else 0.0
    )
    row_principal_amount = row.get("principal_amount")
    if row_principal_amount is not None and not pd.isna(row_principal_amount):
        principal_value = float(row_principal_amount)
    elif holding_key is not None:
        principal_value = float(principal_lookup_by_holding.get(holding_key, 0.0))
    else:
        principal_value = 0.0
    matured_principal = (
        float(matured_principal_by_holding.get(holding_key, 0.0))
        if holding_key is not None
        else 0.0
    )
    accrued_interest = holding_accrued_interest_by_month_end(
        row,
        month_end,
        principal_value,
        matured_principal,
    )

    closed_on = row.get("closed_on")
    if closed_on is not None and not pd.isna(closed_on) and pd.Timestamp(closed_on) <= month_end:
        return 0.0
    if matured_principal > 0:
        return 0.0

    asset_type = str(row.get("asset_type") or "")
    valuation_method = str(row.get("valuation_method") or "")
    maturity_date = row.get("maturity_date")
    maturity_value = row.get("maturity_value")
    if asset_type in {"gic", "redeemable_gic"} or valuation_method == "maturity_value":
        if (
            maturity_date is not None
            and not pd.isna(maturity_date)
            and month_end.normalize() >= pd.Timestamp(maturity_date).normalize()
            and maturity_value is not None
            and not pd.isna(maturity_value)
        ):
            return float(maturity_value)
        return float(max(book_value, 0.0) + accrued_interest)

    if valuation_method == "market_price":
        symbol = row.get("market_symbol")
        symbol_key = str(symbol).strip() if symbol is not None and not pd.isna(symbol) else ""
        if holding_key is not None and symbol_key:
            quantity = quantity_by_holding.get(holding_key, pd.NA)
            if pd.notna(quantity) and float(quantity) == 0:
                return 0.0
            latest_close = latest_price_on_or_before(
                symbol_key,
                month_end,
                price_history_by_symbol,
            )
            if pd.notna(quantity) and latest_close is not None:
                market_value = float(quantity) * latest_close
                return market_value
        if book_value != 0:
            return float(book_value)
        if principal_value != 0:
            return float(principal_value)
        return 0.0

    return float(book_value)


def month_end_weight_from_row(
    row: pd.Series,
    month_end: pd.Timestamp,
    book_value_by_holding: pd.Series,
    principal_lookup_by_holding: pd.Series,
    quantity_by_holding: pd.Series,
    matured_principal_by_holding: pd.Series,
    price_history_by_symbol: dict[str, pd.DataFrame],
) -> float:
    asset_type = str(row.get("asset_type") or "")
    interest_rate_type = str(row.get("interest_rate_type") or "simple")
    if asset_type == "redeemable_gic" and interest_rate_type == "simple":
        holding_id = row.get("id")
        if holding_id is not None and not pd.isna(holding_id):
            holding_key = float(holding_id)
            principal_value = principal_lookup_by_holding.get(holding_key, pd.NA)
            if pd.notna(principal_value) and float(principal_value) > 0:
                return abs(float(principal_value))
        row_principal = row.get("principal_amount")
        if row_principal is not None and not pd.isna(row_principal) and float(row_principal) > 0:
            return abs(float(row_principal))

    return abs(
        month_end_holding_value_from_row(
            row,
            month_end,
            book_value_by_holding,
            principal_lookup_by_holding,
            quantity_by_holding,
            matured_principal_by_holding,
            price_history_by_symbol,
        )
    )


def investment_triangle_weighted_scores(holdings: pd.DataFrame) -> pd.DataFrame:
    metrics = [
        ("risk_score", "Risk"),
        ("liquidity_score", "Liquidity"),
        ("return_score", "Return"),
    ]
    rows: list[dict[str, float | str | int]] = []
    for index, (column, label) in enumerate(metrics):
        scored = holdings[
            holdings["allocation_value"].gt(0) & holdings[column].notna()
        ].copy()
        total_weight = float(scored["allocation_value"].sum()) if not scored.empty else 0.0
        weighted_score = (
            float((scored["allocation_value"] * scored[column]).sum()) / total_weight
            if total_weight > 0
            else 0.0
        )
        coverage_weight = total_weight
        coverage_pct = (
            total_weight / float(holdings["allocation_value"].sum())
            if not holdings.empty and float(holdings["allocation_value"].sum()) > 0
            else 0.0
        )
        rows.append(
            {
                "axis": label,
                "score": weighted_score,
                "sort_order": index,
                "coverage_weight": coverage_weight,
                "coverage_pct": coverage_pct,
            }
        )
    return pd.DataFrame(rows)


def portfolio_triangle_comparison_data(
    portfolios: pd.DataFrame,
    holdings: pd.DataFrame,
    preference_targets: pd.DataFrame,
) -> list[dict[str, Any]]:
    """Prepare one independent radar per supplied portfolio, including unfunded plans.

    Callers supply visible portfolios. Keep their order and paper portfolios;
    this is a comparison, not a global financial aggregate. Current scores use
    active, unarchived holdings with positive allocation values and existing
    per-axis value weighting. Missing-score axes are omitted, not scored zero.
    Targets are saved portfolio preference scores, independent of funding.
    """
    cards = []
    for _, portfolio in portfolios.iterrows():
        current = pd.DataFrame(columns=["axis", "score"])
        scoped = pd.DataFrame()
        if not holdings.empty:
            scoped = select_load_active_portfolio_holdings_with_allocation_portfolio_holdings(
                holdings, portfolio
            )
        if not scoped.empty:
            scoped = add_allocation_value(scoped)
            scoped = scoped[scoped["allocation_value"] > 0].copy()
        if not scoped.empty:
            for column in ["risk_score", "liquidity_score", "return_score"]:
                scoped[column] = pd.to_numeric(
                    scoped.get(column, pd.Series(index=scoped.index, dtype=float)), errors="coerce"
                )
            current = investment_triangle_weighted_scores(scoped)
            current = current[current["coverage_weight"] > 0].copy()
        targets = pd.DataFrame()
        if not preference_targets.empty:
            targets = preference_targets[
                pd.to_numeric(preference_targets["portfolio_id"], errors="coerce") == int(portfolio["id"])
            ]
        cards.append({
            "name": str(portfolio["name"]),
            "current_scores": current,
            "target_scores": investment_triangle_target_scores(targets.iloc[0] if not targets.empty else None),
            "has_holdings": not scoped.empty,
        })
    return cards


def investment_triangle_target_scores(target_row: pd.Series | None) -> pd.DataFrame:
    if target_row is None:
        return pd.DataFrame(columns=["axis", "score", "sort_order"])
    rows = [
        ("Risk", target_row.get("target_risk_score")),
        ("Liquidity", target_row.get("target_liquidity_score")),
        ("Return", target_row.get("target_return_score")),
    ]
    return pd.DataFrame(
        [
            {
                "axis": axis,
                "score": float(value),
                "sort_order": index,
            }
            for index, (axis, value) in enumerate(rows)
            if value is not None and not pd.isna(value)
        ]
    )


def investment_triangle_distribution(
    holdings: pd.DataFrame,
    score_column: str,
    label: str,
) -> pd.DataFrame:
    frame = holdings[
        holdings["allocation_value"].gt(0) & holdings[score_column].notna()
    ].copy()
    if frame.empty:
        return pd.DataFrame(
            {
                "bucket": list(range(11)),
                "allocation_value": [0.0] * 11,
                "score_type": [label] * 11,
            }
        )

    frame["bucket"] = frame[score_column].round().clip(0, 10).astype(int)
    distribution = (
        frame.groupby("bucket", as_index=False)["allocation_value"]
        .sum()
        .sort_values("bucket")
    )
    distribution = distribution.set_index("bucket").reindex(range(11), fill_value=0.0).reset_index()
    distribution["score_type"] = label
    return distribution


def build_investment_triangle_detail_rows(
    holdings: pd.DataFrame,
    include_portfolio_name: bool,
) -> pd.DataFrame:
    detail_rows = holdings[
        holdings[["risk_score", "liquidity_score", "return_score"]].notna().any(axis=1)
    ].copy()
    if detail_rows.empty:
        return detail_rows

    if include_portfolio_name:
        detail_rows["holding_label"] = detail_rows.apply(
            lambda row: (
                str(row.get("portfolio_name")).strip()
                if pd.notna(row.get("portfolio_name")) and str(row.get("portfolio_name")).strip()
                else "Unknown portfolio"
            )
            + " - "
            + (
                str(row.get("holding_name")).strip()
                if pd.notna(row.get("holding_name")) and str(row.get("holding_name")).strip()
                else (
                    str(row.get("asset_name")).strip()
                    if pd.notna(row.get("asset_name")) and str(row.get("asset_name")).strip()
                    else f"Holding {int(row['id'])}"
                )
            ),
            axis=1,
        )
    else:
        detail_rows["holding_label"] = detail_rows.apply(
            lambda row: (
                str(row.get("holding_name")).strip()
                if pd.notna(row.get("holding_name")) and str(row.get("holding_name")).strip()
                else (
                    str(row.get("asset_name")).strip()
                    if pd.notna(row.get("asset_name")) and str(row.get("asset_name")).strip()
                    else f"Holding {int(row['id'])}"
                )
            ),
            axis=1,
        )

    return detail_rows.sort_values(
        ["allocation_value", "holding_label"],
        ascending=[False, True],
        na_position="last",
    )


def unique_non_null_values(frame: pd.DataFrame, column: str) -> list[Any]:
    if frame.empty or column not in frame:
        return []
    values: list[Any] = []
    for value in frame[column].tolist():
        if value is None or pd.isna(value):
            continue
        if value not in values:
            values.append(value)
    return values


def aggregate_asset_interest_label(holding_rows: pd.DataFrame) -> str:
    if holding_rows.empty or "interest_rate" not in holding_rows:
        return "Not available"

    eligible = active_detail_rows(holding_rows)
    if "closed_on" in eligible:
        eligible = eligible[eligible["closed_on"].isna()]
    if "matured_principal" in eligible:
        eligible = eligible[
            pd.to_numeric(eligible["matured_principal"], errors="coerce").fillna(0)
            <= 0
        ]
    if eligible.empty:
        return "Not available"

    weight_column = (
        "principal_value" if "principal_value" in eligible else "book_value"
    )
    if weight_column not in eligible:
        return "Not available"
    rates = pd.to_numeric(eligible["interest_rate"], errors="coerce")
    weights = pd.to_numeric(eligible[weight_column], errors="coerce")
    valid = rates.notna() & weights.notna() & (weights > 0)
    if not valid.any():
        return "Not available"
    weighted_rate = float((rates[valid] * weights[valid]).sum() / weights[valid].sum())
    return format_optional_percent_value(weighted_rate)


def aggregate_asset_expected_return_rate(holding_rows: pd.DataFrame) -> float | None:
    """Return the principal-weighted expected return across active holdings."""
    eligible = active_detail_rows(holding_rows)
    if eligible.empty or "expected_return_rate" not in eligible:
        return None

    weight_column = (
        "principal_value" if "principal_value" in eligible else "book_value"
    )
    if weight_column not in eligible:
        return None
    rates = pd.to_numeric(eligible["expected_return_rate"], errors="coerce")
    weights = pd.to_numeric(eligible[weight_column], errors="coerce")
    valid = rates.notna() & weights.notna() & (weights > 0)
    if not valid.any():
        return None
    return float((rates[valid] * weights[valid]).sum() / weights[valid].sum())


def estimated_annual_mer_cost(
    current_value: Any,
    management_expense_ratio: Any,
) -> float | None:
    if (
        current_value is None
        or management_expense_ratio is None
        or pd.isna(current_value)
        or pd.isna(management_expense_ratio)
    ):
        return None
    return float(current_value) * float(management_expense_ratio) / 100.0


# ========================================================================
# Public read-model variants (preserve legacy input semantics)
# ========================================================================


def public_active_holdings_overview_rows(
    holding_values: pd.DataFrame,
    transactions: pd.DataFrame | None = None,
) -> pd.DataFrame:
    active_holdings = ensure_principal_value_column(active_detail_rows(holding_values))
    if active_holdings.empty:
        return active_holdings

    for column in ["principal_value", "current_value", "expected_return_rate"]:
        if column not in active_holdings:
            active_holdings[column] = 0
        active_holdings[column] = pd.to_numeric(
            active_holdings[column],
            errors="coerce",
        )
    active_holdings["principal_value"] = active_holdings["principal_value"].fillna(0)
    active_holdings["accumulated_income_amount"] = 0.0
    if transactions is not None and not transactions.empty:
        adjusted_principal = holding_principal_adjustments(transactions)
        adjusted_income = holding_income_adjustments(transactions)
        active_holdings["principal_value"] = (
            active_holdings["id"]
            .map(adjusted_principal)
            .fillna(active_holdings["principal_value"])
        )
        active_holdings["accumulated_income_amount"] = (
            active_holdings["id"].map(adjusted_income).fillna(0)
        )
    active_holdings["current_value"] = active_holdings["current_value"].fillna(0)
    active_holdings["growth_value"] = (
        active_holdings["current_value"]
        - active_holdings["principal_value"]
        + active_holdings["accumulated_income_amount"]
    )
    active_holdings["holding_label"] = active_holdings.apply(
        holdings_overview_label,
        axis=1,
    )
    return sort_by_available_columns(
        active_holdings,
        ["portfolio_name", "display_order", "asset_name", "holding_name", "id"],
    ).reset_index(drop=True)


def holding_symbol_options(holdings: pd.DataFrame) -> list[str]:
    if holdings.empty or "symbol" not in holdings:
        return []

    active_holdings = holdings
    if "net_quantity" in holdings:
        active_holdings = holdings[holdings["net_quantity"].fillna(0) != 0]

    symbols = [str(symbol) for symbol in active_holdings["symbol"].dropna().tolist()]
    available_symbols = set(symbols)
    preferred_symbols = [
        symbol for symbol in PREFERRED_HOLDING_SYMBOLS if symbol in available_symbols
    ]
    remaining_symbols = sorted(
        symbol for symbol in available_symbols if symbol not in set(preferred_symbols)
    )
    return preferred_symbols + remaining_symbols


def public_position_value_data(
    prices: pd.DataFrame,
    transactions: pd.DataFrame,
    target_cagr: float,
) -> pd.DataFrame:
    if prices.empty or transactions.empty:
        return pd.DataFrame()

    share_flows = transactions[
        transactions["transaction_type"].isin(["buy", "sell"])
        & transactions["transaction_date"].notna()
        & transactions["quantity"].notna()
    ].copy()
    contributions = transactions[
        (transactions["transaction_type"] == "buy")
        & transactions["transaction_date"].notna()
        & transactions["quantity"].notna()
        & transactions["price"].notna()
    ].copy()
    if share_flows.empty or contributions.empty:
        return pd.DataFrame()

    first_transaction_date = contributions["transaction_date"].min().normalize()
    value_prices = prices[prices["price_date"] >= first_transaction_date].copy()
    if value_prices.empty:
        return pd.DataFrame()

    rows: list[dict[str, Any]] = []
    for price_row in value_prices.itertuples():
        price_date = price_row.price_date.normalize()
        active_share_flows = share_flows[share_flows["transaction_date"] <= price_date]
        active_contributions = contributions[
            contributions["transaction_date"] <= price_date
        ]
        if active_share_flows.empty or active_contributions.empty:
            continue

        signed_quantities = active_share_flows["quantity"].where(
            active_share_flows["transaction_type"] == "buy",
            -active_share_flows["quantity"],
        )
        quantity = signed_quantities.sum()
        market_value = float(price_row.close) * float(quantity)

        cost_basis = 0.0
        target_value = 0.0
        for flow in active_contributions.itertuples():
            fees = 0 if pd.isna(flow.fees) else float(flow.fees)
            contribution = float(flow.quantity) * float(flow.price) + fees
            cost_basis += contribution
            elapsed_days = (price_date - flow.transaction_date.normalize()).days
            target_value += contribution * ((1 + target_cagr) ** (elapsed_days / 365))

        rows.append(
            {
                "Date": price_date,
                "Market Value": market_value,
                "Cost Basis": cost_basis,
                "Target Value": target_value,
                "Comfort Zone Low": target_value * (1 - COMFORT_ZONE_MULTIPLIER),
                "Comfort Zone High": target_value * (1 + COMFORT_ZONE_MULTIPLIER),
                "Target Growth": target_value - cost_basis,
                "Actual Growth": market_value - cost_basis,
                "Comfort Zone Low Growth": target_value
                * (1 - COMFORT_ZONE_MULTIPLIER)
                - cost_basis,
                "Comfort Zone High Growth": target_value
                * (1 + COMFORT_ZONE_MULTIPLIER)
                - cost_basis,
            }
        )

    return pd.DataFrame(rows)


def public_svg_triangle_radar(weighted_scores: pd.DataFrame) -> str:
    axis_order = ["Risk", "Liquidity", "Return"]
    values = {
        row["axis"]: float(row["score"])
        for row in weighted_scores.to_dict("records")
    }
    width = 420
    height = 380
    cx = width / 2
    cy = height / 2 + 8
    radius = 130
    angles = {
        "Risk": -90,
        "Liquidity": 30,
        "Return": 150,
    }

    def point(axis: str, scale: float) -> tuple[float, float]:
        angle = angles[axis] * 3.141592653589793 / 180.0
        return (
            cx + radius * scale * math.cos(angle),
            cy + radius * scale * math.sin(angle),
        )

    grid_levels = [0.25, 0.5, 0.75, 1.0]
    grid_polygons = []
    for level in grid_levels:
        coords = [point(axis, level) for axis in axis_order]
        grid_polygons.append(
            " ".join(f"{x:.1f},{y:.1f}" for x, y in coords)
        )

    data_coords = [
        point(axis, max(0.0, min(10.0, values.get(axis, 0.0))) / 10.0)
        for axis in axis_order
    ]
    data_polygon = " ".join(f"{x:.1f},{y:.1f}" for x, y in data_coords)

    axis_lines = []
    axis_labels = []
    tick_labels = []
    for axis in axis_order:
        x, y = point(axis, 1.0)
        axis_lines.append(
            f'<line class="triangle-axis" x1="{cx:.1f}" y1="{cy:.1f}" x2="{x:.1f}" y2="{y:.1f}" stroke-width="1.5" />'
        )
        lx, ly = point(axis, 1.16)
        axis_labels.append(
            f'<text class="triangle-axis-label" x="{lx:.1f}" y="{ly:.1f}" font-size="15" font-weight="600" text-anchor="middle">{axis}</text>'
        )

    for level, label in zip(grid_levels, ["2.5", "5", "7.5", "10"]):
        tx, ty = point("Risk", level)
        tick_labels.append(
            f'<text class="triangle-tick-label" x="{tx + 10:.1f}" y="{ty + 4:.1f}" font-size="11">{label}</text>'
        )

    value_badges = []
    for axis in axis_order:
        vx, vy = point(axis, max(0.0, min(10.0, values.get(axis, 0.0))) / 10.0)
        value_badges.append(
            f'<circle class="triangle-point" cx="{vx:.1f}" cy="{vy:.1f}" r="4.5" />'
            f'<text class="triangle-value-label" x="{vx:.1f}" y="{vy - 10:.1f}" font-size="12" text-anchor="middle">{values.get(axis, 0.0):.1f}</text>'
        )

    return f"""
    <style>
      .triangle-radar {{
        --triangle-bg: var(--background-color, #ffffff);
        --triangle-grid: color-mix(in srgb, var(--text-color, #0f172a) 18%, transparent);
        --triangle-axis: color-mix(in srgb, var(--text-color, #0f172a) 55%, transparent);
        --triangle-axis-text: var(--text-color, #0f172a);
        --triangle-tick-text: color-mix(in srgb, var(--text-color, #0f172a) 72%, transparent);
        --triangle-fill: rgba(59, 130, 246, 0.22);
        --triangle-stroke: #2563eb;
        --triangle-point: #1d4ed8;
        --triangle-value-text: #1e3a8a;
      }}
      @media (prefers-color-scheme: dark) {{
        .triangle-radar {{
          --triangle-fill: rgba(125, 183, 255, 0.28);
          --triangle-stroke: #ffffff;
          --triangle-point: #ffffff;
          --triangle-value-text: #ffffff;
        }}
      }}
      [data-theme-base="dark"] .triangle-radar,
      [data-base-theme="dark"] .triangle-radar,
      [data-testid="stAppViewContainer"][data-theme="dark"] .triangle-radar,
      .stApp[data-theme="dark"] .triangle-radar,
      .stApp[class*="dark"] .triangle-radar {{
        --triangle-bg: #000000;
        --triangle-fill: rgba(125, 183, 255, 0.28);
        --triangle-stroke: #ffffff;
        --triangle-point: #ffffff;
        --triangle-value-text: #ffffff;
      }}
      .triangle-radar .triangle-bg {{ fill: var(--triangle-bg); }}
      .triangle-radar .triangle-grid {{ fill: none; stroke: var(--triangle-grid); stroke-width: 1; }}
      .triangle-radar .triangle-axis {{ stroke: var(--triangle-axis); }}
      .triangle-radar .triangle-shape {{ fill: var(--triangle-fill); stroke: var(--triangle-stroke); stroke-width: 3; }}
      .triangle-radar .triangle-point {{ fill: var(--triangle-point); }}
      .triangle-radar .triangle-axis-label {{ fill: var(--triangle-axis-text); }}
      .triangle-radar .triangle-tick-label {{ fill: var(--triangle-tick-text); }}
      .triangle-radar .triangle-value-label {{ fill: var(--triangle-value-text); }}
    </style>
    <div class="triangle-radar" style="display:flex; justify-content:center; padding: 8px 0 22px 0;">
      <svg width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img" aria-label="Investment triangle radar chart">
        <rect class="triangle-bg" x="0" y="0" width="{width}" height="{height}" rx="14" ry="14" />
        {' '.join(f'<polygon class="triangle-grid" points="{poly}" />' for poly in grid_polygons)}
        {''.join(axis_lines)}
        <polygon class="triangle-shape" points="{data_polygon}" />
        {''.join(value_badges)}
        {''.join(axis_labels)}
        {''.join(tick_labels)}
      </svg>
    </div>
    """


def public_portfolio_status_label(portfolio: pd.Series) -> str:
    labels = []
    if bool(portfolio.get("active", False)):
        labels.append("Active")
    else:
        labels.append("Inactive")
    if bool(portfolio.get("archived", False)):
        labels.append("Archived")
    return " / ".join(labels)


def public_build_global_portfolio_overview(
    portfolios: pd.DataFrame,
    holding_values: pd.DataFrame,
) -> pd.DataFrame:
    if portfolios.empty:
        return pd.DataFrame()

    active_holdings = active_detail_rows(holding_values)
    if active_holdings.empty:
        grouped_values = pd.DataFrame(columns=["portfolio_id", "market_value"])
    else:
        active_holdings = active_holdings.copy()
        active_holdings["current_value"] = pd.to_numeric(
            active_holdings.get("current_value"),
            errors="coerce",
        ).fillna(0)
        grouped_values = (
            active_holdings.groupby("portfolio_id", dropna=False, as_index=False)[
                "current_value"
            ]
            .sum()
            .rename(columns={"current_value": "market_value"})
        )

    overview = portfolios.copy()
    overview = overview.merge(
        grouped_values,
        how="left",
        left_on="id",
        right_on="portfolio_id",
    )
    overview["market_value"] = pd.to_numeric(
        overview.get("market_value"),
        errors="coerce",
    ).fillna(0)
    overview["target_horizon_years_min"] = pd.to_numeric(
        overview.get("target_horizon_years_min"),
        errors="coerce",
    )
    overview["target_horizon_years_max"] = pd.to_numeric(
        overview.get("target_horizon_years_max"),
        errors="coerce",
    )
    overview["horizon_midpoint_years"] = (
        overview["target_horizon_years_min"].fillna(overview["target_horizon_years_max"])
        + overview["target_horizon_years_max"].fillna(overview["target_horizon_years_min"])
    ) / 2
    overview["horizon_bucket"] = overview["horizon_midpoint_years"].apply(
        portfolio_horizon_bucket
    )
    overview["horizon_range_label"] = overview.apply(
        lambda row: compact_horizon_label(
            row.get("target_horizon_years_min"),
            row.get("target_horizon_years_max"),
        ),
        axis=1,
    )
    total_market_value = float(overview["market_value"].sum())
    overview["allocation_pct"] = (
        overview["market_value"] / total_market_value if total_market_value > 0 else 0.0
    )
    overview["allocation_pct_display"] = overview["allocation_pct"] * 100
    return sort_by_available_columns(
        overview,
        ["display_order", "name", "market_value"],
    ).reset_index(drop=True)


def build_public_live_investment_income_row(
    holdings: pd.DataFrame,
    transactions: pd.DataFrame,
) -> pd.DataFrame:
    active_holdings = ensure_principal_value_column(active_detail_rows(holdings))
    if active_holdings.empty:
        return pd.DataFrame()
    active_holdings["current_value"] = pd.to_numeric(
        active_holdings.get("current_value"), errors="coerce"
    ).fillna(0)
    fallback_principal = pd.to_numeric(
        active_holdings.get("principal_value"), errors="coerce"
    ).fillna(0)
    principal_adjustments = holding_principal_adjustments(transactions)
    principal_values = active_holdings["id"].map(principal_adjustments)
    principal_values = pd.to_numeric(principal_values, errors="coerce").where(
        principal_values.notna(), fallback_principal
    )
    current_day = pd.Timestamp(date.today())
    return pd.DataFrame(
        [
            {
                "month_end": current_day,
                "month_label": f"{current_day.strftime('%Y-%m-%d')} Live",
                "net_worth": float(active_holdings["current_value"].sum()),
                "principal_value": float(principal_values.fillna(0).sum()),
                "is_live": True,
            }
        ]
    )


def public_time_progress_against_max_horizon(portfolio: pd.Series) -> float | None:
    start_year = pd.to_numeric(portfolio.get("start_year"), errors="coerce")
    max_horizon_years = pd.to_numeric(
        portfolio.get("target_horizon_years_max"),
        errors="coerce",
    )
    if pd.isna(start_year) or pd.isna(max_horizon_years) or float(max_horizon_years) <= 0:
        return None

    start_date = pd.Timestamp(int(float(start_year)), 1, 1, tz=VANCOUVER_TZ)
    current_date = pd.Timestamp.now(tz=VANCOUVER_TZ)
    elapsed_days = max((current_date - start_date).total_seconds() / 86400.0, 0.0)
    total_days = float(max_horizon_years) * 365.2425
    if total_days <= 0:
        return None
    return min(max(elapsed_days / total_days, 0.0), 1.0)


# ========================================================================
# Historical snapshot calculations (no reads or writes)
# ========================================================================


def month_start(value: date) -> date:
    return value.replace(day=1)


def month_end(value: date) -> date:
    next_month = (value.replace(day=28) + timedelta(days=4)).replace(day=1)
    return next_month - timedelta(days=1)


def previous_month_end(today: date | None = None) -> date:
    anchor = today or date.today()
    return month_start(anchor) - timedelta(days=1)


def parse_snapshot_month(value: str | None) -> date:
    if not value:
        target_end = previous_month_end()
        return month_start(target_end)
    return month_start(date.fromisoformat(f"{value}-01"))


def account_totals_at_month_end(inputs: SnapshotInputs, cutoff: pd.Timestamp) -> tuple[float, float]:
    """Reconstruct the account_current_balances view at a historical cutoff.

    Cash belongs to accounts even when no cash holding exists. Same-account
    linked transfers only reclassify that cash and must not move it twice.
    """
    accounts = inputs.accounts
    if accounts.empty:
        return 0.0, 0.0
    real = accounts[~accounts["is_paper_trading"].fillna(False)].copy()
    tx = inputs.transactions.copy()
    if tx.empty:
        return 0.0, 0.0
    tx = tx[pd.to_datetime(tx["transaction_date"]) <= cutoff].copy()
    if tx.empty:
        return 0.0, 0.0
    tx = snapshot_normalize_transaction_amounts(tx)
    # Match SQL COALESCE: explicit zero cash amounts must remain zero.
    amount = pd.to_numeric(tx.get("cash_amount"), errors="coerce")
    quantity = pd.to_numeric(tx.get("quantity"), errors="coerce")
    price = pd.to_numeric(tx.get("price"), errors="coerce")
    amount = amount.fillna(quantity * price).fillna(price).fillna(quantity)
    amount = amount.fillna(tx["principal_amount"].fillna(0) + tx["interest_amount"].fillna(0))
    tx["transaction_amount"] = amount
    by_id = tx.set_index("id")
    linked_children, linked_sources = set(), set()
    for row in tx.itertuples():
        source_id = getattr(row, "source_transaction_id", None)
        if pd.notna(source_id) and source_id in by_id.index:
            source = by_id.loc[source_id]
            if source["account_id"] == row.account_id:
                linked_children.add(row.id)
                linked_sources.add(source_id)
    tx = tx[tx["account_id"].isin(real["id"])].copy()
    cash = 0.0
    principal = 0.0
    for row in tx.itertuples():
        kind, amount = row.transaction_type, float(row.transaction_amount)
        if kind in {"deposit", "withdrawal", "transfer_in", "transfer_out"}:
            if kind == "transfer_in" and row.id in linked_children:
                continue
            if kind == "transfer_out" and row.id in linked_sources:
                continue
            flow = amount if kind in {"deposit", "transfer_in"} else -amount
            cash += flow
            principal += flow
        elif kind in {"interest", "dividend", "maturity"}:
            cash += amount
        elif kind == "buy":
            cash -= amount + row.fees
        elif kind == "sell":
            cash += amount - row.fees

    # The SQL view adds market holdings and GIC values; cash-like holdings
    # already live in the cash ledger and must not be added a second time.
    books = snapshot_holding_book_values(tx)
    quantities = snapshot_signed_holding_quantities(tx)
    matured = snapshot_matured_principal_values(tx)
    holdings = inputs.holdings
    for holding_id in tx["holding_id"].dropna().unique():
        matching = holdings[holdings["id"] == holding_id]
        if matching.empty:
            continue
        row = matching.iloc[0].copy()
        holding_tx = tx[tx["holding_id"] == holding_id]
        # Historical accrual uses principal and start date as of this month.
        row["principal_amount"] = float(books.get(holding_id, 0))
        starts = holding_tx[holding_tx["transaction_type"].isin(["buy", "deposit", "transfer_in"])]
        row["start_date"] = pd.to_datetime(starts["transaction_date"]).min()
        value = snapshot_month_end_holding_value_from_row(
            row, cutoff, books, books, quantities, matured, inputs.price_history_by_symbol
        )
        account_count = holding_tx["account_id"].nunique()
        if row["valuation_method"] == "market_price":
            cash += value * account_count
        elif row["asset_type"] in {"gic", "redeemable_gic"} or row["valuation_method"] == "maturity_value":
            for _, account_tx in holding_tx.groupby("account_id"):
                traded = account_tx["transaction_type"].isin(["buy", "sell"]).any()
                cash += value if traded else value - float(books.get(holding_id, 0))
    return cash, principal


def snapshot_signed_holding_quantities(transactions: pd.DataFrame) -> pd.Series:
    if transactions.empty:
        return pd.Series(dtype="float64")
    normalized = transactions.copy()
    normalized["holding_id"] = pd.to_numeric(normalized["holding_id"], errors="coerce")
    normalized["quantity"] = pd.to_numeric(normalized["quantity"], errors="coerce").fillna(0)
    normalized = normalized[normalized["holding_id"].notna()].copy()
    normalized = normalized[normalized["transaction_type"].isin(["buy", "sell"])].copy()
    if normalized.empty:
        return pd.Series(dtype="float64")
    normalized["signed_quantity"] = normalized["quantity"].where(
        normalized["transaction_type"] == "buy",
        -normalized["quantity"],
    )
    return normalized.groupby("holding_id")["signed_quantity"].sum()


def snapshot_normalize_transaction_amounts(
    transactions: pd.DataFrame,
    holding_principal_lookup: pd.Series | None = None,
) -> pd.DataFrame:
    if transactions.empty:
        return transactions.copy()
    normalized = transactions.copy()
    for column in [
        "holding_id",
        "quantity",
        "price",
        "fees",
        "cash_amount",
        "principal_amount",
        "interest_amount",
        "income_amount",
    ]:
        if column not in normalized:
            normalized[column] = pd.Series(dtype="float64")
        normalized[column] = pd.to_numeric(normalized[column], errors="coerce")
    normalized["fees"] = normalized["fees"].fillna(0)
    normalized["transaction_amount"] = normalized["cash_amount"]
    no_cash_mask = normalized["transaction_amount"].isna()
    normalized.loc[no_cash_mask, "transaction_amount"] = (
        normalized.loc[no_cash_mask, "quantity"].fillna(0)
        * normalized.loc[no_cash_mask, "price"].fillna(0)
    )
    remaining_mask = normalized["transaction_amount"].isna() | (
        normalized["transaction_amount"] == 0
    )
    normalized.loc[remaining_mask, "transaction_amount"] = normalized.loc[
        remaining_mask, "price"
    ]
    remaining_mask = normalized["transaction_amount"].isna() | (
        normalized["transaction_amount"] == 0
    )
    normalized.loc[remaining_mask, "transaction_amount"] = normalized.loc[
        remaining_mask, "quantity"
    ]
    remaining_mask = normalized["transaction_amount"].isna() | (
        normalized["transaction_amount"] == 0
    )
    normalized.loc[remaining_mask, "transaction_amount"] = (
        normalized.loc[remaining_mask, "principal_amount"].fillna(0)
        + normalized.loc[remaining_mask, "interest_amount"].fillna(0)
    )
    normalized["transaction_amount"] = normalized["transaction_amount"].fillna(0)
    if holding_principal_lookup is None:
        holding_principal_lookup = pd.Series(dtype="float64")
    normalized["holding_principal_value"] = normalized["holding_id"].map(
        holding_principal_lookup
    )
    normalized["holding_principal_value"] = pd.to_numeric(
        normalized["holding_principal_value"],
        errors="coerce",
    )
    return normalized


def snapshot_holding_book_values(
    transactions: pd.DataFrame,
    holding_principal_lookup: pd.Series | None = None,
) -> pd.Series:
    if transactions.empty:
        return pd.Series(dtype="float64")
    normalized = snapshot_normalize_transaction_amounts(transactions, holding_principal_lookup)
    normalized["book_value_component"] = 0.0
    normalized.loc[normalized["transaction_type"] == "buy", "book_value_component"] = (
        normalized.loc[normalized["transaction_type"] == "buy", "transaction_amount"]
        + normalized.loc[normalized["transaction_type"] == "buy", "fees"]
    )
    normalized.loc[normalized["transaction_type"] == "sell", "book_value_component"] = -(
        normalized.loc[normalized["transaction_type"] == "sell", "transaction_amount"]
        + normalized.loc[normalized["transaction_type"] == "sell", "fees"]
    )
    positive_cash_types = ["deposit", "transfer_in", "interest", "dividend"]
    normalized.loc[
        normalized["transaction_type"].isin(positive_cash_types),
        "book_value_component",
    ] = normalized.loc[
        normalized["transaction_type"].isin(positive_cash_types),
        "transaction_amount",
    ]
    negative_cash_types = ["withdrawal", "transfer_out"]
    normalized.loc[
        normalized["transaction_type"].isin(negative_cash_types),
        "book_value_component",
    ] = -normalized.loc[
        normalized["transaction_type"].isin(negative_cash_types),
        "transaction_amount",
    ]
    maturity_mask = normalized["transaction_type"] == "maturity"
    normalized.loc[maturity_mask, "maturity_principal_component"] = normalized.loc[
        maturity_mask, "principal_amount"
    ]
    missing_mask = maturity_mask & normalized["maturity_principal_component"].isna()
    normalized.loc[missing_mask, "maturity_principal_component"] = normalized.loc[
        missing_mask, "holding_principal_value"
    ]
    missing_mask = maturity_mask & normalized["maturity_principal_component"].isna()
    normalized.loc[missing_mask, "maturity_principal_component"] = (
        normalized.loc[missing_mask, "transaction_amount"]
        - normalized.loc[missing_mask, "interest_amount"].fillna(0)
    )
    missing_mask = maturity_mask & normalized["maturity_principal_component"].isna()
    normalized.loc[missing_mask, "maturity_principal_component"] = normalized.loc[
        missing_mask, "transaction_amount"
    ]
    normalized.loc[maturity_mask, "book_value_component"] = -normalized.loc[
        maturity_mask, "maturity_principal_component"
    ].fillna(0)
    normalized = normalized[normalized["holding_id"].notna()].copy()
    if normalized.empty:
        return pd.Series(dtype="float64")
    return normalized.groupby("holding_id")["book_value_component"].sum()


def holding_principal_values(
    transactions: pd.DataFrame,
    holding_principal_lookup: pd.Series | None = None,
) -> pd.Series:
    """Return net contributed principal by holding, excluding income rows."""
    if transactions.empty:
        return pd.Series(dtype="float64")

    normalized = snapshot_normalize_transaction_amounts(transactions, holding_principal_lookup)
    normalized["principal_component"] = 0.0
    buy_mask = normalized["transaction_type"] == "buy"
    sell_mask = normalized["transaction_type"] == "sell"
    deposit_mask = normalized["transaction_type"].isin(["deposit", "transfer_in"])
    withdrawal_mask = normalized["transaction_type"].isin(
        ["withdrawal", "transfer_out"]
    )
    maturity_mask = normalized["transaction_type"] == "maturity"

    normalized.loc[buy_mask, "principal_component"] = (
        normalized.loc[buy_mask, "transaction_amount"]
        + normalized.loc[buy_mask, "fees"]
    )
    normalized.loc[sell_mask, "principal_component"] = -(
        normalized.loc[sell_mask, "transaction_amount"]
        + normalized.loc[sell_mask, "fees"]
    )
    normalized.loc[deposit_mask, "principal_component"] = normalized.loc[
        deposit_mask, "transaction_amount"
    ]
    normalized.loc[withdrawal_mask, "principal_component"] = -normalized.loc[
        withdrawal_mask, "transaction_amount"
    ]
    normalized.loc[maturity_mask, "principal_component"] = -normalized.loc[
        maturity_mask, "principal_amount"
    ].fillna(
        normalized.loc[maturity_mask, "transaction_amount"]
        - normalized.loc[maturity_mask, "interest_amount"].fillna(0)
    )
    normalized = normalized[normalized["holding_id"].notna()].copy()
    if normalized.empty:
        return pd.Series(dtype="float64")
    return normalized.groupby("holding_id")["principal_component"].sum()


def snapshot_matured_principal_values(
    transactions: pd.DataFrame,
    holding_principal_lookup: pd.Series | None = None,
) -> pd.Series:
    if transactions.empty:
        return pd.Series(dtype="float64")
    normalized = snapshot_normalize_transaction_amounts(transactions, holding_principal_lookup)
    maturity_rows = normalized[normalized["transaction_type"] == "maturity"].copy()
    if maturity_rows.empty:
        return pd.Series(dtype="float64")
    maturity_rows["maturity_principal_component"] = maturity_rows["principal_amount"]
    missing_mask = maturity_rows["maturity_principal_component"].isna()
    maturity_rows.loc[missing_mask, "maturity_principal_component"] = maturity_rows.loc[
        missing_mask, "holding_principal_value"
    ]
    missing_mask = maturity_rows["maturity_principal_component"].isna()
    maturity_rows.loc[missing_mask, "maturity_principal_component"] = (
        maturity_rows.loc[missing_mask, "transaction_amount"]
        - maturity_rows.loc[missing_mask, "interest_amount"].fillna(0)
    )
    missing_mask = maturity_rows["maturity_principal_component"].isna()
    maturity_rows.loc[missing_mask, "maturity_principal_component"] = maturity_rows.loc[
        missing_mask, "transaction_amount"
    ]
    maturity_rows = maturity_rows[maturity_rows["holding_id"].notna()].copy()
    if maturity_rows.empty:
        return pd.Series(dtype="float64")
    return maturity_rows.groupby("holding_id")["maturity_principal_component"].sum()


def snapshot_latest_price_on_or_before(
    symbol: str,
    month_end_ts: pd.Timestamp,
    price_history_by_symbol: dict[str, pd.DataFrame],
) -> float | None:
    prices = price_history_by_symbol.get(symbol)
    if prices is None or prices.empty:
        return None
    eligible = prices[prices["price_date"] <= month_end_ts]
    if eligible.empty:
        return None
    close = eligible.iloc[-1].get("close")
    if close is None or pd.isna(close):
        return None
    return float(close)


def snapshot_holding_accrued_interest_by_month_end(
    row: pd.Series,
    month_end_ts: pd.Timestamp,
    principal_value: float,
    matured_principal: float,
) -> float:
    if not bool(row.get("auto_accrue_interest", False)):
        return 0.0
    interest_rate = row.get("interest_rate")
    start_date = row.get("start_date")
    if (
        interest_rate is None
        or pd.isna(interest_rate)
        or start_date is None
        or pd.isna(start_date)
        or principal_value <= 0
        or matured_principal > 0
    ):
        return 0.0
    start_timestamp = pd.Timestamp(start_date)
    end_candidates = [month_end_ts]
    if row.get("closed_on") is not None and not pd.isna(row.get("closed_on")):
        end_candidates.append(pd.Timestamp(row.get("closed_on")))
    if row.get("maturity_date") is not None and not pd.isna(row.get("maturity_date")):
        end_candidates.append(pd.Timestamp(row.get("maturity_date")))
    accrual_end = min(end_candidates)
    accrued_days = max((accrual_end.normalize() - start_timestamp.normalize()).days, 0)
    if accrued_days <= 0:
        return 0.0
    if str(row.get("interest_rate_type") or "simple") == "compound":
        periods_per_year = {
            "daily": 365.0,
            "monthly": 12.0,
            "quarterly": 4.0,
            "semiannual": 2.0,
            "annual": 1.0,
        }.get(str(row.get("compounding_frequency") or "annual"), 1.0)
        return float(
            principal_value
            * (
                (
                    1 + (float(interest_rate) / 100.0) / periods_per_year
                ) ** (periods_per_year * (accrued_days / 365.0))
                - 1
            )
        )
    return float(
        principal_value
        * (float(interest_rate) / 100.0)
        * (accrued_days / 365.0)
    )


def snapshot_month_end_holding_value_from_row(
    row: pd.Series,
    month_end_ts: pd.Timestamp,
    book_value_by_holding: pd.Series,
    principal_lookup_by_holding: pd.Series,
    quantity_by_holding: pd.Series,
    matured_principal_by_holding: pd.Series,
    price_history_by_symbol: dict[str, pd.DataFrame],
) -> float:
    holding_id = row.get("id")
    holding_key = float(holding_id) if holding_id is not None and not pd.isna(holding_id) else None
    book_value = float(book_value_by_holding.get(holding_key, 0.0)) if holding_key is not None else 0.0
    if row.get("principal_amount") is not None and not pd.isna(row.get("principal_amount")):
        principal_value = float(row.get("principal_amount"))
    elif holding_key is not None:
        principal_value = float(principal_lookup_by_holding.get(holding_key, 0.0))
    else:
        principal_value = 0.0
    matured_principal = (
        float(matured_principal_by_holding.get(holding_key, 0.0))
        if holding_key is not None
        else 0.0
    )
    accrued_interest = snapshot_holding_accrued_interest_by_month_end(
        row,
        month_end_ts,
        principal_value,
        matured_principal,
    )
    if row.get("closed_on") is not None and not pd.isna(row.get("closed_on")) and pd.Timestamp(row.get("closed_on")) <= month_end_ts:
        return 0.0
    if matured_principal > 0:
        return 0.0
    asset_type = str(row.get("asset_type") or "")
    valuation_method = str(row.get("valuation_method") or "")
    maturity_value = row.get("maturity_value")
    maturity_date = row.get("maturity_date")
    if asset_type in {"gic", "redeemable_gic"} or valuation_method == "maturity_value":
        if (
            maturity_date is not None
            and not pd.isna(maturity_date)
            and month_end_ts.normalize() >= pd.Timestamp(maturity_date).normalize()
            and maturity_value is not None
            and not pd.isna(maturity_value)
        ):
            return float(maturity_value)
        return float(max(book_value, 0.0) + accrued_interest)
    if valuation_method == "market_price":
        symbol = row.get("market_symbol")
        symbol_key = str(symbol).strip() if symbol is not None and not pd.isna(symbol) else ""
        if holding_key is not None and symbol_key:
            quantity = quantity_by_holding.get(holding_key, pd.NA)
            if pd.notna(quantity) and float(quantity) == 0:
                return 0.0
            latest_close = snapshot_latest_price_on_or_before(symbol_key, month_end_ts, price_history_by_symbol)
            if pd.notna(quantity) and latest_close is not None:
                market_value = float(quantity) * latest_close
                return market_value
        if book_value != 0:
            return float(book_value)
        if principal_value != 0:
            return float(principal_value)
        return 0.0
    return float(book_value)


def month_end_holding_principal_from_row(
    row: pd.Series,
    principal_by_holding: pd.Series,
    principal_lookup_by_holding: pd.Series,
) -> float:
    """Return net principal at month end, with a static-holding fallback."""
    holding_id = row.get("id")
    holding_key = (
        float(holding_id) if holding_id is not None and not pd.isna(holding_id) else None
    )
    if holding_key is not None and holding_key in principal_by_holding.index:
        return float(principal_by_holding.loc[holding_key])
    if holding_key is not None and holding_key in principal_lookup_by_holding.index:
        return float(principal_lookup_by_holding.loc[holding_key])
    principal_amount = row.get("principal_amount")
    return float(principal_amount) if pd.notna(principal_amount) else 0.0


def snapshot_month_end_weight_from_row(
    row: pd.Series,
    month_end_ts: pd.Timestamp,
    book_value_by_holding: pd.Series,
    principal_lookup_by_holding: pd.Series,
    quantity_by_holding: pd.Series,
    matured_principal_by_holding: pd.Series,
    price_history_by_symbol: dict[str, pd.DataFrame],
) -> float:
    asset_type = str(row.get("asset_type") or "")
    interest_rate_type = str(row.get("interest_rate_type") or "simple")
    if asset_type == "redeemable_gic" and interest_rate_type == "simple":
        holding_id = row.get("id")
        if holding_id is not None and not pd.isna(holding_id):
            principal_value = principal_lookup_by_holding.get(float(holding_id), pd.NA)
            if pd.notna(principal_value) and float(principal_value) > 0:
                return abs(float(principal_value))
        if row.get("principal_amount") is not None and not pd.isna(row.get("principal_amount")):
            return abs(float(row.get("principal_amount")))
    return abs(
        snapshot_month_end_holding_value_from_row(
            row,
            month_end_ts,
            book_value_by_holding,
            principal_lookup_by_holding,
            quantity_by_holding,
            matured_principal_by_holding,
            price_history_by_symbol,
        )
    )


def compute_snapshot_rows(
    snapshot_month_value: date,
    inputs: SnapshotInputs,
) -> list[dict[str, Any]]:
    total_value, total_principal = account_totals_at_month_end(
        inputs, pd.Timestamp(month_end(snapshot_month_value))
    )
    owners = inputs.accounts.get("owner_user_id", pd.Series(dtype="object")).dropna().unique()
    if len(owners) != 1:
        raise RuntimeError("Monthly snapshots require exactly one account owner.")
    overview = {
        "owner_user_id": str(owners[0]), "snapshot_scope": "overview", "portfolio_id": None,
        "snapshot_month": snapshot_month_value.isoformat(),
        "month_end_date": month_end(snapshot_month_value).isoformat(),
        "weighted_expected_return_rate": None,
        "net_worth": round(total_value, 2), "principal_value": round(total_principal, 2),
        "updated_at": datetime.utcnow().isoformat(),
    }
    if inputs.holdings.empty:
        return [overview]

    frame = inputs.holdings.copy()
    owner_user_ids = frame["owner_user_id"].dropna().astype(str).unique().tolist()
    if len(owner_user_ids) != 1:
        raise RuntimeError(
            "Monthly snapshot ingestion currently expects exactly one owner_user_id "
            f"in the private portfolio dataset, found {len(owner_user_ids)}."
        )
    owner_user_id = owner_user_ids[0]
    for column in ["start_date", "closed_on", "maturity_date"]:
        if column in frame:
            frame[column] = pd.to_datetime(frame[column], errors="coerce")
    month_end_value = month_end(snapshot_month_value)
    month_end_ts = pd.Timestamp(month_end_value)

    normalized_transactions = inputs.transactions.copy()
    if not normalized_transactions.empty:
        normalized_transactions["transaction_date"] = pd.to_datetime(
            normalized_transactions["transaction_date"],
            errors="coerce",
        )
        normalized_transactions["holding_id"] = pd.to_numeric(
            normalized_transactions["holding_id"],
            errors="coerce",
        )

    principal_lookup_by_holding = (
        pd.to_numeric(frame.get("principal_amount"), errors="coerce")
        if "principal_amount" in frame
        else pd.Series(dtype="float64")
    )
    if not principal_lookup_by_holding.empty and "id" in frame:
        principal_lookup_by_holding.index = pd.to_numeric(frame["id"], errors="coerce")
        principal_lookup_by_holding = principal_lookup_by_holding.dropna()

    transactions_to_month = normalized_transactions[
        normalized_transactions["transaction_date"] <= month_end_ts
    ].copy() if not normalized_transactions.empty else pd.DataFrame()
    book_value_by_holding = snapshot_holding_book_values(
        transactions_to_month,
        principal_lookup_by_holding,
    )
    principal_by_holding = holding_principal_values(
        transactions_to_month,
        principal_lookup_by_holding,
    )
    quantity_by_holding = snapshot_signed_holding_quantities(transactions_to_month)
    matured_principal_by_holding = snapshot_matured_principal_values(
        transactions_to_month,
        principal_lookup_by_holding,
    )
    all_transaction_holding_ids = (
        set(
            normalized_transactions["holding_id"].dropna().astype(int).tolist()
        )
        if not normalized_transactions.empty
        else set()
    )
    active_holding_ids = (
        set(
            transactions_to_month["holding_id"].dropna().astype(int).tolist()
        )
        if not transactions_to_month.empty
        else set()
    )

    eligible = frame.copy()
    eligible = eligible[
        eligible["start_date"].isna() | (eligible["start_date"] <= month_end_ts)
    ].copy()
    eligible = eligible[
        eligible["closed_on"].isna() | (eligible["closed_on"] >= month_end_ts)
    ].copy()
    if "id" in eligible:
        eligible["holding_id_int"] = pd.to_numeric(eligible["id"], errors="coerce").astype("Int64")
        eligible["has_transaction_history"] = eligible["holding_id_int"].apply(
            lambda value: pd.notna(value) and int(value) in all_transaction_holding_ids
        )
        eligible["is_active_by_month_end"] = eligible["holding_id_int"].apply(
            lambda value: pd.notna(value) and int(value) in active_holding_ids
        )
        eligible = eligible[
            eligible["is_active_by_month_end"] | ~eligible["has_transaction_history"]
        ].copy()
    if eligible.empty:
        return [overview]

    eligible["month_end_value"] = eligible.apply(
        lambda row: snapshot_month_end_holding_value_from_row(
            row,
            month_end_ts,
            book_value_by_holding,
            principal_lookup_by_holding,
            quantity_by_holding,
            matured_principal_by_holding,
            inputs.price_history_by_symbol,
        ),
        axis=1,
    )
    eligible["month_end_principal_value"] = eligible.apply(
        lambda row: month_end_holding_principal_from_row(
            row,
            principal_by_holding,
            principal_lookup_by_holding,
        ),
        axis=1,
    )
    active_portfolios = inputs.portfolios.copy()
    if not active_portfolios.empty and "active" in active_portfolios and "archived" in active_portfolios:
        active_portfolios = active_portfolios[
            active_portfolios["active"].fillna(False)
            & ~active_portfolios["archived"].fillna(False)
        ].copy()

    included_portfolios = inputs.portfolios[
        ~inputs.portfolios.get(
            "is_paper_trading", pd.Series(False, index=inputs.portfolios.index)
        ).fillna(False)
    ].copy()
    included_portfolio_ids = set(
        pd.to_numeric(included_portfolios.get("id"), errors="coerce").dropna().astype(int)
    )
    overview_eligible = eligible[
        pd.to_numeric(eligible["portfolio_id"], errors="coerce").isin(included_portfolio_ids)
    ].copy()

    weighted_rows = overview_eligible[overview_eligible["expected_return_rate"].notna()].copy()
    weighted_rows["allocation_weight"] = weighted_rows.apply(
        lambda row: snapshot_month_end_weight_from_row(
            row,
            month_end_ts,
            book_value_by_holding,
            principal_lookup_by_holding,
            quantity_by_holding,
            matured_principal_by_holding,
            inputs.price_history_by_symbol,
        ),
        axis=1,
    )
    weighted_rows = weighted_rows[weighted_rows["allocation_weight"] > 0].copy()
    overview_weighted_return = None
    if not weighted_rows.empty:
        total_weight = float(weighted_rows["allocation_weight"].sum())
        if total_weight > 0:
            overview_weighted_return = float(
                (
                    weighted_rows["allocation_weight"]
                    * pd.to_numeric(weighted_rows["expected_return_rate"], errors="coerce")
                ).sum()
                / total_weight
            )

    snapshot_rows: list[dict[str, Any]] = [overview]

    for portfolio_row in active_portfolios.itertuples():
        portfolio_holdings = eligible[
            eligible["portfolio_id"] == getattr(portfolio_row, "id")
        ].copy()
        if portfolio_holdings.empty:
            continue
        portfolio_weighted_rows = eligible[
            eligible["expected_return_rate"].notna()
            & (eligible["portfolio_id"] == getattr(portfolio_row, "id"))
        ].copy()
        portfolio_weighted_rows["allocation_weight"] = portfolio_weighted_rows.apply(
            lambda row: snapshot_month_end_weight_from_row(
                row,
                month_end_ts,
                book_value_by_holding,
                principal_lookup_by_holding,
                quantity_by_holding,
                matured_principal_by_holding,
                inputs.price_history_by_symbol,
            ),
            axis=1,
        )
        portfolio_weighted_rows = portfolio_weighted_rows[
            portfolio_weighted_rows["allocation_weight"] > 0
        ].copy()
        portfolio_weighted_return = None
        if not portfolio_weighted_rows.empty:
            total_weight = float(portfolio_weighted_rows["allocation_weight"].sum())
            if total_weight > 0:
                portfolio_weighted_return = float(
                    (
                        portfolio_weighted_rows["allocation_weight"]
                        * pd.to_numeric(portfolio_weighted_rows["expected_return_rate"], errors="coerce")
                    ).sum()
                    / total_weight
                )
        snapshot_rows.append(
            {
                "owner_user_id": owner_user_id,
                "snapshot_scope": "portfolio",
                "portfolio_id": int(getattr(portfolio_row, "id")),
                "snapshot_month": snapshot_month_value.isoformat(),
                "month_end_date": month_end_value.isoformat(),
                "weighted_expected_return_rate": portfolio_weighted_return,
                "net_worth": round(float(pd.to_numeric(portfolio_holdings["month_end_value"], errors="coerce").fillna(0).sum()), 2),
                "principal_value": round(float(pd.to_numeric(portfolio_holdings["month_end_principal_value"], errors="coerce").fillna(0).sum()), 2),
                "updated_at": datetime.utcnow().isoformat(),
            }
        )

    overview["weighted_expected_return_rate"] = overview_weighted_return
    snapshot_rows[0] = overview
    return snapshot_rows


# ========================================================================
# Page and chart calculations formerly embedded in rendering functions
# ========================================================================


# fetch_complete_table


def calculate_fetch_complete_table_page(params, rows):
    """Compute fetch complete table page from explicit inputs."""
    return params + (('limit', '1000'), ('offset', str(len(rows))))


# load_latest_quote_snapshots


def numeric_column(column, frame):
    """Decode a database numeric column; invalid values become NaN without aggregation."""
    return pd.to_numeric(frame[column], errors='coerce')


# holdings_included_in_total_assets


def calculate_holdings_included_in_total_assets_included_portfolio_ids(portfolios):
    """Compute holdings included in total assets included portfolio ids from explicit inputs."""
    return (
        pd.to_numeric(portfolios_included_in_total_assets(portfolios).get('id'), errors='coerce').dropna(
        ).astype(
            int,
        )
    )


def calculate_holdings_included_in_total_assets_portfolio_ids(holdings):
    """Compute holdings included in total assets portfolio ids from explicit inputs."""
    return pd.to_numeric(holdings['portfolio_id'], errors='coerce')


# load_transactions_page


def calculate_load_transactions_page_rows(page_index, page_size):
    """Compute load transactions page rows from explicit inputs."""
    return (
        (
            (
                'select',
                'id,account_id,portfolio_id,asset_id,holding_id,transaction_date,settlement_date,transaction_type,quantity,price,fees,cash_amount,principal_amount,interest_amount,income_amount,currency,source_transaction_id,notes,created_at',
            ),
            ('order', 'transaction_date.desc,id.desc'),
            ('limit', str(page_size + 1)),
            ('offset', str(page_index * page_size)),
        )
    )


# load_transactions_filtered_page


def calculate_load_transactions_filtered_page_params(page_index, page_size):
    """Compute load transactions filtered page params from explicit inputs."""
    return (
        [
            (
                'select',
                'id,account_id,portfolio_id,asset_id,holding_id,transaction_date,settlement_date,transaction_type,quantity,price,fees,cash_amount,principal_amount,interest_amount,income_amount,currency,source_transaction_id,notes,created_at',
            ),
            ('order', 'transaction_date.desc,id.desc'),
            ('limit', str(page_size + 1)),
            ('offset', str(page_index * page_size)),
        ]
    )


# load_fund_distributions


def calculate_load_fund_distributions_frame_payment_amount(frame):
    """Compute load fund distributions frame payment amount from explicit inputs."""
    return pd.to_numeric(frame['payment_amount'], errors='coerce')


# load_canada_inflation


def calculate_load_canada_inflation_frame_inflation_rate(frame):
    """Compute load canada inflation frame inflation rate from explicit inputs."""
    return pd.to_numeric(frame['inflation_rate'], errors='coerce')


# load_canada_inflation_page


def calculate_load_canada_inflation_page_rows(page_index, page_size):
    """Compute load canada inflation page rows from explicit inputs."""
    return (
        (
            ('select', 'observation_month,inflation_rate,source,notes,created_at,updated_at'),
            ('order', 'observation_month.desc'),
            ('limit', str(page_size + 1)),
            ('offset', str(page_index * page_size)),
        )
    )


# label_color_map


def allocation_label_colors(labels, palette):
    """Compute label color map value from explicit inputs."""
    return {label: palette[index % len(palette)] for index, label in enumerate(labels)}


# render_total_gain_rate_donut


def calculate_total_gain_rate_donut_ring_fill(gain_rate):
    """Compute total gain rate donut ring fill from explicit inputs."""
    return min(abs(gain_rate), 1.0)


def calculate_total_gain_rate_donut_chart_data(ring_fill, title):
    """Compute total gain rate donut chart data from explicit inputs."""
    return (
        pd.DataFrame(
            [
                {'Segment': title, 'Value': ring_fill},
                {'Segment': 'Remaining', 'Value': max(1.0 - ring_fill, 0.0)},
            ],
        )
    )


# render_price_vs_cost_chart


def calculate_price_vs_cost_chart_cost_label(average_cost, chart_data):
    """Compute price vs cost chart cost label from explicit inputs."""
    return (
        pd.DataFrame(
            {
                'Date': [chart_data['Date'].max()],
                'Average Cost Basis': [average_cost],
                'Label': [f'{average_cost:,.2f}'],
            },
        )
    )


def calculate_price_vs_cost_chart_start_date(prices):
    """Compute price vs cost chart start date from explicit inputs."""
    return prices['price_date'].min()


def calculate_price_vs_cost_chart_end_date(prices):
    """Compute price vs cost chart end date from explicit inputs."""
    return prices['price_date'].max()


# render_manual_metrics_editor


def calculate_manual_metrics_editor_current_pe(metadata):
    """Compute manual metrics editor current pe from explicit inputs."""
    return pd.to_numeric(metadata.get('manual_pe_ratio'), errors='coerce')


def calculate_manual_metrics_editor_current_beta(metadata):
    """Compute manual metrics editor current beta from explicit inputs."""
    return pd.to_numeric(metadata.get('manual_beta'), errors='coerce')


# render_average_volume_chart


def calculate_average_volume_chart_chart_data_average_volume(chart_data, window):
    """Compute average volume chart chart data average volume from explicit inputs."""
    return chart_data['Volume'].rolling(window, min_periods=1).mean()


# comparison_price_data


def normalized_close_index(base_price, prices):
    """Index close prices to 100 at the selected first price; caller rejects zero base prices."""
    return prices['Close'] / base_price * 100


def drawdown_percent(prices):
    """Percent below the running maximum close; peaks are zero and drawdowns are negative."""
    return (prices['Close'] / prices['Close'].cummax() - 1) * 100


def rolling_return_percent(prices, rolling_window):
    """Percentage close-to-close change over rolling_window observations."""
    return prices['Close'].pct_change(periods=rolling_window) * 100


def annualized_volatility_percent(prices, rolling_window):
    """Rolling standard deviation of daily returns, scaled by sqrt(252) and 100."""
    return prices['Close'].pct_change().rolling(rolling_window).std() * 252 ** 0.5 * 100


# comparison_volume_data


def calculate_comparison_volume_data_prices_average_price(ohlc_columns, prices):
    """Compute comparison volume data prices average price from explicit inputs."""
    return prices[ohlc_columns].mean(axis=1, skipna=True)


def calculate_comparison_volume_data_prices_usd_dollar_volume(fx_rate, prices):
    """Compute comparison volume data prices usd dollar volume from explicit inputs."""
    return prices['Average Price'] * prices['Volume'] * fx_rate


def average_usd_volume(prices):
    """Twenty-observation rolling mean of already converted USD dollar volume; min_periods=1."""
    return prices['USD Dollar Volume'].rolling(20, min_periods=1).mean()


def volume_comparison_values(mode, prices):
    """Daily volume or its twenty-observation mean, according to the selected mode."""
    return prices['Volume'].rolling(20, min_periods=1).mean() if mode == 'Average Volume' else prices['Volume']


# fetch_fx_rate_to_usd


def calculate_fetch_fx_rate_to_usd_rates(close_values):
    """Compute fetch fx rate to usd rates from explicit inputs."""
    return pd.to_numeric(pd.Series(close_values), errors='coerce').dropna()


# render_research_comparison_page


def calculate_research_comparison_page_start_date(lookback_days):
    """Compute research comparison page start date from explicit inputs."""
    return date(1900, 1, 1) if lookback_days is None else date.today() - timedelta(days=lookback_days)


# render_account_allocation_table


def calculate_account_allocation_table_allocation_current_balance(allocation):
    """Compute account allocation table allocation current balance from explicit inputs."""
    return pd.to_numeric(allocation.get('current_balance'), errors='coerce').fillna(0)


def calculate_account_allocation_table_allocation_cash_balance(allocation):
    """Compute account allocation table allocation cash balance from explicit inputs."""
    return pd.to_numeric(allocation.get('cash_balance'), errors='coerce').fillna(0)


def calculate_account_allocation_table_allocation_holdings_market_value(allocation):
    """Compute account allocation table allocation holdings market value from explicit inputs."""
    return pd.to_numeric(allocation.get('holdings_market_value'), errors='coerce').fillna(0)


def calculate_account_allocation_table_total_balance(allocation):
    """Compute account allocation table total balance from explicit inputs."""
    return float(allocation['current_balance'].sum())


def calculate_account_allocation_table_allocation_allocation_pct(allocation, total_balance):
    """Compute account allocation table allocation allocation pct from explicit inputs."""
    return allocation['current_balance'] / total_balance


def calculate_account_allocation_table_allocation_allocation_pct_display(allocation):
    """Compute account allocation table allocation allocation pct display from explicit inputs."""
    return allocation['allocation_pct'] * 100


# matlab_style_allocation_html


def calculate_matlab_style_allocation_html_allocation(allocation, value_column):
    """Compute matlab style allocation html allocation from explicit inputs."""
    return pd.to_numeric(allocation.get(value_column), errors='coerce').fillna(0)


def calculate_matlab_style_allocation_html_total_value(allocation, value_column):
    """Compute matlab style allocation html total value from explicit inputs."""
    return float(allocation[value_column].sum())


def calculate_matlab_style_allocation_html_pct(total_value, value):
    """Compute matlab style allocation html pct from explicit inputs."""
    return value / total_value


def calculate_matlab_style_allocation_html_end_degrees(pct, start_degrees):
    """Compute matlab style allocation html end degrees from explicit inputs."""
    return start_degrees + pct * 360


def calculate_matlab_style_allocation_html_mid_angle(pct, start_degrees):
    """Compute matlab style allocation html mid angle from explicit inputs."""
    return math.radians(start_degrees + pct * 360 / 2 - 90)


def calculate_matlab_style_allocation_html_label_left(mid_angle):
    """Compute matlab style allocation html label left from explicit inputs."""
    return 50 + 70 * math.sin(mid_angle) / 3


def calculate_matlab_style_allocation_html_label_top(mid_angle):
    """Compute matlab style allocation html label top from explicit inputs."""
    return 50 - 70 * math.cos(mid_angle) / 3


def allocation_slice_label(label_left, label_top, pct):
    """Compute matlab style allocation html value from explicit inputs."""
    return f'\n            <span class="slice-label" style="left:{label_left:.2f}%;top:{label_top:.2f}%;">{pct * 100:.1f}%</span>\n            '


def allocation_legend_item(color, label_text, pct, value):
    """Compute matlab style allocation html value 2 from explicit inputs."""
    return f'\n            <div class="legend-item">\n              <span class="swatch" style="background:{color}"></span>\n              <div class="legend-label">\n                <span class="legend-name">{label_text}</span>\n                <span class="legend-meta">{pct * 100:.2f}%</span>\n              </div>\n              <span class="legend-value">{value:,.2f}</span>\n            </div>\n            '


# render_allocation_value_chart


def calculate_allocation_value_chart_chart_data_allocation_value(chart_data):
    """Compute allocation value chart chart data allocation value from explicit inputs."""
    return pd.to_numeric(chart_data['allocation_value'], errors='coerce').fillna(0)


def allocation_chart_height(chart_data):
    """Compute allocation value chart chart from explicit inputs."""
    return max(260, 56 * len(chart_data))


# render_account_balance_chart


def calculate_account_balance_chart_chart_data_current_balance(chart_data):
    """Compute account balance chart chart data current balance from explicit inputs."""
    return pd.to_numeric(chart_data.get('current_balance'), errors='coerce').fillna(0)


def calculate_account_balance_chart_chart_data_cash_balance(chart_data):
    """Compute account balance chart chart data cash balance from explicit inputs."""
    return pd.to_numeric(chart_data.get('cash_balance'), errors='coerce').fillna(0)


def calculate_account_balance_chart_chart_data_holdings_market_value(chart_data):
    """Compute account balance chart chart data holdings market value from explicit inputs."""
    return pd.to_numeric(chart_data.get('holdings_market_value'), errors='coerce').fillna(0)


# render_global_portfolio_overview


def calculate_global_portfolio_overview_total_market_value(portfolio_allocation):
    """Compute global portfolio overview total market value from explicit inputs."""
    return float(portfolio_allocation['market_value'].sum())


def calculate_global_portfolio_overview_bucket_totals(horizon_overview):
    """Compute global portfolio overview bucket totals from explicit inputs."""
    return (
        horizon_overview.groupby(['horizon_bucket', 'bucket_label'], as_index=False).agg(
            market_value=('market_value', 'sum'),
            portfolio_count=('id', 'count'),
        )
    )


def has_no_positive_horizon_values(bucket_totals):
    """Compute global portfolio overview value from explicit inputs."""
    return bucket_totals.empty or float(bucket_totals['market_value'].sum()) <= 0


# render_tax_advantaged_coverage


def calculate_tax_advantaged_coverage_balances_current_balance(balances):
    """Compute tax advantaged coverage balances current balance from explicit inputs."""
    return pd.to_numeric(balances.get('current_balance'), errors='coerce').fillna(0)


def calculate_tax_advantaged_coverage_total_balance(balances):
    """Compute tax advantaged coverage total balance from explicit inputs."""
    return float(balances['current_balance'].sum())


def calculate_tax_advantaged_coverage_protected_balance(balances):
    """Compute tax advantaged coverage protected balance from explicit inputs."""
    return float(balances[balances['account_type'].isin(REGISTERED_ACCOUNT_TYPES)]['current_balance'].sum())


def calculate_tax_advantaged_coverage_unprotected_balance(protected_balance, total_balance):
    """Compute tax advantaged coverage unprotected balance from explicit inputs."""
    return max(total_balance - protected_balance, 0.0)


def calculate_tax_advantaged_coverage_coverage_pct(protected_balance, total_balance):
    """Compute tax advantaged coverage coverage pct from explicit inputs."""
    return protected_balance / total_balance if total_balance > 0 else 0.0


def calculate_tax_advantaged_coverage_by_wrapper(balances):
    """Compute tax advantaged coverage by wrapper from explicit inputs."""
    return (
        balances[balances['account_type'].isin(REGISTERED_ACCOUNT_TYPES)].groupby(
            'account_type',
            as_index=False,
        )[
            'current_balance'
        ].sum(
        )
    )


# render_return_vs_inflation_chart


def calculate_return_vs_inflation_chart_line_rows(display_rows):
    """Compute return vs inflation chart line rows from explicit inputs."""
    return (
        pd.DataFrame(
            [{'observation_month': row['observation_month'], 'month_label': row['month_label'], 'series': 'Inflation Rate', 'rate': row['inflation_rate'], 'label': f"{float(row['inflation_rate']):.2f}%" if pd.notna(row['inflation_rate']) else ''} for _, row in display_rows.iterrows() if pd.notna(row['inflation_rate'])] + [{'observation_month': row['observation_month'], 'month_label': row['month_label'], 'series': 'Weighted Expected Return Rate', 'rate': row['weighted_return_rate'], 'label': f"{float(row['weighted_return_rate']):.2f}%" if pd.notna(row['weighted_return_rate']) else ''} for _, row in display_rows.iterrows() if pd.notna(row['weighted_return_rate'])],
        )
    )


# render_net_worth_page


def calculate_net_worth_page_chart_rows_net_worth(chart_rows):
    """Compute net worth page chart rows net worth from explicit inputs."""
    return pd.to_numeric(chart_rows['net_worth'], errors='coerce')


def calculate_net_worth_page_change_value(latest_value, start_value):
    """Compute net worth page change value from explicit inputs."""
    return latest_value - start_value


def calculate_net_worth_page_change_pct(change_value, start_value):
    """Compute net worth page change pct from explicit inputs."""
    return change_value / start_value if start_value else None


def net_worth_growth_label(change_pct):
    """Compute net worth page value from explicit inputs."""
    return 'N/A' if change_pct is None else f'{change_pct * 100:.2f}%'


# render_investment_income_page


def calculate_investment_income_page_live_rows_investment_income(live_rows):
    """Compute investment income page live rows investment income from explicit inputs."""
    return live_rows['net_worth'] - live_rows['principal_value']


def calculate_investment_income_page_rows_monthly_income_change(rows):
    """Compute investment income page rows monthly income change from explicit inputs."""
    return rows['investment_income'].diff()


def calculate_investment_income_page_chart_rows(chart_rows, years):
    """Compute investment income page chart rows from explicit inputs."""
    return (
        chart_rows[
            chart_rows['month_end'] >= pd.Timestamp(current_local_datetime().date()) - pd.DateOffset(years=years)
        ].copy(
        )
    )


# render_return_vs_inflation_page


def calculate_return_vs_inflation_page_included_portfolio_ids(portfolios):
    """Compute return vs inflation page included portfolio ids from explicit inputs."""
    return (
        set(
            pd.to_numeric(portfolios_included_in_total_assets(portfolios).get('id'), errors='coerce').dropna(
            ).astype(
                int,
            ),
        )
    )


def calculate_return_vs_inflation_page_transactions(included_portfolio_ids, transactions):
    """Compute return vs inflation page transactions from explicit inputs."""
    return (
        transactions[
            pd.to_numeric(transactions.get('portfolio_id'), errors='coerce').isin(included_portfolio_ids)
        ].copy(
        )
    )


def calculate_return_vs_inflation_page_session_state(page_index):
    """Compute return vs inflation page session state from explicit inputs."""
    return max(page_index - 1, 0)


def page_number_label(page_index):
    """Compute return vs inflation page value from explicit inputs."""
    return f'Page {page_index + 1}'


def calculate_return_vs_inflation_page_session_state_2(page_index):
    """Compute return vs inflation page session state 2 from explicit inputs."""
    return page_index + 1


# render_registered_room_card


def calculate_registered_room_card_total_room_raw(status_row):
    """Compute registered room card total room raw from explicit inputs."""
    return pd.to_numeric(status_row.get('total_room'), errors='coerce')


def calculate_registered_room_card_used_room_raw(status_row):
    """Compute registered room card used room raw from explicit inputs."""
    return pd.to_numeric(status_row.get('used_room'), errors='coerce')


def calculate_registered_room_card_chart_used(used_room):
    """Compute registered room card chart used from explicit inputs."""
    return max(used_room, 0.0)


def calculate_registered_room_card_chart_remaining(remaining_room):
    """Compute registered room card chart remaining from explicit inputs."""
    return max(remaining_room, 0.0)


# render_holdings_principal_vs_growth


def calculate_holdings_principal_vs_growth_chart_rows(overview):
    """Compute holdings principal vs growth chart rows from explicit inputs."""
    return (
        pd.DataFrame(
            [{'holding_axis_label': row['holding_axis_label'], 'holding_label': row['holding_label'], 'portfolio_name': row['portfolio_filter_label'], 'asset_type_label': row['asset_type_filter_label'], 'component': 'Principal Value', 'value': row['principal_value'], 'value_label': f"{row['principal_value']:,.2f}"} for _, row in overview.iterrows()] + [{'holding_axis_label': row['holding_axis_label'], 'holding_label': row['holding_label'], 'portfolio_name': row['portfolio_filter_label'], 'asset_type_label': row['asset_type_filter_label'], 'component': 'Growth Value', 'value': row['growth_value'], 'value_label': f"{row['growth_value']:,.2f}"} for _, row in overview.iterrows()],
        )
    )


def calculate_holdings_principal_vs_growth_label_threshold(overview):
    """Compute holdings principal vs growth label threshold from explicit inputs."""
    return max(float(overview['current_value'].abs().max()) * 0.08, 250.0)


def calculate_holdings_principal_vs_growth_principal_inside(label_threshold, principal_value):
    """Compute holdings principal vs growth principal inside from explicit inputs."""
    return abs(principal_value) >= label_threshold


def principal_bar_label(axis_label, principal_inside, principal_value):
    """Compute holdings principal vs growth value from explicit inputs."""
    return (
        {
            'holding_axis_label': axis_label,
            'text': f'{principal_value:,.2f}',
            'x': principal_value / 2 if principal_inside else principal_value,
        }
    )


def has_visible_growth(growth_value):
    """Compute holdings principal vs growth value 2 from explicit inputs."""
    return growth_value != 0 and round(growth_value, 2) != 0


def calculate_holdings_principal_vs_growth_growth_inside(growth_value, label_threshold):
    """Compute holdings principal vs growth growth inside from explicit inputs."""
    return abs(growth_value) >= label_threshold


def calculate_holdings_principal_vs_growth_growth_end(growth_value, principal_value):
    """Compute holdings principal vs growth growth end from explicit inputs."""
    return principal_value + growth_value


def positive_growth_bar_label(axis_label, growth_end, growth_inside, growth_value, principal_value):
    """Compute holdings principal vs growth value 3 from explicit inputs."""
    return (
        {
            'holding_axis_label': axis_label,
            'text': f'{growth_value:,.2f}',
            'x': principal_value + growth_value / 2 if growth_inside else growth_end,
            'is_negative': False,
        }
    )


def negative_growth_bar_label(axis_label, growth_inside, growth_value):
    """Compute holdings principal vs growth value 4 from explicit inputs."""
    return (
        {
            'holding_axis_label': axis_label,
            'text': f'{growth_value:,.2f}',
            'x': growth_value / 2 if growth_inside else growth_value,
            'is_negative': True,
        }
    )


def holdings_growth_chart_height(overview):
    """Compute holdings principal vs growth value 5 from explicit inputs."""
    return max(320, 44 * len(overview))


# render_cash_page


def calculate_cash_page_start_date(lookback_days):
    """Compute cash page start date from explicit inputs."""
    return date(2026, 5, 22) if lookback_days is None else date.today() - timedelta(days=lookback_days)


# render_transactions_page


def calculate_transactions_page_derived_cash_amount(interest_amount, principal_amount):
    """Compute transactions page derived cash amount from explicit inputs."""
    return (
        (
            (principal_amount or 0) + (interest_amount or 0)
            if principal_amount is not None or interest_amount is not None
            else (
                None
            )
        )
    )


def calculate_transactions_page_derived_cash_amount_2(update_interest_amount, update_principal_amount):
    """Compute transactions page derived cash amount 2 from explicit inputs."""
    return (
        (
            (update_principal_amount or 0) + (update_interest_amount or 0)
            if update_principal_amount is not None or update_interest_amount is not None
            else (
                None
            )
        )
    )


# render_asset_page


def calculate_asset_page_start_date(EMA_HISTORY_DAYS, display_start_date):
    """Compute asset page start date from explicit inputs."""
    return min(display_start_date, date.today() - timedelta(days=EMA_HISTORY_DAYS))


def calculate_asset_page_gain_per_unit(average_cost, latest_close):
    """Compute asset page gain per unit from explicit inputs."""
    return latest_close - average_cost if average_cost is not None else None


def calculate_asset_page_gain_pct(average_cost, gain_per_unit):
    """Compute asset page gain pct from explicit inputs."""
    return gain_per_unit / average_cost if average_cost else None


def calculate_asset_page_principal_value(average_cost, total_quantity):
    """Compute asset page principal value from explicit inputs."""
    return average_cost * total_quantity if average_cost is not None and total_quantity is not None else None


def calculate_asset_page_market_value(latest_close, total_quantity):
    """Compute asset page market value from explicit inputs."""
    return latest_close * total_quantity if total_quantity is not None else None


def calculate_asset_page_total_gain(gain_per_unit, total_quantity):
    """Compute asset page total gain from explicit inputs."""
    return gain_per_unit * total_quantity if gain_per_unit is not None and total_quantity is not None else None


def calculate_asset_page_total_return_pct(principal_value, total_gain):
    """Compute asset page total return pct from explicit inputs."""
    return total_gain / principal_value if total_gain is not None and principal_value else None


# render_market_research_page


def calculate_market_research_page_average_volume(prices, quote_row):
    """Compute market research page average volume from explicit inputs."""
    return (
        (
            quote_row['average_volume']
            if quote_row is not None and 'average_volume' in quote_row and (not pd.isna(quote_row['average_volume']))
            else (
                prices['volume'].dropna().tail(20).mean()
            )
        )
    )


# render_allocation_diagnostics


def calculate_allocation_diagnostics_diagnostic_frame_current_value(diagnostic_frame):
    """Compute allocation diagnostics diagnostic frame current value from explicit inputs."""
    return pd.to_numeric(diagnostic_frame.get('current_value'), errors='coerce')


def calculate_allocation_diagnostics_diagnostic_frame_book_value(diagnostic_frame):
    """Compute allocation diagnostics diagnostic frame book value from explicit inputs."""
    return pd.to_numeric(diagnostic_frame.get('book_value'), errors='coerce')


def calculate_allocation_diagnostics_diagnostic_frame_principal_amount(diagnostic_frame):
    """Compute allocation diagnostics diagnostic frame principal amount from explicit inputs."""
    return pd.to_numeric(diagnostic_frame.get('principal_amount'), errors='coerce')


def calculate_allocation_diagnostics_diagnostic_frame_maturity_value(diagnostic_frame):
    """Compute allocation diagnostics diagnostic frame maturity value from explicit inputs."""
    return pd.to_numeric(diagnostic_frame.get('maturity_value'), errors='coerce')


def calculate_allocation_diagnostics_diagnostic_frame_matured_principal(diagnostic_frame):
    """Compute allocation diagnostics diagnostic frame matured principal from explicit inputs."""
    return pd.to_numeric(diagnostic_frame.get('matured_principal'), errors='coerce')


def positive_value_holding_count(diagnostic_frame):
    """Count holdings with a positive current value, rather than summing their values."""
    return int((diagnostic_frame['current_value'] > 0).sum())


def closed_holding_count(diagnostic_frame):
    """Count non-null closed_on values."""
    return int(diagnostic_frame.get('closed_on').notna().sum())


def matured_holding_count(diagnostic_frame):
    """Count holdings with positive matured principal."""
    return int((diagnostic_frame['matured_principal'].fillna(0) > 0).sum())


# load_return_vs_inflation_price_history


def earliest_inflation_month(normalized_inflation):
    """Compute load return vs inflation price history value from explicit inputs."""
    return normalized_inflation.min().to_period('M').to_timestamp()


def calculate_load_return_vs_inflation_price_history_start_date(start_candidates):
    """Compute load return vs inflation price history start date from explicit inputs."""
    return min(start_candidates).date()


# load_active_portfolio_holdings_with_allocation


def calculate_load_active_portfolio_holdings_with_allocation_portfolio_holdings(column, portfolio_holdings):
    """Compute load active portfolio holdings with allocation portfolio holdings from explicit inputs."""
    return pd.to_numeric(portfolio_holdings[column], errors='coerce')


# render_portfolio_investment_triangle


def calculate_portfolio_investment_triangle_total_value(portfolio_holdings):
    """Compute portfolio investment triangle total value from explicit inputs."""
    return float(portfolio_holdings['allocation_value'].sum())


def calculate_portfolio_investment_triangle_target_value(ASSET_PLAN_COLUMNS, allocation_plan_row):
    """Compute portfolio investment triangle target value from explicit inputs."""
    return (
        (
            float(
                sum(
                    (0.0 if allocation_plan_row is None or pd.isna(allocation_plan_row.get(asset_type)) else float(allocation_plan_row.get(asset_type)) for asset_type in ASSET_PLAN_COLUMNS),
                ),
            )
            if allocation_plan_row is not None
            else (
                0.0
            )
        )
    )


def calculate_portfolio_investment_triangle_scored_value(portfolio_holdings):
    """Compute portfolio investment triangle scored value from explicit inputs."""
    return (
        float(
            portfolio_holdings[
                portfolio_holdings[['risk_score', 'liquidity_score', 'return_score']].notna().any(axis=1)
            ][
                'allocation_value'
            ].sum(
            ),
        )
    )


# render_global_investment_triangle


def calculate_global_investment_triangle_active_holdings(active_holdings, column):
    """Compute global investment triangle active holdings from explicit inputs."""
    return pd.to_numeric(active_holdings[column], errors='coerce')


def calculate_global_investment_triangle_total_value(active_holdings):
    """Compute global investment triangle total value from explicit inputs."""
    return float(active_holdings['allocation_value'].sum())


def calculate_global_investment_triangle_scored_value(active_holdings, score_columns):
    """Compute global investment triangle scored value from explicit inputs."""
    return float(active_holdings[active_holdings[score_columns].notna().any(axis=1)]['allocation_value'].sum())


# render_portfolio_target_vs_actual_allocation


def calculate_portfolio_target_vs_actual_allocation_total_target(comparison):
    """Compute portfolio target vs actual allocation total target from explicit inputs."""
    return float(comparison['target_value'].sum())


def calculate_portfolio_target_vs_actual_allocation_total_actual(comparison):
    """Compute portfolio target vs actual allocation total actual from explicit inputs."""
    return float(comparison['actual_value'].sum())


def allocation_surplus_label(total_actual, total_target):
    """Compute portfolio target vs actual allocation value from explicit inputs."""
    return f'{total_actual - total_target:,.2f}'


def calculate_portfolio_target_vs_actual_allocation_chart_height(comparison):
    """Compute portfolio target vs actual allocation chart height from explicit inputs."""
    return max(260, min(640, 44 * len(comparison)))


# render_portfolio_allocation_plan


def allocation_input_column_index(index):
    """Compute portfolio allocation plan values from explicit inputs."""
    return index % 4


def calculate_portfolio_allocation_plan_total_target_value(values):
    """Compute portfolio allocation plan total target value from explicit inputs."""
    return sum((float(value) for value in values.values()))


# build_portfolio_target_vs_actual_comparison


# render_portfolio_funding_progress


def calculate_portfolio_funding_progress_progress_pct(total_actual, total_target):
    """Compute portfolio funding progress progress pct from explicit inputs."""
    return total_actual / total_target if total_target > 0 else 0.0


def funding_surplus(total_actual, total_target):
    """Private dashboard funding gap: actual minus target, so underfunding is negative."""
    return total_actual - total_target


def calculate_portfolio_funding_progress_funding_donut_data(total_actual, total_target):
    """Compute portfolio funding progress funding donut data from explicit inputs."""
    return (
        pd.DataFrame(
            [
                {'segment': 'Actual market value', 'value': total_actual},
                {'segment': 'Remaining to target', 'value': max(total_target - total_actual, 0.0)},
            ],
        )
    )


def calculate_portfolio_funding_progress_funding_donut_data_2(total_actual, total_target):
    """Compute portfolio funding progress funding donut data 2 from explicit inputs."""
    return (
        pd.DataFrame(
            [
                {'segment': 'Target value', 'value': total_target},
                {'segment': 'Above target', 'value': max(total_actual - total_target, 0.0)},
            ],
        )
    )


def calculate_portfolio_funding_progress_time_progress_value(time_progress_pct):
    """Compute portfolio funding progress time progress value from explicit inputs."""
    return 0.0 if time_progress_pct is None else min(max(time_progress_pct, 0.0), 1.0)


def calculate_portfolio_funding_progress_time_donut_data(time_progress_value):
    """Compute portfolio funding progress time donut data from explicit inputs."""
    return (
        pd.DataFrame(
            [
                {'segment': 'Elapsed timeline', 'value': time_progress_value},
                {'segment': 'Remaining timeline', 'value': max(1.0 - time_progress_value, 0.0)},
            ],
        )
    )


def funding_progress_label(progress_pct):
    """Compute portfolio funding progress value from explicit inputs."""
    return f'{progress_pct * 100:.2f}%'


def time_progress_label(time_progress_pct):
    """Compute portfolio funding progress value 2 from explicit inputs."""
    return 'Not set' if time_progress_pct is None else f'{time_progress_pct * 100:.2f}%'


def funding_progress_donut_label(progress_pct):
    """Compute portfolio funding progress value 3 from explicit inputs."""
    return f'{progress_pct * 100:.0f}%'


def time_progress_donut_label(time_progress_pct):
    """Compute portfolio funding progress value 4 from explicit inputs."""
    return 'Not set' if time_progress_pct is None else f'{time_progress_pct * 100:.0f}%'


# render_portfolio_asset_type_allocation


def group_portfolio_holdings_by_asset_type(portfolio_holdings):
    """Compute portfolio asset type allocation value from explicit inputs."""
    return portfolio_holdings.groupby('asset_type_label')


def calculate_portfolio_asset_type_allocation_allocation(portfolio_holdings):
    """Compute portfolio asset type allocation allocation from explicit inputs."""
    return (
        portfolio_holdings.groupby('asset_type_label', as_index=False)['allocation_value'].sum().sort_values(
            'allocation_value',
            ascending=False,
        )
    )


def calculate_portfolio_asset_type_allocation_total_value(allocation):
    """Compute portfolio asset type allocation total value from explicit inputs."""
    return float(allocation['allocation_value'].sum())


def calculate_portfolio_asset_type_allocation_allocation_allocation_pct(allocation, total_value):
    """Compute portfolio asset type allocation allocation allocation pct from explicit inputs."""
    return allocation['allocation_value'] / total_value


# render_global_asset_type_allocation


def group_global_holdings_by_asset_type(active_holdings):
    """Compute global asset type allocation value from explicit inputs."""
    return active_holdings.groupby('asset_type_label')


def calculate_global_asset_type_allocation_portfolio_counts(rows):
    """Compute global asset type allocation portfolio counts from explicit inputs."""
    return int(rows['portfolio_id'].nunique())


def calculate_global_asset_type_allocation_holding_counts(rows):
    """Compute global asset type allocation holding counts from explicit inputs."""
    return int(rows['id'].nunique())


def calculate_global_asset_type_allocation_allocation(active_holdings):
    """Compute global asset type allocation allocation from explicit inputs."""
    return (
        active_holdings.groupby('asset_type_label', as_index=False)['allocation_value'].sum().sort_values(
            'allocation_value',
            ascending=False,
        ).reset_index(
            drop=True,
        )
    )


def calculate_global_asset_type_allocation_dividends(included_portfolio_ids, market_asset_labels, transactions):
    """Compute global asset type allocation dividends from explicit inputs."""
    return (
        transactions[
            (transactions['transaction_type'] == 'dividend') & pd.to_numeric(transactions['portfolio_id'], errors='coerce').isin(included_portfolio_ids) & pd.to_numeric(transactions['asset_id'], errors='coerce').isin(set(market_asset_labels.index))
        ].copy(
        )
    )


def calculate_global_asset_type_allocation_dividend_amounts(dividends):
    """Compute global asset type allocation dividend amounts from explicit inputs."""
    return pd.to_numeric(dividends.get('income_amount'), errors='coerce')


def calculate_global_asset_type_allocation_dividends_asset_type_label(dividends, market_asset_labels):
    """Compute global asset type allocation dividends asset type label from explicit inputs."""
    return pd.to_numeric(dividends['asset_id'], errors='coerce').map(market_asset_labels)


def calculate_global_asset_type_allocation_distribution_allocation(dividends):
    """Compute global asset type allocation distribution allocation from explicit inputs."""
    return (
        dividends.groupby('asset_type_label', as_index=False)['distribution_value'].sum().rename(
            columns={'distribution_value': 'allocation_value'},
        )
    )


def calculate_global_asset_type_allocation_allocation_2(allocation, distribution_allocation):
    """Compute global asset type allocation allocation 2 from explicit inputs."""
    return (
        pd.concat([allocation, distribution_allocation], ignore_index=True).groupby(
            'asset_type_label',
            as_index=False,
        )[
            'allocation_value'
        ].sum(
        ).sort_values(
            'allocation_value',
            ascending=False,
        ).reset_index(
            drop=True,
        )
    )


def unique_portfolio_count(active_holdings):
    """Compute global asset type allocation value 2 from explicit inputs."""
    return int(active_holdings['portfolio_id'].nunique())


def unique_holding_count(active_holdings):
    """Compute global asset type allocation value 3 from explicit inputs."""
    return int(active_holdings['id'].nunique())


# render_gic_holding_detail


def calculate_gic_holding_detail_current_gain(current_value, principal_value):
    """Compute gic holding detail current gain from explicit inputs."""
    return (
        (
            float(current_value) - float(principal_value)
            if current_value is not None and principal_value is not None and (not pd.isna(current_value)) and (not pd.isna(principal_value))
            else (
                None
            )
        )
    )


def calculate_gic_holding_detail_current_gain_rate(current_gain, principal_value):
    """Compute gic holding detail current gain rate from explicit inputs."""
    return current_gain / float(principal_value) if current_gain is not None and principal_value else None


def calculate_gic_holding_detail_maturity_gain(maturity_display_value, principal_value):
    """Compute gic holding detail maturity gain from explicit inputs."""
    return (
        (
            float(maturity_display_value) - float(principal_value)
            if maturity_display_value is not None and principal_value is not None and (not pd.isna(maturity_display_value)) and (not pd.isna(principal_value))
            else (
                None
            )
        )
    )


def calculate_gic_holding_detail_maturity_gain_rate(maturity_gain, principal_value):
    """Compute gic holding detail maturity gain rate from explicit inputs."""
    return maturity_gain / float(principal_value) if maturity_gain is not None and principal_value else None


# render_gic_asset_detail


def calculate_gic_asset_detail_maturity_gain(expected_maturity_value, principal_value):
    """Compute gic asset detail maturity gain from explicit inputs."""
    return (
        (
            float(expected_maturity_value) - float(principal_value)
            if expected_maturity_value is not None and principal_value is not None and (not pd.isna(expected_maturity_value)) and (not pd.isna(principal_value))
            else (
                None
            )
        )
    )


# render_assets_section


def calculate_assets_section_transactions(included_portfolio_ids, transactions):
    """Compute assets section transactions from explicit inputs."""
    return (
        transactions[
            pd.to_numeric(transactions['portfolio_id'], errors='coerce').isin(included_portfolio_ids)
        ].copy(
        )
    )


def calculate_assets_section_average_cost(principal_value, total_quantity):
    """Compute assets section average cost from explicit inputs."""
    return (
        (
            float(principal_value) / float(total_quantity)
            if total_quantity is not None and principal_value is not None and (not pd.isna(total_quantity)) and (not pd.isna(principal_value)) and (float(total_quantity) != 0)
            else (
                None
            )
        )
    )


def expected_return_ratio(expected_return_rate):
    """Compute assets section value from explicit inputs."""
    return expected_return_rate / 100


# render_holdings_section


def calculate_holdings_section_holding_transactions(holding_transactions, included_portfolio_ids):
    """Compute holdings section holding transactions from explicit inputs."""
    return (
        holding_transactions[
            pd.to_numeric(holding_transactions['portfolio_id'], errors='coerce').isin(
                included_portfolio_ids,
            )
        ].copy(
        )
    )


def calculate_holdings_section_expected_return_rate(selected_holding):
    """Compute holdings section expected return rate from explicit inputs."""
    return pd.to_numeric(selected_holding.get('expected_return_rate'), errors='coerce')


def holding_expected_return_ratio(expected_return_rate):
    """Compute holdings section value from explicit inputs."""
    return float(expected_return_rate) / 100


# render_total_gain_rate_donut


def calculate_total_gain_rate_donut_chart_data_2(ring_fill):
    """Compute total gain rate donut chart data 2 from explicit inputs."""
    return (
        pd.DataFrame(
            [
                {'Segment': 'Total Gain Rate', 'Value': ring_fill},
                {'Segment': 'Remaining', 'Value': max(1.0 - ring_fill, 0.0)},
            ],
        )
    )


# render_global_investment_triangle


def calculate_global_investment_triangle_detail_rows_bucket(detail_rows, score_column):
    """Compute global investment triangle detail rows bucket from explicit inputs."""
    return detail_rows[score_column].round().clip(0, 10).astype(int)


def calculate_global_investment_triangle_detail_rows_holding_label(detail_rows):
    """Compute global investment triangle detail rows holding label from explicit inputs."""
    return (
        detail_rows.apply(
            lambda row: (str(row.get('portfolio_name')).strip() if pd.notna(row.get('portfolio_name')) and str(row.get('portfolio_name')).strip() else 'Unknown portfolio') + ' - ' + (str(row.get('asset_name')).strip() if pd.notna(row.get('asset_name')) and str(row.get('asset_name')).strip() else f"Holding {int(row['id'])}") + (f" - {str(row.get('holding_name')).strip()}" if pd.notna(row.get('holding_name')) and str(row.get('holding_name')).strip() else ''),
            axis=1,
        )
    )


# render_net_worth_page


def calculate_net_worth_page_live(accounts, today):
    """Compute net worth page live from explicit inputs."""
    return (
        pd.DataFrame(
            [
                {
                    'month_end': today,
                    'net_worth': pd.to_numeric(accounts.get('current_balance', pd.Series(dtype=float)), errors='coerce').fillna(
                        0,
                    ).sum(
                    ),
                },
            ],
        )
    )


# render_investment_income_page


def calculate_investment_income_page_history_investment_income(history):
    """Compute investment income page history investment income from explicit inputs."""
    return history['net_worth'] - history['principal_value']


def calculate_investment_income_page_live_investment_income(live):
    """Compute investment income page live investment income from explicit inputs."""
    return live['net_worth'] - live['principal_value']


# build_portfolio_target_vs_actual_comparison


# render_portfolio_funding_progress


def funding_shortfall(actual_value, target_value):
    """Public legacy funding gap: target minus actual, so underfunding is positive."""
    return target_value - actual_value


def calculate_portfolio_funding_progress_progress_pct_2(actual_value, target_value):
    """Compute portfolio funding progress progress pct 2 from explicit inputs."""
    return 0.0 if target_value <= 0 else min(actual_value / target_value, 1.0)


def calculate_portfolio_funding_progress_chart_data(actual_value, gap_value):
    """Compute portfolio funding progress chart data from explicit inputs."""
    return (
        pd.DataFrame(
            [{'segment': 'Funded', 'value': actual_value}, {'segment': 'Gap', 'value': max(gap_value, 0.0)}],
        )
    )


# render_portfolio_asset_type_allocation


def calculate_portfolio_asset_type_allocation_allocation_2(portfolio_holdings):
    """Compute portfolio asset type allocation allocation 2 from explicit inputs."""
    return (
        portfolio_holdings.assign(
            asset_type_label=portfolio_holdings['asset_type'].map(PORTFOLIO_ASSET_TYPES).fillna(
                portfolio_holdings['asset_type'],
            ),
        ).groupby(
            'asset_type_label',
            as_index=False,
        )[
            'allocation_value'
        ].sum(
        ).sort_values(
            'allocation_value',
            ascending=False,
        ).reset_index(
            drop=True,
        )
    )


def calculate_portfolio_asset_type_allocation_allocation_allocation_pct_display(allocation, total_value):
    """Compute portfolio asset type allocation allocation allocation pct display from explicit inputs."""
    return allocation['allocation_value'] / total_value * 100


# render_global_asset_type_allocation


def calculate_global_asset_type_allocation_allocation_3(active_holdings):
    """Compute global asset type allocation allocation 3 from explicit inputs."""
    return (
        active_holdings.assign(
            asset_type_label=active_holdings['asset_type'].map(PORTFOLIO_ASSET_TYPES).fillna(active_holdings['asset_type']),
        ).groupby(
            'asset_type_label',
            as_index=False,
        ).agg(
            allocation_value=('allocation_value', 'sum'),
            portfolio_count=('portfolio_id', 'nunique'),
            holding_count=('id', 'nunique'),
        ).sort_values(
            'allocation_value',
            ascending=False,
        ).reset_index(
            drop=True,
        )
    )


# weighted_average


def value_weighted_metric(column, valid):
    """Weight valid metric observations by their allocation value; caller ensures positive total weight."""
    return float((valid['allocation_value'] * valid[column]).sum()) / float(valid['allocation_value'].sum())


# render_assets_section


def calculate_assets_section_target_cagr_pct():
    """Compute assets section target cagr pct from explicit inputs."""
    return DEFAULT_TARGET_CAGR * 100


def target_cagr_ratio(target_cagr_pct):
    """Compute assets section value 2 from explicit inputs."""
    return target_cagr_pct / 100


def portfolio_target_vs_actual_data(portfolio, holding_values, plans):
    """Calculate target/actual allocation from fetched values, preserving page eligibility."""
    plan_row = plans.iloc[0] if not plans.empty else None
    target = pd.DataFrame(
        [
            {
                "asset_type": asset_type,
                "target_value": (
                    0.0
                    if plan_row is None or pd.isna(plan_row.get(asset_type))
                    else float(plan_row.get(asset_type))
                ),
            }
            for asset_type in ASSET_PLAN_COLUMNS
        ]
    )

    actual = pd.DataFrame(columns=["asset_type", "actual_value"])
    if not holding_values.empty:
        portfolio_holdings = holding_values[
            (holding_values["portfolio_id"] == int(portfolio["id"]))
            & holding_values["active"].fillna(False)
            & ~holding_values["archived"].fillna(False)
        ].copy()
        if not portfolio_holdings.empty:
            portfolio_holdings = add_allocation_value(portfolio_holdings)
            actual = (
                portfolio_holdings.groupby("asset_type", as_index=False)[
                    "allocation_value"
                ]
                .sum()
                .rename(columns={"allocation_value": "actual_value"})
            )

    comparison = target.merge(actual, on="asset_type", how="outer")
    if comparison.empty:
        return comparison

    comparison["asset_type"] = comparison["asset_type"].fillna("other")
    comparison["target_value"] = pd.to_numeric(
        comparison.get("target_value"),
        errors="coerce",
    ).fillna(0)
    comparison["actual_value"] = pd.to_numeric(
        comparison.get("actual_value"),
        errors="coerce",
    ).fillna(0)
    comparison = comparison[
        (comparison["target_value"] > 0) | (comparison["actual_value"] > 0)
    ].copy()
    if comparison.empty:
        return comparison

    comparison["asset_type_label"] = comparison["asset_type"].map(
        PORTFOLIO_ASSET_TYPES
    ).fillna(comparison["asset_type"])
    comparison["variance_value"] = (
        comparison["actual_value"] - comparison["target_value"]
    )
    total_target = float(comparison["target_value"].sum())
    total_actual = float(comparison["actual_value"].sum())
    comparison["target_pct_display"] = (
        comparison["target_value"] / total_target * 100 if total_target > 0 else 0
    )
    comparison["actual_pct_display"] = (
        comparison["actual_value"] / total_actual * 100 if total_actual > 0 else 0
    )
    return comparison.sort_values(
        ["target_value", "actual_value"],
        ascending=False,
    ).reset_index(drop=True)


def public_portfolio_target_vs_actual_data(portfolio, holding_values, plans):
    """Calculate target/actual allocation from fetched values, preserving page eligibility."""
    active_holdings = holding_values[
        (holding_values["portfolio_id"] == int(portfolio["id"]))
        & holding_values["active"].fillna(False)
        & ~holding_values["archived"].fillna(False)
    ].copy()
    active_holdings = add_allocation_value(active_holdings)
    if not active_holdings.empty:
        active_holdings = active_holdings[active_holdings["allocation_value"] > 0].copy()

    actual_by_type = (
        active_holdings.groupby("asset_type", as_index=False)["allocation_value"].sum()
        if not active_holdings.empty
        else pd.DataFrame(columns=["asset_type", "allocation_value"])
    )
    actual_lookup = dict(
        zip(
            actual_by_type.get("asset_type", pd.Series(dtype="object")),
            actual_by_type.get("allocation_value", pd.Series(dtype="float64")),
        )
    )
    plan_row = plans.iloc[0] if not plans.empty else None

    rows: list[dict[str, Any]] = []
    total_target = 0.0
    total_actual = 0.0
    for asset_type, label in PORTFOLIO_ASSET_TYPES.items():
        target_value = (
            0.0
            if plan_row is None or pd.isna(plan_row.get(asset_type))
            else float(plan_row.get(asset_type))
        )
        actual_value = float(actual_lookup.get(asset_type, 0.0) or 0.0)
        if target_value == 0 and actual_value == 0:
            continue
        total_target += target_value
        total_actual += actual_value
        rows.append(
            {
                "asset_type": asset_type,
                "asset_type_label": label,
                "target_value": target_value,
                "actual_value": actual_value,
                "variance_value": actual_value - target_value,
            }
        )

    if not rows:
        return pd.DataFrame()

    comparison = pd.DataFrame(rows)
    comparison["target_pct_display"] = (
        comparison["target_value"] / total_target * 100 if total_target > 0 else 0.0
    )
    comparison["actual_pct_display"] = (
        comparison["actual_value"] / total_actual * 100 if total_actual > 0 else 0.0
    )
    return comparison.sort_values(
        ["actual_value", "target_value", "asset_type_label"],
        ascending=[False, False, True],
    ).reset_index(drop=True)


def transaction_page_after_step(current_page, step):
    """Return the requested transaction page; UI bounds checks remain at navigation."""
    return int(current_page) + step


def item_count(items):
    """Count input records/items, including data-row counts shown in the UI."""
    return len(items)


def nonnegative_transaction_page_after_step(current_page, step):
    """Move a transaction page without going below its first zero-based page."""
    return max(0, transaction_page_after_step(current_page, step))


# Stored market metrics: pure preparation; ingestion reads/writes stay in pipelines.

QUOTE_SNAPSHOT_SOURCE = "daily_prices_derived"


def finite_number(value: Any) -> float | None:
    if value is None:
        return None

    number = float(value)
    if math.isnan(number) or math.isinf(number):
        return None
    return number


def finite_int(value: Any) -> int | None:
    number = finite_number(value)
    if number is None:
        return None
    return int(number)


def average_volume(rows: list[dict[str, Any]], window: int = 20) -> int | None:
    volumes = [
        finite_int(row.get("volume"))
        for row in rows[:window]
        if finite_int(row.get("volume")) is not None
    ]
    if not volumes:
        return None
    return int(sum(volumes) / len(volumes))


def snapshot_row(
    symbol: str,
    prices: list[dict[str, Any]],
    fetched_at: str,
    watchlist_row: dict[str, Any],
) -> dict[str, Any]:
    latest = prices[0]

    return {
        "symbol": symbol,
        "snapshot_date": latest["price_date"],
        "latest_close": finite_number(latest.get("close")),
        "volume": finite_int(latest.get("volume")),
        "average_volume": average_volume(prices),
        "pe_ratio": finite_number(watchlist_row.get("manual_pe_ratio")),
        "beta": finite_number(watchlist_row.get("manual_beta")),
        "expense_ratio": None,
        "nav": None,
        "market_cap": None,
        "source": QUOTE_SNAPSHOT_SOURCE,
        "fetched_at": fetched_at,
    }


def parse_percent(value: str) -> float:
    return float(value.replace(",", "").replace("%", "").strip()) / 100


def close_by_date(prices: list[dict[str, Any]]) -> dict[date, float]:
    return {
        date.fromisoformat(row["price_date"]): float(row["close"])
        for row in prices
        if row.get("close") is not None
    }


def derived_ttm_rows(
    symbol: str,
    distributions: list[dict[str, Any]],
    closes: dict[date, float],
    start_date: date,
) -> list[dict[str, Any]]:
    distribution_records = [
        {
            **row,
            "ex_date": date.fromisoformat(row["ex_dividend_date"]),
            "amount": float(row["payment_amount"]),
        }
        for row in distributions
    ]

    rows: list[dict[str, Any]] = []
    for metric_date in sorted(closes):
        if metric_date < start_date:
            continue

        nav = closes[metric_date]
        if not nav:
            continue

        window_start = metric_date - timedelta(days=365)
        trailing_amount = sum(
            record["amount"]
            for record in distribution_records
            if window_start <= record["ex_date"] <= metric_date
        )
        if trailing_amount <= 0:
            continue

        rows.append(
            {
                "symbol": symbol,
                "metric_date": metric_date.isoformat(),
                "twelve_month_trailing_yield": trailing_amount / nav,
                "annualized_distribution_yield": None,
                "gross_yield": None,
                "source": "derived_distribution_ttm",
            }
        )

    return rows


# ========================================================================
# Eligibility and data-selection scopes used by numerical displays
# ========================================================================


# holdings_included_in_total_assets


def select_holdings_included_in_total_assets_value(holdings, included_portfolio_ids, portfolio_ids):
    """Compute select holdings included in total assets value from explicit inputs."""
    return holdings[portfolio_ids.isin(set(included_portfolio_ids))].copy()


# render_price_vs_cost_chart


def select_price_vs_cost_chart_buys(transactions):
    """Compute select price vs cost chart buys from explicit inputs."""
    return (
        transactions[
            (transactions['transaction_type'] == 'buy') & transactions['transaction_date'].notna() & transactions['price'].notna()
        ].copy(
        )
    )


def select_price_vs_cost_chart_buys_2(buys, end_date, start_date):
    """Compute select price vs cost chart buys 2 from explicit inputs."""
    return buys[(buys['transaction_date'] >= start_date) & (buys['transaction_date'] <= end_date)]


# comparison_volume_data


def select_comparison_volume_data_prices(prices, required_columns):
    """Compute select comparison volume data prices from explicit inputs."""
    return prices[[column for column in required_columns if column in prices]]


def select_comparison_volume_data_metadata_match(symbol, tracked):
    """Compute select comparison volume data metadata match from explicit inputs."""
    return tracked[tracked['symbol'] == symbol]


# render_account_allocation_table


def select_account_allocation_table_allocation(allocation):
    """Compute select account allocation table allocation from explicit inputs."""
    return allocation[allocation['current_balance'] > 0].copy()


# matlab_style_allocation_html


def select_matlab_style_allocation_html_allocation(allocation, value_column):
    """Compute select matlab style allocation html allocation from explicit inputs."""
    return allocation[allocation[value_column] > 0].copy()


# render_allocation_value_chart


def select_allocation_value_chart_chart_data(chart_data):
    """Compute select allocation value chart chart data from explicit inputs."""
    return chart_data[chart_data['allocation_value'] != 0].copy()


# render_account_balance_chart


def select_account_balance_chart_chart_data(chart_data):
    """Compute select account balance chart chart data from explicit inputs."""
    return chart_data[chart_data['current_balance'] != 0].copy()


# render_global_portfolio_overview


def select_global_portfolio_overview_portfolio_allocation(overview):
    """Compute select global portfolio overview portfolio allocation from explicit inputs."""
    return overview[overview['included_in_total_assets'] & (overview['market_value'] > 0)].copy()


# append_live_net_worth_row


def select_append_live_net_worth_row_result(live_date, result):
    """Compute select append live net worth row result from explicit inputs."""
    return result[result['month_end'] < live_date].copy()


# render_investment_income_page


def select_investment_income_page_historical_rows(historical_rows, live_rows):
    """Compute select investment income page historical rows from explicit inputs."""
    return historical_rows[historical_rows['month_end'] < live_rows.iloc[0]['month_end']].copy()


# render_portfolio_return_vs_inflation


def select_portfolio_return_vs_inflation_portfolio_holdings(holding_values, portfolio):
    """Compute select portfolio return vs inflation portfolio holdings from explicit inputs."""
    return holding_values[holding_values['portfolio_id'] == int(portfolio['id'])].copy()


def select_portfolio_return_vs_inflation_portfolio_transactions(portfolio, transactions):
    """Compute select portfolio return vs inflation portfolio transactions from explicit inputs."""
    return transactions[transactions['portfolio_id'] == int(portfolio['id'])].copy()


# render_return_vs_inflation_page


def select_return_vs_inflation_page_existing(inflation):
    """Compute select return vs inflation page existing from explicit inputs."""
    return inflation[inflation['observation_month'].dt.date == month_start] if not inflation.empty else pd.DataFrame()


# render_holdings_principal_vs_growth


def select_holdings_principal_vs_growth_overview(overview, selected_portfolio):
    """Compute select holdings principal vs growth overview from explicit inputs."""
    return overview[overview['portfolio_filter_label'] == selected_portfolio].copy()


def select_holdings_principal_vs_growth_overview_2(overview, selected_asset_type):
    """Compute select holdings principal vs growth overview 2 from explicit inputs."""
    return overview[overview['asset_type_filter_label'] == selected_asset_type].copy()


def select_holdings_principal_vs_growth_chart_rows(chart_rows):
    """Compute select holdings principal vs growth chart rows from explicit inputs."""
    return chart_rows[chart_rows['value'] != 0].copy()


# render_holdings_admin_page


def select_holdings_admin_page_selected_asset_type(allocation_assets, asset_label, asset_options):
    """Compute select holdings admin page selected asset type from explicit inputs."""
    return allocation_assets.loc[allocation_assets['id'] == asset_options[asset_label], 'asset_type'].iloc[0]


def select_holdings_admin_page_saved_asset_type(allocation_assets, saved_asset_id):
    """Compute select holdings admin page saved asset type from explicit inputs."""
    return allocation_assets.loc[allocation_assets['id'] == saved_asset_id, 'asset_type'].iloc[0]


# render_transactions_page


def select_transactions_page_active_holding_values(holding_values):
    """Compute select transactions page active holding values from explicit inputs."""
    return holding_values[holding_values['active'].fillna(False) & ~holding_values['archived'].fillna(False)].copy()


def select_transactions_page_eligible_accounts(accounts, selected_holding):
    """Compute select transactions page eligible accounts from explicit inputs."""
    return (
        accounts[
            accounts.get('is_paper_trading', pd.Series(False, index=accounts.index)).fillna(False).astype(bool) == bool(selected_holding['is_paper_trading'])
        ]
    )


def select_transactions_page_account_row(accounts, update_account_id):
    """Compute select transactions page account row from explicit inputs."""
    return accounts[accounts['id'] == update_account_id]


# render_asset_page


def select_asset_page_matching_assets(assets, symbol):
    """Compute select asset page matching assets from explicit inputs."""
    return assets[assets['symbol'] == symbol]


def select_asset_page_display_prices(display_start_date, lookback_days, prices):
    """Compute select asset page display prices from explicit inputs."""
    return prices if lookback_days is None else prices[prices['price_date'] >= pd.Timestamp(display_start_date)]


# render_market_research_page


def select_market_research_page_metadata(symbol, tracked):
    """Compute select market research page metadata from explicit inputs."""
    return tracked[tracked['symbol'] == symbol].iloc[0]


def select_market_research_page_display_prices(display_start_date, prices):
    """Compute select market research page display prices from explicit inputs."""
    return prices[prices['price_date'].dt.date >= display_start_date].copy()


def select_market_research_page_quote_snapshot(quote_snapshots, symbol):
    """Compute select market research page quote snapshot from explicit inputs."""
    return quote_snapshots[quote_snapshots['symbol'] == symbol]


# load_active_portfolio_holdings_with_allocation


def select_load_active_portfolio_holdings_with_allocation_portfolio_holdings(holding_values, portfolio):
    """Compute select load active portfolio holdings with allocation portfolio holdings from explicit inputs."""
    return (
        holding_values[
            (holding_values['portfolio_id'] == int(portfolio['id'])) & holding_values['active'].fillna(False) & ~holding_values['archived'].fillna(False)
        ].copy(
        )
    )


def select_load_active_portfolio_holdings_with_allocation_portfolio_holdings_2(portfolio_holdings):
    """Compute select load active portfolio holdings with allocation portfolio holdings 2 from explicit inputs."""
    return portfolio_holdings[portfolio_holdings['allocation_value'] > 0].copy()


# render_portfolio_investment_triangle


def select_portfolio_investment_triangle_value(weighted_scores):
    """Compute select portfolio investment triangle value from explicit inputs."""
    return f"{float(weighted_scores.loc[weighted_scores['axis'] == 'Risk', 'score'].iloc[0]):.1f}"


def select_portfolio_investment_triangle_value_2(weighted_scores):
    """Compute select portfolio investment triangle value 2 from explicit inputs."""
    return f"{float(weighted_scores.loc[weighted_scores['axis'] == 'Liquidity', 'score'].iloc[0]):.1f}"


def select_portfolio_investment_triangle_value_3(weighted_scores):
    """Compute select portfolio investment triangle value 3 from explicit inputs."""
    return f"{float(weighted_scores.loc[weighted_scores['axis'] == 'Return', 'score'].iloc[0]):.1f}"


def select_portfolio_investment_triangle_axis_score(axis, target_scores):
    """Compute select portfolio investment triangle axis score from explicit inputs."""
    return target_scores.loc[target_scores['axis'] == axis, 'score']


# render_global_investment_triangle


def select_global_investment_triangle_active_holdings(active_holdings):
    """Compute select global investment triangle active holdings from explicit inputs."""
    return active_holdings[active_holdings['allocation_value'] > 0].copy()


# render_portfolio_asset_type_allocation


def select_portfolio_asset_type_allocation_portfolio_holdings(portfolio_holdings):
    """Compute select portfolio asset type allocation portfolio holdings from explicit inputs."""
    return portfolio_holdings[portfolio_holdings['allocation_value'] > 0]


# render_global_asset_type_allocation


def select_global_asset_type_allocation_active_holdings(active_holdings):
    """Compute select global asset type allocation active holdings from explicit inputs."""
    return active_holdings[active_holdings['active'].fillna(False) & ~active_holdings['archived'].fillna(False)].copy()


def select_global_asset_type_allocation_active_holdings_2(active_holdings):
    """Compute select global asset type allocation active holdings 2 from explicit inputs."""
    return active_holdings[active_holdings['allocation_value'] > 0]


def select_global_asset_type_allocation_market_asset_labels(active_holdings):
    """Compute select global asset type allocation market asset labels from explicit inputs."""
    return (
        active_holdings[active_holdings['valuation_method'] == 'market_price'].drop_duplicates(
            'asset_id',
        ).set_index(
            'asset_id',
        )[
            'asset_type_label'
        ]
    )


# render_assets_section


def select_assets_section_selected_rows(all_assets, selected_asset_id):
    """Compute select assets section selected rows from explicit inputs."""
    return all_assets[all_assets['id'] == selected_asset_id]


# render_holdings_section


def select_holdings_section_selected_rows(all_holdings, selected_holding_id):
    """Compute select holdings section selected rows from explicit inputs."""
    return all_holdings[all_holdings['id'] == selected_holding_id]


# render_global_portfolio_overview


def select_global_portfolio_overview_portfolio_allocation_2(overview):
    """Compute select global portfolio overview portfolio allocation 2 from explicit inputs."""
    return overview[overview['market_value'] > 0].copy()


# render_net_worth_page


def select_net_worth_page_rows(rows, today):
    """Compute select net worth page rows from explicit inputs."""
    return rows[rows['month_end'] < today]


# render_investment_income_page


def select_investment_income_page_history(history, live):
    """Compute select investment income page history from explicit inputs."""
    return history[history['month_end'] < live.iloc[0]['month_end']].copy()
